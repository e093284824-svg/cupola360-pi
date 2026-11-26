"""影像轉送：SDP 只留影像；實際用假的 RTSP 來源／目的確認只轉影像、封包格式正確。"""
import socket
import struct
import threading
import time
import unittest

from rtp_relay import VideoRelay, video_only_sdp

SDP = ("v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Session\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\n"
       "m=video 0 RTP/AVP 96\r\na=control:trackID=0\r\na=rtpmap:96 H264/90000\r\n"
       "a=fmtp:96 packetization-mode=1; profile-level-id=640029\r\n"
       "m=audio 0 RTP/AVP 97\r\na=control:trackID=1\r\na=rtpmap:97 mpeg4-generic/48000/2\r\n")


def rtp(seq):
    return struct.pack(">BBHII", 0x80, 96, seq, seq * 3000, 1234) + bytes([seq % 256]) * 200


class FakeRtspServer:
    """很簡單的 RTSP 伺服器：當來源時回應 DESCRIBE/SETUP/PLAY 後送影像（ch0）和聲音（ch2）；
    當目的時接受 ANNOUNCE/SETUP/RECORD 並收下推過來的封包。"""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.announced = None
        self.received = []
        self.methods = []
        self.stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        f = conn.makefile("rb")
        try:
            while True:
                b = f.read(1)
                if not b:
                    conn.close()        # 跟 MediaMTX 一樣：對方斷線就關掉連線
                    return
                if b == b"$":
                    ch, ln = struct.unpack(">BH", f.read(3))
                    self.received.append((ch, f.read(ln)))
                    continue
                line = (b + f.readline()).decode()
                method = line.split()[0]
                hdr = {}
                while True:
                    raw = f.readline().decode().strip()
                    if not raw:
                        break
                    k, _, v = raw.partition(":")
                    hdr[k.strip().lower()] = v.strip()
                body = f.read(int(hdr["content-length"])) if "content-length" in hdr else b""
                self.methods.append(method)
                extra, out = "", b""
                if method == "DESCRIBE":
                    out = SDP.encode()
                    extra = f"Content-Type: application/sdp\r\nContent-Length: {len(out)}\r\n"
                elif method == "ANNOUNCE":
                    self.announced = body.decode()
                elif method == "SETUP":
                    extra = "Session: 12345;timeout=60\r\nTransport: " + hdr.get("transport", "") + "\r\n"
                cseq = hdr.get("cseq", "0")
                conn.sendall(f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\n{extra}\r\n".encode() + out)
                if method == "PLAY":
                    threading.Thread(target=self._send_media, args=(conn,), daemon=True).start()
        except OSError:
            pass

    def _send_media(self, conn):
        try:
            for i in range(1, 51):
                if self.stop:
                    return
                for ch in (0, 2):                     # 影像 ch0、聲音 ch2
                    pkt = rtp(i)
                    conn.sendall(b"$" + struct.pack(">BH", ch, len(pkt)) + pkt)
                time.sleep(0.005)
        except OSError:
            pass

    def close(self):
        self.stop = True
        self.sock.close()


class SdpTest(unittest.TestCase):
    def test_video_only(self):
        out, ctrl = video_only_sdp(SDP)
        self.assertEqual(ctrl, "trackID=0")
        self.assertIn("m=video", out)
        self.assertNotIn("m=audio", out)
        self.assertNotIn("mpeg4-generic", out)
        self.assertIn("a=fmtp:96 packetization-mode=1", out)
        self.assertEqual(out.count("a=control:"), 1)


class RelayTest(unittest.TestCase):
    def make(self, **kw):
        self.src, self.dst = FakeRtspServer(), FakeRtspServer()
        self.addCleanup(self.src.close)
        self.addCleanup(self.dst.close)
        return VideoRelay(f"rtsp://127.0.0.1:{self.src.port}/cam",
                          f"rtsp://127.0.0.1:{self.dst.port}/camv", log=lambda *_: None, **kw)

    def test_forwards_only_video_unchanged(self):
        relay = self.make()
        self.assertEqual((relay.src_path, relay.dst_path), ("cam", "camv"))
        relay.start()
        deadline = time.time() + 5
        while len(self.dst.received) < 50 and time.time() < deadline:
            time.sleep(0.05)
        relay.stop()
        self.assertEqual(len(self.dst.received), 50)
        self.assertTrue(all(ch == 0 for ch, _ in self.dst.received), "聲音不能轉過去")
        self.assertEqual([p for _, p in self.dst.received], [rtp(i) for i in range(1, 51)])
        self.assertIn("m=video", self.dst.announced)
        self.assertNotIn("m=audio", self.dst.announced)
        self.assertEqual(self.dst.methods[:3], ["ANNOUNCE", "SETUP", "RECORD"])

    def test_reconnect_reopens_connection(self):
        relay = self.make(retry=0.1)
        relay.start()
        time.sleep(0.6)
        relay.reconnect()
        time.sleep(1.0)
        relay.stop()
        self.assertGreaterEqual(self.dst.methods.count("ANNOUNCE"), 2)


if __name__ == "__main__":
    unittest.main()
