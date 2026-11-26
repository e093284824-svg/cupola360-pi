"""把 MediaMTX 某條串流的「影像」原封不動轉到另一條路徑（丟掉聲音），給錄影用。

為什麼要這個：攝影機主串流的聲音（AAC 48kHz）時間戳記比實際時間快約 6.8%，
MediaMTX 錄影時偵測到聲音和實際時間差超過 5 秒就會重設錄影，每 20～60 秒漏掉幾秒畫面；
MediaMTX 不能只錄其中一軌，攝影機網頁也沒有關聲音的選項，所以在這裡只轉影像。

做法（只用標準函式庫）：
- 用 RTSP over TCP 向 src（例如 rtsp://127.0.0.1:8554/cam）拉流，只 SETUP 影像那一軌
- 用 ANNOUNCE/RECORD 把影像推到 dst（例如 rtsp://127.0.0.1:8554/camv）
- RTP 封包內容和時間戳記都不改（影像時間戳記是準的），不解碼、不重新壓縮
- 斷線自動重連；stop() 後停止，src 沒人看時 MediaMTX 會自動停止向攝影機拉流
"""

import re
import socket
import struct
import threading
import time


class RtspConn:
    def __init__(self, url, timeout=10.0):
        m = re.match(r"rtsp://([^/:]+)(?::(\d+))?(/.*)?$", url)
        if not m:
            raise ValueError(f"不支援的網址：{url}")
        self.url = url
        self.sock = socket.create_connection((m.group(1), int(m.group(2) or 554)), timeout=timeout)
        self.f = self.sock.makefile("rb")
        self.cseq = 0
        self.session = None
        self.lock = threading.Lock()

    def close(self):
        # 可能從別的執行緒呼叫，而讀取的執行緒正卡在 self.f.read() 等資料（例如攝影機沒送畫面）。
        # 這時不能 f.close()：它要等那個 read 放開鎖，會整個卡住。
        # 只 shutdown + 關 socket：對方（MediaMTX）收到 FIN 會斷線，卡住的 read 就會返回，
        # 讀取的執行緒自己結束；檔案物件之後被回收時一起釋放。
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def send_request(self, method, url, headers=None, body=b""):
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}", "User-Agent: cupola-relay"]
        if self.session:
            lines.append(f"Session: {self.session}")
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        data = ("\r\n".join(lines) + "\r\n\r\n").encode() + body
        with self.lock:
            self.sock.sendall(data)

    def read_response(self, first=None):
        line = (first or b"") + self.f.readline()
        status = line.decode(errors="replace").strip()
        hdr = {}
        while True:
            raw = self.f.readline()
            if not raw:
                raise ConnectionError("連線被關閉")
            s = raw.decode(errors="replace").strip()
            if not s:
                break
            k, _, v = s.partition(":")
            hdr[k.strip().lower()] = v.strip()
        n = int(hdr.get("content-length", 0) or 0)
        body = self.f.read(n) if n else b""
        if "session" in hdr:
            self.session = hdr["session"].split(";")[0]
        return status, hdr, body

    def request(self, method, url, headers=None, body=b""):
        self.send_request(method, url, headers, body)
        while True:
            first = self.f.read(1)
            if not first:
                raise ConnectionError("連線被關閉")
            if first == b"$":  # 夾在中間的 RTP/RTCP，略過
                _ch, ln = struct.unpack(">BH", self.f.read(3))
                self.f.read(ln)
                continue
            status, hdr, body = self.read_response(first)
            if " 200 " not in status + " ":
                raise ConnectionError(f"{method} 失敗：{status}")
            return hdr, body

    def read_frame(self):
        """回傳 (channel, packet)；遇到 RTSP 回應（例如保活的回覆）就讀掉回傳 None。"""
        first = self.f.read(1)
        if not first:
            raise ConnectionError("連線被關閉")
        if first == b"$":
            hdr = self.f.read(3)
            if len(hdr) < 3:
                raise ConnectionError("連線被關閉")
            ch, ln = struct.unpack(">BH", hdr)
            pkt = self.f.read(ln)
            if len(pkt) < ln:
                raise ConnectionError("連線被關閉")
            return ch, pkt
        if first == b"R":
            self.read_response(first)
            return None
        return None

    def send_frame(self, ch, pkt):
        with self.lock:
            self.sock.sendall(b"$" + struct.pack(">BH", ch, len(pkt)) + pkt)


