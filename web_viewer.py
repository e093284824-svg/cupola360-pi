#!/usr/bin/env python3
"""在樹莓派上開一個網頁，用瀏覽器看 Cupola360 攝影機的即時畫面。

- 只用 Python 標準函式庫 + OpenCV，不需要另外安裝
- 每張新畫面只壓一次 JPEG，所有連線的瀏覽器共用（多人看也不會多吃 CPU）
- 網頁有「平面全景」和「360° 拖曳檢視」兩種模式

範例：
  python3 web_viewer.py --url rtsp://192.168.2.100/substream
  然後在同網路的電腦打開 http://<樹莓派IP>:8000
"""

import argparse
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cupola_receiver import StreamReader, log, mask_url  # noqa: E402
from mtx_watchdog import MtxWatchdog  # noqa: E402
from rec_janitor import RecJanitor  # noqa: E402
from rec_session import RecSession  # noqa: E402
from rec_control import RecControl  # noqa: E402
from rtp_relay import AvRelay, VideoRelay  # noqa: E402
from rec_auth import RecAuth  # noqa: E402
from led_status import LedStatus  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
BOUNDARY = "cupolaframe"


class JpegHub:
    """把最新畫面壓成 JPEG，讓所有瀏覽器共用。

    只有在有人看 MJPEG 時才連攝影機解碼；沒人看 idle_close 秒後自動斷開，
    這樣樹莓派平常不會一直花 CPU 解碼子串流。
    """

    def __init__(self, reader_factory, quality, max_fps, max_width=0, idle_close=15.0):
        self.reader_factory = reader_factory
        self.reader = None
        self.quality = quality
        self.min_interval = 1.0 / max_fps if max_fps > 0 else 0
        self.max_width = max_width
        self.idle_close = idle_close
        self.cond = threading.Condition()
        self.jpeg = None
        self.seq = 0
        self.size = (0, 0)
        self.fps = 0.0
        self.clients = 0
        threading.Thread(target=self._run, daemon=True).start()

    @property
    def connected(self):
        return bool(self.reader and self.reader.connected)

    def _run(self):
        import cv2
        params = [cv2.IMWRITE_JPEG_QUALITY, self.quality]
        last_id, last_t = 0, 0.0
        count, t0 = 0, time.time()
        idle_since = time.time()
        while True:
            now = time.time()
            if self.clients > 0:
                idle_since = now
                if self.reader is None:
                    log("有人觀看，開始接收子串流")
                    self.reader = self.reader_factory().start()
                    last_id = 0
            elif self.reader is not None and now - idle_since > self.idle_close:
                log("沒人觀看，停止接收子串流")
                self.reader.stop()
                self.reader, self.fps, self.size = None, 0.0, (0, 0)
            if self.reader is None:
                time.sleep(0.2)
                continue
            frame_id, frame = self.reader.latest()
            if (frame is None or frame_id == last_id or now - last_t < self.min_interval
                    or self.clients == 0):
                time.sleep(0.005)
                continue
            h, w = frame.shape[:2]
            if self.max_width and w > self.max_width:
                frame = cv2.resize(frame, (self.max_width, int(h * self.max_width / w)),
                                   interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", frame, params)
            if not ok:
                continue
            last_id, last_t = frame_id, now
            count += 1
            if now - t0 >= 2:
                self.fps, count, t0 = count / (now - t0), 0, now
            with self.cond:
                self.jpeg = buf.tobytes()
                self.size = (frame.shape[1], frame.shape[0])
                self.seq += 1
                self.cond.notify_all()

    def wait_next(self, seq, timeout=5.0):
        with self.cond:
            self.cond.wait_for(lambda: self.seq != seq, timeout=timeout)
            return self.seq, self.jpeg


def make_handler(hub, source_label, whep_base, janitor=None, session=None, control=None, auth=None,
                 relay=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                with open(os.path.join(HERE, "web", "index.html"), "rb") as f:
                    self._send(200, "text/html; charset=utf-8", f.read())
            elif path == "/stream.mjpg":
                self._stream()
            elif path == "/snapshot.jpg":
                hub.clients += 1  # 讓 hub 壓出一張最新的畫面
                try:
                    _, jpeg = hub.wait_next(hub.seq)
                finally:
                    hub.clients -= 1
                if jpeg:
                    self._send(200, "image/jpeg", jpeg)
                else:
                    self._send(503, "text/plain; charset=utf-8", "還沒有畫面".encode())
            elif path == "/status":
                body = json.dumps({
                    "connected": hub.connected,
                    "width": hub.size[0], "height": hub.size[1],
                    "fps": round(hub.fps, 1), "viewers": hub.clients,
                    "source": source_label,
                    "recording": janitor.status() if janitor else None,
                    "rec_session": session.status() if session else None,
                    "rec_control": control.status() if control else None,
                    "rec_auth": bool(control and auth and auth.enabled),
                    "rec_relay": relay.status() if relay else None,
                }).encode()
                self._send(200, "application/json", body)
            else:
                self._send(404, "text/plain; charset=utf-8", b"not found")

        def do_POST(self):
            # 代轉 WebRTC (WHEP) 連線請求給本機的 MediaMTX，讓網頁不用跨埠
            path = self.path.split("?", 1)[0]
            if path == "/api/record":
                self._record()
                return
            parts = path.strip("/").split("/")
            if len(parts) != 2 or parts[0] != "whep" or not parts[1].isalnum():
                self._send(404, "text/plain; charset=utf-8", b"not found")
                return
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0 or length > 100_000:
                self._send(400, "text/plain; charset=utf-8", b"bad request")
                return
            offer = self.rfile.read(length)
            req = urllib.request.Request(
                f"{whep_base}/{parts[1]}/whep", data=offer, method="POST",
                headers={"Content-Type": "application/sdp"})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    self._send(r.status, "application/sdp", r.read())
            except urllib.error.HTTPError as e:
                self._send(e.code, "text/plain; charset=utf-8", e.read())
            except OSError as e:
                self._send(502, "text/plain; charset=utf-8", f"MediaMTX 無回應：{e}".encode())

        def _record(self):
            # 網頁的開始／停止錄影：POST /api/record  {"on": true|false, "password": "..."}
            # 有設密碼（rec_auth.py set）時要帶正確密碼，否則回 403
            if not control:
                self._send(404, "text/plain; charset=utf-8", "沒有啟用錄影開關（--rec-control）".encode())
                return
            length = int(self.headers.get("Content-Length", 0))
            try:
                if length <= 0 or length > 1000:
                    raise ValueError
                req = json.loads(self.rfile.read(length))
                on = req["on"]
                if not isinstance(on, bool):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                self._send(400, "text/plain; charset=utf-8", 'body 要是 {"on": true} 或 {"on": false}'.encode())
                return
            if auth and not auth.check(req.get("password")):
                self._send(403, "text/plain; charset=utf-8", "密碼錯誤".encode())
                return
            self._send(200, "application/json", json.dumps(control.set(on)).encode())

        def _stream(self):
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            hub.clients += 1
            seq = -1
            try:
                while True:
                    seq, jpeg = hub.wait_next(seq)
                    if not jpeg:
                        continue
                    self.wfile.write(
                        f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                        f"Content-Length: {len(jpeg)}\r\n\r\n".encode()
                    )
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                hub.clients -= 1

    return Handler


def main():
    p = argparse.ArgumentParser(description="Cupola360 即時畫面網頁")
    p.add_argument("--url", default=os.environ.get("CUPOLA_RTSP_URL", "rtsp://192.168.2.100/substream"),
                   help="RTSP 網址（預設子串流 rtsp://192.168.2.100/substream）")
    p.add_argument("--port", type=int, default=8000, help="網頁埠號（預設 8000）")
    p.add_argument("--quality", type=int, default=80, help="JPEG 品質 1-100（預設 80）")
    p.add_argument("--max-fps", type=float, default=30, help="網頁最高幀率（預設 30）")
    p.add_argument("--udp", action="store_true", help="RTSP 改用 UDP")
    p.add_argument("--mediamtx", default="http://127.0.0.1:8889",
                   help="MediaMTX 的 WebRTC 位址，給 4K 轉送用（預設 http://127.0.0.1:8889）")
    p.add_argument("--mjpeg-width", type=int, default=960,
                   help="相容模式（MJPEG）畫面最大寬度，超過會縮小以省 CPU；0 表示不縮（預設 960）")
    p.add_argument("--mediamtx-api", default="http://127.0.0.1:9997",
                   help="MediaMTX 本機 API，看門狗用（預設 http://127.0.0.1:9997）")
    p.add_argument("--no-watchdog", action="store_true", help="關閉 MediaMTX 看門狗")
    p.add_argument("--record-paths", default="cam",
                   help="MediaMTX 一直在錄影的路徑，逗號分隔；看門狗沒人看也會檢查（預設 cam）")
    p.add_argument("--rec-dir", default="/mnt/usb/cupola_rec", help="錄影資料夾")
    p.add_argument("--rec-mount", default=None,
                   help="錄影碟的掛載點，沒掛載就不錄也不清理（預設是錄影資料夾的上一層，例如 /mnt/usb；"
                        "錄在系統碟上時設成 /）")
    p.add_argument("--rec-min-free-gb", type=float, default=4.0,
                   help="隨身碟剩餘空間低於這個值就刪最舊的錄影（預設 4 GB）")
    p.add_argument("--rec-keep-minutes", type=float, default=0,
                   help="只保留最近幾分鐘的錄影，更舊的自動刪掉（預設 0＝不限，只看空間）")
    p.add_argument("--rec-max-gb", type=float, default=0,
                   help="錄影總量上限，超過就刪最舊的錄影（預設 0＝不限，只看剩餘空間）")
    p.add_argument("--no-led", action="store_true", help="不要用綠燈顯示錄影狀態")
    p.add_argument("--rec-minutes", type=float, default=10,
                   help="每次通電只錄幾分鐘就停止（預設 10；0 表示一直錄到斷電）")
    p.add_argument("--rec-control", action="store_true",
                   help="在網頁上提供開始／停止錄影按鈕，狀態重開機後維持（會關掉 --rec-minutes 的計時）")
    p.add_argument("--rec-relay", default=None, metavar="SRC:DST",
                   help="錄影改錄轉送的串流：把 MediaMTX 的 SRC 路徑轉到 DST 路徑再錄 DST"
                        "（例如 cam:camv；攝影機聲音時間戳記不準造成錄影一直重設時用）。"
                        "預設只轉影像；加 --rec-audio 會連聲音一起轉並修正時間戳記")
    p.add_argument("--rec-audio", action="store_true",
                   help="搭配 --rec-relay：聲音也轉過去（依實際時間修正時間戳記），錄影有聲音")
    p.add_argument("--rec-stall-minutes", type=float, default=2,
                   help="開著錄影卻超過幾分鐘沒有新的錄影寫入就警告（預設 2）")
    p.add_argument("--rec-password-file", default=os.path.join(HERE, "rec_password"),
                   help="錄影開關的密碼檔（rec_auth.py set 產生；沒有這個檔就不需要密碼）")
    p.add_argument("--rec-state", default=os.path.join(HERE, "rec_state.json"),
                   help="錄影開關狀態檔（預設程式資料夾的 rec_state.json）")
    args = p.parse_args()

    rec_mount = args.rec_mount or os.path.dirname(args.rec_dir.rstrip("/")) or "/"
    janitor = RecJanitor(args.rec_dir, mount=rec_mount, min_free_gb=args.rec_min_free_gb,
                         target_free_gb=args.rec_min_free_gb + 2, log=log,
                         max_rec_gb=args.rec_max_gb, keep_minutes=args.rec_keep_minutes,
                         # 只在開著錄影時才依保留時間刪；停止錄影後舊錄影保留（沒有錄影開關就一律適用）
                         keep_active=lambda: control is None or control.enabled)
    control = None   # 錄影開關（下面才建立）；清理程式等它建好才啟動，避免一開始誤刪
    always = [x for x in args.record_paths.split(",") if x]
    relay = None
    if always and args.rec_relay:
        src, _, dst = args.rec_relay.partition(":")
        rtsp = os.environ.get("CUPOLA_MTX_RTSP", "rtsp://127.0.0.1:8554")
        relay = (AvRelay if args.rec_audio else VideoRelay)(f"{rtsp}/{src}", f"{rtsp}/{dst}", log=log)
    watchdog = None
    if not args.no_watchdog:
        watchdog = MtxWatchdog(args.mediamtx_api, log=log, always=always,
                               relays=[relay] if relay else ()).start()
        log(f"看門狗已啟動：轉送串流卡住 8 秒會自動重啟 MediaMTX（錄影路徑：{','.join(always) or '無'}）")
    control = None
    auth = None
    if args.rec_control and always:
        def on_change(on):
            # 錄影時看門狗沒人看也要檢查；停止錄影就只在有人看時檢查
            if watchdog:
                (watchdog.always.add if on else watchdog.always.discard)(always[0])
        control = RecControl(always[0], args.rec_state, args.mediamtx_api, log=log,
                             on_change=on_change,
                             can_record=lambda: os.path.ismount(rec_mount), relay=relay,
                             last_write=janitor.newest_mtime,
                             stall_after=args.rec_stall_minutes * 60).start()
        auth = RecAuth(args.rec_password_file, log=log)
        log("錄影開關：" + ("切換錄影需要密碼" if auth.enabled else
                         "沒有設密碼，任何人都能切換錄影（設定：python3 rec_auth.py set）"))
        log(f"錄影開關：已啟用網頁控制，目前{'錄影中' if control.enabled else '停止錄影'}（{always[0]}）")
    session = None
    if args.rec_minutes > 0 and always and not control:
        def stop_watching():
            # 錄完了：錄影路徑沒人看時就不用再檢查；有轉送就停掉（攝影機路徑沒人看會自動停止拉流）
            if watchdog:
                watchdog.always.discard(always[0])
            if relay:
                relay.stop()
        session = RecSession(always[0], args.rec_minutes * 60, args.mediamtx_api, log=log,
                             on_stop=stop_watching,
                             can_record=lambda: os.path.ismount(rec_mount),
                             # 錄的是轉送路徑（推流來源）：只能關 record
                             stop_fields={"record": False} if relay else None)
        if session.stopped:
            stop_watching()
        elif relay:
            relay.start()
        session.start_thread()
        log(f"錄影控制：每次通電錄 {args.rec_minutes:g} 分鐘（{always[0]}），"
            f"這次開機剩 {session.remaining() / 60:.1f} 分鐘")
    if relay and not control and not session:
        relay.start()        # 一直錄到斷電（--rec-minutes 0）：轉送一直開著
    janitor.start()
    led = None
    if always and not args.no_led:
        led = LedStatus(session, janitor, always[0], args.mediamtx_api, log=log).start()

    hub = JpegHub(lambda: StreamReader(args.url, args.udp), args.quality, args.max_fps,
                  max_width=args.mjpeg_width)
    server = ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(hub, mask_url(args.url),
                                                                  args.mediamtx.rstrip("/"), janitor,
                                                                  session, control, auth, relay))
    server.daemon_threads = True
    log(f"網頁已啟動：http://<樹莓派IP>:{args.port}   影像來源：{mask_url(args.url)}")

    def on_term(*_):
        raise KeyboardInterrupt  # systemd 停止服務時也走下面的收尾（還原綠燈等）
    signal.signal(signal.SIGTERM, on_term)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        log("結束中…")
        server.server_close()
        if led:
            led.stop()
        if hub.reader:
            hub.reader.stop()


if __name__ == "__main__":
    main()
