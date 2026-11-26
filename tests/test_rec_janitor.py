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

    def test_not_mounted_does_nothing(self):
        j = RecJanitor(self.rec, mount=self.dir, min_free_gb=0, max_rec_gb=1 / 1024, log=lambda *_: None)
        with mock.patch.object(rec_janitor.os.path, "ismount", return_value=False):
            self.assertEqual(j.check(), 0)
        self.assertEqual(len(self.files()), 11)


if __name__ == "__main__":
    unittest.main()