def video_only_sdp(sdp):
    """從 SDP 取出第一個影像段，回傳 (只含影像的 SDP, 影像段原本的 control)。"""
    text = sdp.replace("\r\n", "\n")
    head, *blocks = text.split("\nm=")
    for b in blocks:
        if b.startswith("video"):
            m = re.search(r"^a=control:(\S+)", b, re.M)
            ctrl = m.group(1) if m else ""
            b2 = re.sub(r"^a=control:\S+\n?", "", b, flags=re.M).rstrip("\n")
            sess = [ln for ln in head.split("\n") if ln and not ln.startswith("a=control")]
            out = "\r\n".join(sess) + "\r\nm=" + b2.replace("\n", "\r\n") + "\r\na=control:trackID=0\r\n"
            return out, ctrl
    raise ValueError("SDP 裡沒有影像")


class VideoRelay:
    def __init__(self, src, dst, log=print, retry=3.0, keepalive=20.0):
        self.src = src
        self.dst = dst
        self.src_path = src.rstrip("/").rsplit("/", 1)[-1]
        self.dst_path = dst.rstrip("/").rsplit("/", 1)[-1]
        self.log = log
        self.retry = retry
        self.keepalive = keepalive
        self.want = False
        self.connected = False
        self._thread = None
        self._conns = []
        self._lock = threading.Lock()

    def start(self):
        with self._lock:
            if self.want:
                return
            self.want = True
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        self.log(f"影像轉送：開始（{self.src} → {self.dst}，只轉影像）")

    def stop(self):
        with self._lock:
            if not self.want:
                return
            self.want = False
            conns = list(self._conns)
        for c in conns:
            c.close()
        self.log("影像轉送：停止")

    def reconnect(self):
        """關掉目前的連線，讓轉送重新連（看門狗發現轉送卡住、但來源正常時用）。"""
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            c.close()

    def _run(self):
        me = self._thread
        fails = 0
        while self.want and self._thread is me:
            try:
                self._relay_once()
                fails = 0
            except Exception as e:
                if self.want:
                    fails += 1
                    if fails in (1, 10) or fails % 100 == 0:
                        self.log(f"影像轉送：中斷，{self.retry:g} 秒後重連（{e}）")
            finally:
                self.connected = False
                with self._lock:
                    conns, self._conns = self._conns, []
                for c in conns:
                    c.close()
            if self.want:
                time.sleep(self.retry)

    def _relay_once(self):
        src = RtspConn(self.src)
        dst = RtspConn(self.dst)
        with self._lock:
            self._conns = [src, dst]
        if not self.want:
            return
        _h, sdp = src.request("DESCRIBE", self.src, {"Accept": "application/sdp"})
        out_sdp, ctrl = video_only_sdp(sdp.decode(errors="replace"))
        track = ctrl if ctrl.startswith("rtsp://") else self.src.rstrip("/") + "/" + ctrl
        src.request("SETUP", track, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
        dst.request("ANNOUNCE", self.dst, {"Content-Type": "application/sdp"}, out_sdp.encode())
        dst.request("SETUP", self.dst.rstrip("/") + "/trackID=0",
                    {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1;mode=record"})
        dst.request("RECORD", self.dst, {"Range": "npt=0.000-"})
        src.request("PLAY", self.src, {"Range": "npt=0.000-"})
        src.sock.settimeout(10.0)
        dst.sock.settimeout(None)
        # dst 的 MediaMTX 可能回 RTCP，另開執行緒讀掉，避免 TCP 緩衝塞滿
        threading.Thread(target=self._drain, args=(dst,), daemon=True).start()
        self.connected = True
        last_ka = time.monotonic()
        while self.want:
            fr = src.read_frame()
            if fr and fr[0] == 0:
                dst.send_frame(0, fr[1])
            now = time.monotonic()
            if now - last_ka >= self.keepalive:
                src.send_request("GET_PARAMETER", self.src)
                last_ka = now

    @staticmethod
    def _drain(conn):
        try:
            while conn.read_frame() is not False:
                pass
        except Exception:
            pass

    def status(self):
        return {"src": self.src, "dst": self.dst, "running": self.want, "connected": self.connected}
