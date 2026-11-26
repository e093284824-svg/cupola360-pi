"""錄影清理：只刪錄影資料夾裡的錄影檔、最新的那個不刪、沒掛載不動。"""
import os
import shutil
import tempfile
import unittest
from collections import namedtuple
from unittest import mock

import rec_janitor
from rec_janitor import RecJanitor

Usage = namedtuple("Usage", "total used free")
MB = 1024 ** 2


class JanitorTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.rec = os.path.join(self.dir, "rec")
        os.makedirs(os.path.join(self.rec, "camv"))
        for i in range(10):
            p = os.path.join(self.rec, "camv", f"{i}.ts")
            with open(p, "wb") as f:
                f.write(b"x" * MB)
            os.utime(p, (1000 + i, 1000 + i))
        with open(os.path.join(self.rec, "camv", "notes.txt"), "w", encoding="utf-8") as f:
            f.write("不是錄影檔")

    def files(self):
        return sorted(os.listdir(os.path.join(self.rec, "camv")))

    def test_cap_deletes_oldest_only(self):
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, max_rec_gb=5 / 1024, log=lambda *_: None)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True):
            j.check()
        self.assertEqual(self.files(), ["6.ts", "7.ts", "8.ts", "9.ts", "notes.txt"])

    def test_low_space_deletes_until_target_keeps_newest(self):
        free = {"v": 0}
        real_remove = os.remove

        def remove(p):
            real_remove(p)
            free["v"] += MB

        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=3 / 1024, target_free_gb=4 / 1024,
                       log=lambda *_: None)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True), \
                mock.patch.object(rec_janitor.shutil, "disk_usage",
                                  side_effect=lambda _: Usage(100 * MB, 0, free["v"])), \
                mock.patch.object(rec_janitor.os, "remove", side_effect=remove):
            j.check()
        self.assertEqual(self.files(), ["4.ts", "5.ts", "6.ts", "7.ts", "8.ts", "9.ts", "notes.txt"])

    def test_keep_minutes_deletes_older_files(self):
        # 檔案 mtime 是 1000～1009 秒；現在 1000+60*1+5 秒、保留 1 分鐘 → 1005 以前的要刪
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, keep_minutes=1, log=lambda *_: None,
                       wall=lambda: 1000 + 65)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True):
            self.assertEqual(j.check(), 5)
            self.assertEqual(j.status()["keep_minutes"], 1)
        self.assertEqual(self.files(), ["5.ts", "6.ts", "7.ts", "8.ts", "9.ts", "notes.txt"])

    def test_keep_minutes_never_deletes_newest(self):
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, keep_minutes=1, log=lambda *_: None,
                       wall=lambda: 10 ** 9)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True):
            j.check()
        self.assertEqual(self.files(), ["9.ts", "notes.txt"])

    def test_keep_minutes_paused_while_recording_stopped(self):
        recording = {"on": False}
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, keep_minutes=1, log=lambda *_: None,
                       wall=lambda: 10 ** 9, keep_active=lambda: recording["on"])
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True):
            self.assertEqual(j.check(), 0, "停止錄影時舊錄影要保留")
            recording["on"] = True
            self.assertEqual(j.check(), 9, "開始錄影後才依保留時間刪")
        self.assertEqual(self.files(), ["9.ts", "notes.txt"])

    def test_low_space_still_applies_while_stopped(self):
        free = {"v": 0}
        real_remove = os.remove

        def remove(p):
            real_remove(p)
            free["v"] += MB

        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=3 / 1024, target_free_gb=4 / 1024,
                       keep_minutes=1, log=lambda *_: None, wall=lambda: 10 ** 9,
                       keep_active=lambda: False)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True), \
                mock.patch.object(rec_janitor.shutil, "disk_usage",
                                  side_effect=lambda _: Usage(100 * MB, 0, free["v"])), \
                mock.patch.object(rec_janitor.os, "remove", side_effect=remove):
            self.assertEqual(j.check(), 4, "空間不足的保險不管錄影開關都要刪")

    def test_keep_zero_means_no_age_limit(self):
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, keep_minutes=0, log=lambda *_: None,
                       wall=lambda: 10 ** 9)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True):
            self.assertEqual(j.check(), 0)
            self.assertIsNone(j.status()["keep_minutes"])

    def test_age_and_cap_combined(self):
        # 保留時間只會刪 0～2，但上限 5MB 會再刪到剩 4 個
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, keep_minutes=1, max_rec_gb=5 / 1024,
                       log=lambda *_: None, wall=lambda: 1003 + 60)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True):
            j.check()
        self.assertEqual(self.files(), ["6.ts", "7.ts", "8.ts", "9.ts", "notes.txt"])

    def test_scan_is_cached_and_refreshed_after_delete(self):
        t = {"now": 0.0}
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, max_rec_gb=5 / 1024,
                       log=lambda *_: None, clock=lambda: t["now"])
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=True):
            self.assertEqual(j.status()["files"], 10)
            newest = os.path.join(self.rec, "camv", "10.ts")
            with open(newest, "wb") as f:
                f.write(b"x")
            os.utime(newest, (5000, 5000))
            self.assertEqual(j.status()["files"], 10, "5 秒內用快取")
            t["now"] += 6
            self.assertEqual(j.status()["files"], 11)
            self.assertEqual(j.newest_mtime(), 5000)
            j.check()                                  # 超過上限會刪檔，快取要跟著更新
            self.assertEqual(j.status()["files"], len(self.files()) - 1)  # 扣掉 notes.txt

    def test_newest_mtime_none_when_unmounted(self):
        j = RecJanitor(self.rec, mount=self.dir, log=lambda *_: None)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=False):
            self.assertIsNone(j.newest_mtime())

    def test_not_mounted_does_nothing(self):
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, max_rec_gb=1 / 1024, log=lambda *_: None)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=False):
            self.assertEqual(j.check(), 0)
        self.assertEqual(len(self.files()), 11)


if __name__ == "__main__":
    unittest.main()
