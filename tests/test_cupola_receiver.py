"""依 FFmpeg 版本選 RTSP 逾時參數：4.x 用 stimeout（timeout 會變成監聽模式），5+ 用 timeout。"""
import unittest

from cupola_receiver import ffmpeg_timeout_option


class TimeoutOptionTest(unittest.TestCase):
    def test_ffmpeg4_uses_stimeout(self):
        info = "    avcodec:   YES (58.134.100)\n    avformat:                  YES (58.76.100)\n"
        self.assertEqual(ffmpeg_timeout_option(info), "stimeout;5000000")

    def test_ffmpeg5_plus_uses_timeout(self):
        info = "    avformat:                    YES (60.16.100)\n"
        self.assertEqual(ffmpeg_timeout_option(info), "timeout;5000000")

    def test_unknown_keeps_both(self):
        self.assertEqual(ffmpeg_timeout_option(""), "stimeout;5000000|timeout;5000000")


if __name__ == "__main__":
    unittest.main()
