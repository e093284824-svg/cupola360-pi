"""影像＋聲音轉送：SDP 保留兩軌、聲音時間戳記依實際時間修正、影像原封不動。"""
import struct
import time
import unittest

from rtp_relay import AudioRetimer, AvRelay, av_sdp
from tests.test_rtp_relay import SDP, FakeRtspServer, rtp

SDP_AAC = SDP.replace("a=rtpmap:97 mpeg4-generic/48000/2\r\n",
                      "a=rtpmap:97 mpeg4-generic/48000/2\r\n"
                      "a=fmtp:97 streamtype=5; mode=AAC-hbr; sizelength=13; indexlength=3; indexdeltalength=3\r\n")


def aac(seq, ts, n_au=1, cc=0):
    """AAC RTP 封包：AU-headers-length = 16 位元 × AU 數。"""
    head = struct.pack(">BBHII", 0x80 | cc, 97, seq & 0xFFFF, ts & 0xFFFFFFFF, 5678) + b"\0\0\0\0" * cc
    return head + struct.pack(">H", 16 * n_au) + b"\x01\x00" * n_au + b"\xaa" * 100


def ts_of(p):
    return struct.unpack(">I", p[4:8])[0]


def seq_of(p):
    return struct.unpack(">H", p[2:4])[0]


class AvSdpTest(unittest.TestCase):
    def test_keeps_video_and_audio(self):
        out, vctrl, actrl, info = av_sdp(SDP_AAC)
        self.assertEqual((vctrl, actrl), ("trackID=0", "trackID=1"))
        self.assertIn("m=video", out)
        self.assertIn("m=audio", out)
        self.assertIn("a=control:trackID=0", out)
        self.assertIn("a=control:trackID=1", out)
        self.assertEqual(out.count("a=control:"), 2)
        self.assertEqual(info, {"rate": 48000, "sizelength": 13, "indexlength": 3})

    def test_no_audio(self):
        out, _v, actrl, info = av_sdp(SDP.split("m=audio")[0])
        self.assertIsNone(actrl)
        self.assertIsNone(info)
        self.assertNotIn("m=audio", out)


class RetimerTest(unittest.TestCase):
    def run_stream(self, speed, seconds=60.0, rate=48000, n_au=1, start_burst=0):
        """模擬攝影機：每個封包 n_au×1024 個取樣，實際以 speed 倍速送來（>1 代表聲音跑太快）。"""
        t = [0.0]
        r = AudioRetimer(rate, clock=lambda: t[0])
        frame_s = 1024 * n_au / rate
        out = []
        cam_ts = 1_000_000
        seq = 65530                       # 測序號跨過 65535
        n = int(seconds / frame_s * speed) + start_burst
        for i in range(n):
            if i >= start_burst:
                t[0] += frame_s / speed
            p = r.process(aac(seq, cam_ts, n_au))
            cam_ts += int(1024 * n_au * 1.068)   # 攝影機原本的時間戳記也是錯的（快 6.8%）
            seq += 1
            if p is not None:
                out.append((t[0], p))
        return r, out

    def assert_in_sync(self, r, out, rate=48000):
        first_ts = ts_of(out[0][1])
        for wall, p in out:
            audio_s = ((ts_of(p) - first_ts) & 0xFFFFFFFF) / rate
            self.assertLess(abs(audio_s - wall), 0.35, f"聲音和實際時間差太多：{audio_s:.2f} vs {wall:.2f}")
        seqs = [seq_of(p) for _, p in out]
        self.assertEqual(seqs, [(seqs[0] + i) & 0xFFFF for i in range(len(seqs))], "序號要連續")
        steps = {(ts_of(b) - ts_of(a)) & 0xFFFFFFFF for (_, a), (_, b) in zip(out, out[1:])}
        return steps

    def test_real_time_audio_passes_unchanged_rate(self):
        r, out = self.run_stream(1.0)
        self.assertEqual(r.dropped, 0)
        self.assertEqual(self.assert_in_sync(r, out), {1024})

    def test_fast_audio_is_trimmed_to_real_time(self):
        r, out = self.run_stream(1.05)        # 聲音快 5%
        self.assertGreater(r.dropped, 0)
        self.assertLess(r.dropped / (r.dropped + r.sent), 0.06)
        steps = self.assert_in_sync(r, out)
        self.assertEqual(steps, {1024}, "送出的封包時間戳記要照取樣數連續")

    def test_startup_burst_is_dropped(self):
        r, out = self.run_stream(1.0, start_burst=150)   # 一開始一次塞 150 個（約 3.2 秒）
        self.assertGreaterEqual(r.dropped, 130)
        self.assert_in_sync(r, out)

    def test_two_aus_per_packet(self):
        r, out = self.run_stream(1.0, n_au=2)
        self.assertEqual(self.assert_in_sync(r, out), {2048})

    def test_long_stall_jumps_forward(self):
        t = [0.0]
        r = AudioRetimer(clock=lambda: t[0])
        first = r.process(aac(1, 0))
        t[0] = 5.0                                         # 網路卡住 5 秒
        p = r.process(aac(2, 1024))
        self.assertEqual(r.jumps, 1)
        self.assertAlmostEqual(((ts_of(p) - ts_of(first)) & 0xFFFFFFFF) / 48000, 5.0, delta=0.05)

    def test_csrc_header_parsed(self):
        t = [0.0]
        r = AudioRetimer(clock=lambda: t[0])
        r.process(aac(1, 0, n_au=2, cc=2))
        t[0] += 2048 / 48000
        p = r.process(aac(2, 9999, n_au=2, cc=2))
        self.assertEqual(ts_of(p) - 0, 2048)

    def test_garbage_dropped(self):
        r = AudioRetimer(clock=lambda: 0.0)
        self.assertIsNone(r.process(b"\x00" * 5))
        self.assertIsNone(r.process(b"\x00" * 20))          # 不是 RTP v2


class FakeAvServer(FakeRtspServer):
    def _handle(self, conn):
        import tests.test_rtp_relay as base
        old = base.SDP
        base.SDP = SDP_AAC
        try:
            super()._handle(conn)
        finally:
            base.SDP = old


class AvRelayTest(unittest.TestCase):
    def test_forwards_video_unchanged_and_audio_retimed(self):
        src, dst = FakeAvServer(), FakeRtspServer()
        self.addCleanup(src.close)
        self.addCleanup(dst.close)
        relay = AvRelay(f"rtsp://127.0.0.1:{src.port}/cam", f"rtsp://127.0.0.1:{dst.port}/camr",
                        log=lambda *_: None)
        relay.start()
        deadline = time.time() + 5
        while sum(1 for ch, _ in dst.received if ch == 0) < 50 and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        relay.stop()
        video = [p for ch, p in dst.received if ch == 0]
        audio = [p for ch, p in dst.received if ch == 2]
        self.assertEqual(video, [rtp(i) for i in range(1, 51)], "影像要原封不動")
        self.assertGreater(len(audio), 0, "聲音要轉過去")
        self.assertIn("m=video", dst.announced)
        self.assertIn("m=audio", dst.announced)
        self.assertEqual(dst.methods[:4], ["ANNOUNCE", "SETUP", "SETUP", "RECORD"])
        self.assertIn("audio", relay.status())


if __name__ == "__main__":
    unittest.main()
