"""每次通電錄固定時間：計時、重啟不重算、錄完關閉；錄轉送路徑時只關 record。"""
import os
import tempfile
import unittest

from rec_session import RecSession


class FakeMtx:
    def __init__(self):
        self.cfg = {"record": True, "sourceOnDemand": False}
        self.ready = False
        self.up = True
        self.patches = []

    def http(self, method, url, body=None):
        if not self.up:
            raise OSError("mediamtx down")
        if method == "GET" and "/v3/paths/get/" in url:
            return {"ready": self.ready}
        if method == "GET" and "/config/paths/get/" in url:
            return dict(self.cfg)
        if method == "PATCH":
            self.cfg.update(body)
            self.patches.append(dict(body))


class RecSessionTest(unittest.TestCase):
    def setUp(self):
        self.t = [100.0]
        self.mtx = FakeMtx()
        self.state = os.path.join(tempfile.mkdtemp(), "s.json")
        self.mounted = [True]

    def make(self, boot="A", **kw):
        return RecSession("cam", 600, http=self.mtx.http, clock=lambda: self.t[0], log=lambda m: None,
                          state_file=self.state, boot_id=lambda: boot,
                          can_record=lambda: self.mounted[0], **kw)

    def tick(self, s, sec=2, n=1):
        for _ in range(n):
            self.t[0] += sec
            s.check()

    def test_full_cycle(self):
        s = self.make()
        self.tick(s, n=10)
        self.assertIsNone(s.start, "攝影機沒連上不能開始計時")
        self.mtx.ready = True
        self.mounted[0] = False
        self.tick(s, n=5)
        self.assertIsNone(s.start, "隨身碟沒掛載不能開始計時")
        self.mounted[0] = True
        self.tick(s)
        start = s.start
        self.tick(s, 300)
        self.assertEqual(self.make().start, start, "服務重啟不重新計時")
        self.mtx.up = False
        self.tick(s, 200)
        self.mtx.up = True
        self.tick(s, 100)
        self.assertTrue(s.stopped)
        self.assertEqual(self.mtx.cfg, {"record": False, "sourceOnDemand": True})
        self.mtx.cfg["record"] = True          # MediaMTX 重啟又讀回 record: yes
        self.tick(s)
        self.assertFalse(self.mtx.cfg["record"])
        self.assertTrue(self.make().stopped)
        self.assertFalse(self.make("B").stopped, "重新通電要再錄一輪")

    def test_relay_path_only_turns_off_record(self):
        stopped = []
        s = self.make(stop_fields={"record": False}, on_stop=lambda: stopped.append(True))
        self.mtx.ready = True
        self.tick(s)
        self.tick(s, 601)
        self.assertTrue(s.stopped)
        self.assertEqual(stopped, [True])
        self.assertEqual(self.mtx.patches, [{"record": False}], "推流路徑不能設 sourceOnDemand")


if __name__ == "__main__":
    unittest.main()
