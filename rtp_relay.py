"""把 MediaMTX 某條串流轉到另一條路徑給錄影用：只轉影像（VideoRelay），或影像＋修正過的聲音（AvRelay）。

為什麼要這個：攝影機主串流的聲音（AAC 48kHz）時間戳記會比實際時間快（Orin 約 6.8%；
樹莓派實測剛開始串流的頭 1 分鐘約快 4%），MediaMTX 錄影時偵測到時間對不上就會重設錄影，
每次漏掉幾秒畫面；MediaMTX 不能只錄其中一軌，攝影機網頁也沒有關聲音的選項。

做法（只用標準函式庫）：
- 用 RTSP over TCP 向 src（例如 rtsp://127.0.0.1:8554/cam）拉流
- 用 ANNOUNCE/RECORD 推到 dst（例如 rtsp://127.0.0.1:8554/camv 或 camr）
- 影像 RTP 封包內容和時間戳記都不改（影像時間戳記是準的），不解碼、不重新壓縮
- AvRelay 另外轉聲音：依「實際收到的時間」重新標聲音時間戳記（AudioRetimer），
  聲音跑太快就丟掉多出來的封包（每個約 21ms），所以錄影有聲音、又不會被重設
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


def _media_blocks(sdp):
    """把 SDP 拆成 (session 開頭幾行, [(media 種類, 這段內容不含 a=control, 原本的 control), ...])。"""
    text = sdp.replace("\r\n", "\n")
    head, *blocks = text.split("\nm=")
    sess = [ln for ln in head.split("\n") if ln and not ln.startswith("a=control")]
    out = []
    for b in blocks:
        m = re.search(r"^a=control:(\S+)", b, re.M)
        ctrl = m.group(1) if m else ""
        body = re.sub(r"^a=control:\S+\n?", "", b, flags=re.M).rstrip("\n")
        out.append((b.split(" ", 1)[0], body, ctrl))
    return sess, out


def av_sdp(sdp):
    """取出第一個影像段和第一個聲音段，回傳 (新的 SDP, 影像 control, 聲音 control 或 None, 聲音資訊)。

    新 SDP 裡影像是 trackID=0、聲音是 trackID=1；沒有聲音時只含影像。
    聲音資訊：{"rate": 取樣率, "sizelength": AU 大小欄位位元數, "indexlength": ...}（AAC/MPEG4-GENERIC）。
    """
    sess, blocks = _media_blocks(sdp)
    video = next((b for b in blocks if b[0] == "video"), None)
    if video is None:
        raise ValueError("SDP 裡沒有影像")
    audio = next((b for b in blocks if b[0] == "audio"), None)
    parts = ["\r\n".join(sess), "m=" + video[1].replace("\n", "\r\n") + "\r\na=control:trackID=0"]
    info = None
    if audio is not None:
        parts.append("m=" + audio[1].replace("\n", "\r\n") + "\r\na=control:trackID=1")
        rate = re.search(r"^a=rtpmap:\d+ [^/\s]+/(\d+)", audio[1], re.M)
        size = re.search(r"sizelength=(\d+)", audio[1], re.I)
        index = re.search(r"indexlength=(\d+)", audio[1], re.I)
        info = {"rate": int(rate.group(1)) if rate else 48000,
                "sizelength": int(size.group(1)) if size else 13,
                "indexlength": int(index.group(1)) if index else 3}
    return "\r\n".join(parts) + "\r\n", video[2], (audio[2] if audio else None), info


class AudioRetimer:
    """依實際收到的時間重新標聲音 RTP 時間戳記，讓聲音跟實際時間（也就是影像）對得上。

    - 每個 AAC 封包含幾個 AU（一個 AU = 1024 個取樣），時間戳記照取樣數連續往上加
    - 聲音比實際時間超前 ahead_s 以上：丟掉這個封包（攝影機聲音跑太快或開頭一次送一大堆）
    - 聲音比實際時間落後 behind_s 以上（網路卡住很久）：直接跳到現在，中間就是一段空白
    - 序號重新連續編號，丟封包不會被當成掉封包
    """

    def __init__(self, rate=48000, sizelength=13, indexlength=3, ahead_s=0.3, behind_s=1.0,
                 clock=time.monotonic):
        self.rate = rate
        self.au_bits = sizelength + indexlength
        self.ahead = ahead_s * rate
        self.behind = behind_s * rate
        self.clock = clock
        self.t0 = None
        self.ts0 = 0
        self.pos = 0          # 已送出的取樣數（新的時間軸）
        self.seq = None
        self.dropped = 0
        self.jumps = 0
        self.sent = 0

    def _au_count(self, payload):
        if len(payload) < 2 or self.au_bits <= 0:
            return 1
        bits = (payload[0] << 8) | payload[1]
        n = bits // self.au_bits
        return n if 1 <= n <= 16 else 1

    def process(self, pkt):
        """回傳要送出的封包（bytes），要丟掉時回傳 None。"""
        if len(pkt) < 12 or (pkt[0] >> 6) != 2:
            return None
        cc = pkt[0] & 0x0F
        off = 12 + 4 * cc
        if pkt[0] & 0x10 and len(pkt) >= off + 4:          # RTP 延伸標頭
            off += 4 + 4 * struct.unpack(">H", pkt[off + 2:off + 4])[0]
        samples = 1024 * self._au_count(pkt[off:])
        now = self.clock()
        if self.t0 is None:
            self.t0 = now
            self.ts0 = struct.unpack(">I", pkt[4:8])[0]
            self.seq = struct.unpack(">H", pkt[2:4])[0]
        ideal = (now - self.t0) * self.rate
        if self.pos + samples > ideal + self.ahead:
            self.dropped += 1
            return None
        if self.pos < ideal - self.behind:
            self.pos = int(ideal)
            self.jumps += 1
        out = bytearray(pkt)
        out[2:4] = struct.pack(">H", self.seq & 0xFFFF)
        out[4:8] = struct.pack(">I", (self.ts0 + self.pos) & 0xFFFFFFFF)
        self.seq += 1
        self.pos += samples
        self.sent += 1
        return bytes(out)


class AudioDelay:
    """讓聲音跟影像的時間軸對齊：量影像時間戳記比實際時間超前多少（lead），聲音就晚多少再送。

    攝影機每次開始送主串流時，會先一口氣送出上一個關鍵畫面之後存著的畫面（GOP 60 ＝ 最多 3 秒），
    之後影像時間戳記就一直比實際時間超前 0～3 秒（每次不一樣）；聲音則照實際時間來。
    MediaMTX 以每一軌第一個封包「收到的時間」對齊兩軌，所以聲音會落後 lead 秒：
    錄影每段開頭的那 lead 秒聲音被丟掉、聲音也和畫面不同步（2026-12-01 實測 lead 0.2～2.9 秒）。

    - 影像：每張畫面最後一個封包（marker）算 lead＝影像時間軸現在的位置 − 實際時間，取最近 window_s 秒的最大值
    - 聲音：先排隊，收到後再等 lead 秒才放出去；第一個影像封包後等 settle_s 秒（開頭那批舊畫面送完）才開始放
    - 一直沒有影像（no_video_s 秒）就當 lead＝0，照收到就送
    """

    def __init__(self, video_rate=90000, settle_s=3.0, window_s=5.0, no_video_s=5.0, max_queue_s=5.0):
        self.video_rate = video_rate
        self.settle = settle_s
        self.window = window_s
        self.no_video = no_video_s
        self.max_queue = max_queue_s
        self.t_start = None
        self.v_arr0 = None
        self.v_ts_last = None
        self.v_pos = 0            # 影像時間軸（取樣數，展開 32 位元繞回）
        self._leads = []          # (收到時間, lead)，遞減排列，用來取視窗最大值
        self.lead = 0.0
        self.started = False
        self.queue = []           # (收到時間, 封包)
        self.discarded = 0

    def video(self, pkt, now):
        if self.t_start is None:
            self.t_start = now
        if len(pkt) < 12 or not (pkt[1] & 0x80):
            return
        ts = struct.unpack(">I", pkt[4:8])[0]
        if self.v_arr0 is None:
            self.v_arr0 = now
            self.v_ts_last = ts
        d = (ts - self.v_ts_last) & 0xFFFFFFFF
        if d >= 0x80000000:
            d -= 0x100000000
        self.v_ts_last = ts
        self.v_pos += d
        lead = self.v_pos / self.video_rate - (now - self.v_arr0)
        while self._leads and self._leads[-1][1] <= lead:
            self._leads.pop()
        self._leads.append((now, lead))
        while self._leads[0][0] < now - self.window:
            self._leads.pop(0)
        self.lead = max(0.0, self._leads[0][1])

    def audio(self, pkt, now):
        if self.t_start is None:
            self.t_start = now
        self.queue.append((now, pkt))
        while self.queue and self.queue[0][0] < now - self.max_queue:   # 不讓佇列無限長
            self.queue.pop(0)
            self.discarded += 1

    def release(self, now):
        """回傳現在可以送出的聲音封包。"""
        if not self.started:
            if self.v_arr0 is not None:
                ready = now - self.v_arr0 >= self.settle
            else:
                ready = self.t_start is not None and now - self.t_start >= self.no_video
            if not ready:
                return []
            self.started = True
            # 開頭排太久的（收到時間 + lead 早就過了）丟掉，第一個送出的封包要剛好對齊
            while self.queue and self.queue[0][0] + self.lead < now - 0.05:
                self.queue.pop(0)
                self.discarded += 1
        out = []
        while self.queue and self.queue[0][0] + self.lead <= now:
            out.append(self.queue.pop(0)[1])
        return out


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


class AvRelay(VideoRelay):
    """影像原封不動＋聲音修正時間戳記後一起轉送（錄影要有聲音時用）。"""

    label = "影像＋聲音"

    def __init__(self, *args, retimer_factory=AudioRetimer, delay_factory=AudioDelay, **kwargs):
        super().__init__(*args, **kwargs)
        self.retimer_factory = retimer_factory
        self.delay_factory = delay_factory
        self.retimer = None
        self.delay = None

    def start(self):
        with self._lock:
            if self.want:
                return
            self.want = True
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        self.log(f"影像轉送：開始（{self.src} → {self.dst}，影像＋聲音，聲音對齊影像時間軸）")

    def _relay_once(self):
        src = RtspConn(self.src)
        dst = RtspConn(self.dst)
        with self._lock:
            self._conns = [src, dst]
        if not self.want:
            return
        _h, sdp = src.request("DESCRIBE", self.src, {"Accept": "application/sdp"})
        out_sdp, vctrl, actrl, ainfo = av_sdp(sdp.decode(errors="replace"))
        base = self.src.rstrip("/") + "/"
        vtrack = vctrl if vctrl.startswith("rtsp://") else base + vctrl
        src.request("SETUP", vtrack, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
        if actrl is not None:
            atrack = actrl if actrl.startswith("rtsp://") else base + actrl
            src.request("SETUP", atrack, {"Transport": "RTP/AVP/TCP;unicast;interleaved=2-3"})
        dst.request("ANNOUNCE", self.dst, {"Content-Type": "application/sdp"}, out_sdp.encode())
        dst.request("SETUP", self.dst.rstrip("/") + "/trackID=0",
                    {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1;mode=record"})
        if actrl is not None:
            dst.request("SETUP", self.dst.rstrip("/") + "/trackID=1",
                        {"Transport": "RTP/AVP/TCP;unicast;interleaved=2-3;mode=record"})
        dst.request("RECORD", self.dst, {"Range": "npt=0.000-"})
        src.request("PLAY", self.src, {"Range": "npt=0.000-"})
        src.sock.settimeout(10.0)
        dst.sock.settimeout(None)
        threading.Thread(target=self._drain, args=(dst,), daemon=True).start()
        self.retimer = self.retimer_factory(**ainfo) if ainfo else None
        self.delay = delay = self.delay_factory() if ainfo else None
        self.connected = True
        last_ka = time.monotonic()
        logged = False
        while self.want:
            fr = src.read_frame()
            now = time.monotonic()
            if fr:
                if fr[0] == 0:
                    dst.send_frame(0, fr[1])
                    if delay is not None:
                        delay.video(fr[1], now)
                elif fr[0] == 2 and delay is not None:
                    delay.audio(fr[1], now)
            if delay is not None:
                for pkt in delay.release(now):
                    out = self.retimer.process(pkt)
                    if out is not None:
                        dst.send_frame(2, out)
                if delay.started and not logged:
                    logged = True
                    self.log(f"影像轉送：影像時間軸超前 {delay.lead:.2f} 秒，聲音延後同樣時間送出以對齊")
            if now - last_ka >= self.keepalive:
                src.send_request("GET_PARAMETER", self.src)
                last_ka = now

    def status(self):
        st = super().status()
        r = self.retimer
        if r is not None:
            st["audio"] = {"sent": r.sent, "dropped": r.dropped, "jumps": r.jumps}
        d = self.delay
        if d is not None:
            st.setdefault("audio", {}).update(
                {"video_lead_s": round(d.lead, 3), "queued": len(d.queue), "discarded": d.discarded})
        return st
