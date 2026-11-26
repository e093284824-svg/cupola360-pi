"""錄影密碼：沒有密碼檔就不檢查；有的話只接受正確密碼，打錯後短暫拒絕。"""
import json
import os
import tempfile
import time
import unittest

from rec_auth import RecAuth, make_record


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "rec_password")
        self.auth = RecAuth(self.path, log=lambda *_: None)

    def test_no_file_allows_everything(self):
        self.assertFalse(self.auth.enabled)
        self.assertTrue(self.auth.check(None))

    def test_password_checked(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(make_record("test-pass-1234"), f)
        self.assertTrue(self.auth.enabled)
        self.assertTrue(self.auth.check("test-pass-1234"))
        self.assertFalse(self.auth.check(None))
        self.assertFalse(self.auth.check(""))
        self.assertFalse(self.auth.check("wrong"))
        self.assertFalse(self.auth.check("test-pass-1234"), "打錯後 1 秒內一律拒絕")
        time.sleep(1.1)
        self.assertTrue(self.auth.check("test-pass-1234"))

    def test_record_stores_hash_not_password(self):
        self.assertNotIn("test-pass-1234", json.dumps(make_record("test-pass-1234")))


if __name__ == "__main__":
    unittest.main()
