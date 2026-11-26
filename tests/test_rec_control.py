"""錄影開關：狀態保存、MediaMTX 設定同步、錄影碟、轉送、停止警告、同時呼叫。"""
import os
import tempfile
import threading
import time
import unittest

from rec_control import RecControl


class FakeMtx:
    def __init__(self, record=True, ready=True, delay=0.0):
        self.cfg = {"record": record, "sourceOnDemand": not record}
        self.ready = ready
        self.patches = []
        self.delay = delay

    def http(self, method, url, body=None):
        if self.delay:
            time.sleep(self.delay)
        if method == "PATCH":
            self.patches.append(dict(body))
            self.cfg.update(body)
            return None
        if "/config/" in url:
            return dict(self.cfg)
        return {"ready": self.ready and self.cfg["record"]}


class FakeRelay:
    def __init__(self):
        self.running = False
        self.starts = 0
        self.stops = 0

    def start(self):
        if not self.running:
            self.starts += 1
        self.running = True

    def stop(self):
        if self.running:
            self.stops += 1
        self.running = False


class RecControlTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.state = os.path.join(self.dir, "rec_state.json")
        self.logs = []

    def make(self, mtx, **kw):
        return RecControl("cam", self.state, http=mtx.http, log=self.logs.append, **kw)

    def test_default_on_and_no_patch_when_already_recording(self):
        m = FakeMtx(record=True)
        c = self.make(m)
        c.check()
        self.assertTrue(c.enabled)
        self.assertTrue(c.active)
        self.assertEqual(m.patches, [])

    def test_stop_patches_record_and_on_demand(self):
        m = FakeMtx()
        c = self.make(m)
        c.set(False)
        self.assertEqual(m.cfg, {"record": False, "sourceOnDemand": True})
        self.assertFalse(c.active)

    def test_state_survives_restart(self):
        m = FakeMtx()
        self.make(m).set(False)
        self.assertFalse(self.make(m).enabled)
        self.make(m).set(True)
        self.assertTrue(self.make(m).enabled)

    def test_reapplies_off_after_mediamtx_restart(self):
        m = FakeMtx()
        c = self.make(m)
        c.set(False)
        m.cfg["record"] = True          # MediaMTX 重啟後讀回設定檔 record: yes
        c.check()
        self.assertFalse(m.cfg["record"])

    def test_pauses_when_disk_missing_and_resumes(self):
        m = FakeMtx()
        disk = {"ok": True}
        c = self.make(m, can_record=lambda: disk["ok"])
        c.check()
        disk["ok"] = False
        c.check()
        self.assertFalse(m.cfg["record"])
        self.assertFalse(c.disk_ok)
        self.assertTrue(c.enabled)      # 使用者的選擇不變
        disk["ok"] = True
        c.check()
        self.assertTrue(m.cfg["record"])

    def test_relay_follows_switch_and_only_record_is_patched(self):
        m = FakeMtx()
        r = FakeRelay()
        c = self.make(m, relay=r)
        c.check()
        self.assertTrue(r.running)
        c.set(False)
        self.assertFalse(r.running)
        self.assertEqual(m.patches[-1], {"record": False})   # 推流路徑不能設 sourceOnDemand
        c.set(True)
        self.assertTrue(r.running)

    def test_stall_warning(self):
        m = FakeMtx()
        t = {"now": 1000.0}
        last = {"v": None}
        c = self.make(m, last_write=lambda: last["v"], stall_after=120, clock=lambda: t["now"])
        c.check()
        t["now"] += 100
        c.check()
        self.assertFalse(c.stalled, "剛開始錄的前 2 分鐘不警告")
        t["now"] += 30
        c.check()
        self.assertTrue(c.stalled)
        last["v"] = t["now"] - 5
        c.check()
        self.assertFalse(c.stalled, "又有新檔就解除")
        t["now"] += 200
        c.check()
        self.assertTrue(c.stalled)
        c.set(False)
        self.assertFalse(c.stalled, "停止錄影就不警告")

    def test_concurrent_checks_patch_once(self):
        m = FakeMtx(record=True, delay=0.05)
        c = self.make(m)
        c.check()
        c.enabled = False               # 模擬按下停止後，背景和按鈕同時檢查
        threads = [threading.Thread(target=c.check) for _ in range(5)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(len(m.patches), 1)


if __name__ == "__main__":
    unittest.main()
