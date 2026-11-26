#!/usr/bin/env python3
"""在樹莓派上接收 Cupola360 攝影機的 RTSP 影像。

功能：
  - 用 OpenCV（FFmpeg 後端）接收 RTSP，預設走 TCP，比較不會花屏
  - 背景執行緒持續讀取，只保留最新一張畫面，避免延遲越積越多
  - 斷線自動重連
  - 可選：開視窗顯示、定時截圖、錄影成 MP4

範例：
  python3 cupola_receiver.py --url rtsp://192.168.1.100:554/streaming --show
  python3 cupola_receiver.py --url rtsp://admin:pass@192.168.1.100:554/streaming --snapshot-every 10
  python3 cupola_receiver.py --record out.mp4 --record-fps 10   # 網址也可放在環境變數 CUPOLA_RTSP_URL
"""

import argparse
import os
import re
import signal
import sys
import threading
import time
from datetime import datetime


def parse_args():
    p = argparse.ArgumentParser(description="接收 Cupola360 RTSP 影像")
    p.add_argument("--url", default=os.environ.get("CUPOLA_RTSP_URL"),
                   help="RTSP 網址，例如 rtsp://IP:554/streaming（也可用環境變數 CUPOLA_RTSP_URL）")
    p.add_argument("--udp", action="store_true", help="改用 UDP 傳輸（預設 TCP）")
    p.add_argument("--show", action="store_true", help="開視窗顯示畫面（需要桌面環境），按 q 離開、s 截圖")
    p.add_argument("--display-width", type=int, default=1280, help="顯示視窗寬度（只影響顯示，預設 1280）")
    p.add_argument("--snapshot-dir", default="snapshots", help="截圖存放資料夾（預設 snapshots）")
    p.add_argument("--snapshot-every", type=float, default=0, help="每隔幾秒自動截圖一次，0 表示不自動截圖")
    p.add_argument("--record", help="錄影輸出檔名，例如 out.mp4")
    p.add_argument("--record-fps", type=float, default=15, help="錄影的幀率（預設 15）")
    p.add_argument("--reconnect-delay", type=float, default=3, help="斷線後幾秒重連（預設 3）")
    args = p.parse_args()
    if not args.url:
        p.error("請用 --url 或環境變數 CUPOLA_RTSP_URL 指定 RTSP 網址")
    return args


def mask_url(url):
    """記錄訊息時把網址裡的密碼遮掉。"""
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        cred, host = rest.rsplit("@", 1)
        user = cred.split(":", 1)[0]
        return f"{scheme}://{user}:***@{host}"
    return url


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def ffmpeg_timeout_option(build_info, usec=5000000):
    """依 OpenCV 用的 FFmpeg 版本選 RTSP 連線逾時參數（單位微秒，預設 5 秒）。

    FFmpeg 4.x（avformat 58，例如 Jetson JetPack 內建的 OpenCV）：RTSP 的 timeout 是
    「等別人連進來」的時間，會讓 FFmpeg 改成監聽模式而打不開攝影機，要用 stimeout。
    FFmpeg 5 以後（avformat 59+，例如 pip 的 opencv-python）：stimeout 拿掉了，改用 timeout。
    看不出版本時兩個都給（舊行為，樹莓派上可用）。
    """
    m = re.search(r"avformat:\s*YES\s*\((\d+)\.", build_info or "")
    if not m:
        return f"stimeout;{usec}|timeout;{usec}"
    return f"stimeout;{usec}" if int(m.group(1)) < 59 else f"timeout;{usec}"


class StreamReader:
    """背景讀取 RTSP，只保留最新畫面；斷線會自動重連。"""

    def __init__(self, url, use_udp=False, reconnect_delay=3.0):
        self.url = url
        self.reconnect_delay = reconnect_delay
        # 必須在開啟 VideoCapture 之前設定 FFmpeg 參數
        transport = "udp" if use_udp else "tcp"
        import cv2
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
            f"rtsp_transport;{transport}|" + ffmpeg_timeout_option(cv2.getBuildInformation())
        )
        self._lock = threading.Lock()
        self._frame = None
        self._frame_id = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.connected = False

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)

    def latest(self):
        """回傳 (frame_id, frame)；還沒有畫面時 frame 為 None。"""
        with self._lock:
            return self._frame_id, self._frame

    def _run(self):
        import cv2
        while not self._stop.is_set():
            log(f"連線中：{mask_url(self.url)}")
            cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                log(f"無法開啟串流，{self.reconnect_delay} 秒後重試")
                cap.release()
                self._stop.wait(self.reconnect_delay)
                continue
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            self.connected = True
            log("已連線")
            fails = 0
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok:
                    fails += 1
                    if fails >= 30:
                        break
                    continue
                fails = 0
                with self._lock:
                    self._frame = frame
                    self._frame_id += 1
            self.connected = False
            cap.release()
            if not self._stop.is_set():
                log(f"串流中斷，{self.reconnect_delay} 秒後重連")
                self._stop.wait(self.reconnect_delay)


def save_snapshot(cv2, frame, folder):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"snap_{datetime.now():%Y%m%d_%H%M%S_%f}.jpg")
    cv2.imwrite(path, frame)
    log(f"已截圖：{path}")


def main():
    args = parse_args()
    import cv2

    reader = StreamReader(args.url, args.udp, args.reconnect_delay).start()

    stopping = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())

    writer = None
    last_id = 0
    last_snap = 0.0
    fps_count, fps_t0 = 0, time.time()
    record_interval = 1.0 / args.record_fps if args.record_fps > 0 else 0
    last_record = 0.0

    try:
        while not stopping.is_set():
            frame_id, frame = reader.latest()
            if frame is None or frame_id == last_id:
                time.sleep(0.005)
                if args.show and cv2.waitKey(1) & 0xFF == ord("q"):
                    break
                continue
            last_id = frame_id
            now = time.time()

            # 每 5 秒印一次狀態
            fps_count += 1
            if now - fps_t0 >= 5:
                h, w = frame.shape[:2]
                log(f"解析度 {w}x{h}，處理速度 {fps_count / (now - fps_t0):.1f} fps")
                fps_count, fps_t0 = 0, now

            # 在這裡加入你自己的影像處理，例如 AI 辨識
            # result = my_model(frame)

            if args.snapshot_every > 0 and now - last_snap >= args.snapshot_every:
                save_snapshot(cv2, frame, args.snapshot_dir)
                last_snap = now

            if args.record and now - last_record >= record_interval:
                if writer is None:
                    h, w = frame.shape[:2]
                    writer = cv2.VideoWriter(args.record, cv2.VideoWriter_fourcc(*"mp4v"),
                                             args.record_fps, (w, h))
                    if not writer.isOpened():
                        log(f"無法建立錄影檔：{args.record}")
                        args.record, writer = None, None
                    else:
                        log(f"開始錄影：{args.record}")
                if writer is not None:
                    writer.write(frame)
                last_record = now

            if args.show:
                h, w = frame.shape[:2]
                scale = args.display_width / w
                view = cv2.resize(frame, (args.display_width, int(h * scale))) if scale < 1 else frame
                cv2.imshow("Cupola360", view)
                key = cv2.waitKey(1) & 0xFF
                if key == ord("q"):
                    break
                if key == ord("s"):
                    save_snapshot(cv2, frame, args.snapshot_dir)
    finally:
        log("結束中…")
        reader.stop()
        if writer is not None:
            writer.release()
            log(f"錄影已存檔：{args.record}")
        if args.show:
            cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    sys.exit(main())
