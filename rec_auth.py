"""錄影開關的密碼：只存加鹽的 PBKDF2 雜湊，不存密碼本身。

設定密碼（在 Orin 上執行，會要你輸入兩次，畫面不顯示）：
  python3 ~/cupola360/rec_auth.py set
取消密碼：
  rm ~/cupola360/rec_password
"""

import getpass
import hashlib
import hmac
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILE = os.path.join(HERE, "rec_password")
ITERATIONS = 200_000


def make_record(password):
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return {"algo": "pbkdf2_sha256", "iterations": ITERATIONS, "salt": salt.hex(), "hash": digest.hex()}


class RecAuth:
    """沒有密碼檔就不檢查；有的話每次切換錄影都要帶正確密碼。"""

    def __init__(self, path=DEFAULT_FILE, log=print):
        self.path = path
        self.log = log
        self.lock = threading.Lock()
        self.fail_until = 0.0

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    @property
    def enabled(self):
        return self._load() is not None

    def check(self, password):
        rec = self._load()
        if rec is None:
            return True
        if not isinstance(password, str) or not password:
            return False
        with self.lock:
            # 打錯後 1 秒內一律拒絕，避免被一直猜
            if time.monotonic() < self.fail_until:
                time.sleep(1.0)
                return False
            digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(rec["salt"]),
                                         int(rec["iterations"]))
            ok = hmac.compare_digest(digest.hex(), rec["hash"])
            if not ok:
                self.fail_until = time.monotonic() + 1.0
                self.log("錄影開關：密碼錯誤，已拒絕")
            return ok


def main():
    if len(sys.argv) < 2 or sys.argv[1] != "set":
        print(__doc__)
        return 1
    path = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_FILE
    p1 = getpass.getpass("新密碼：")
    if len(p1) < 4:
        print("密碼至少 4 個字，沒有變更。")
        return 1
    if getpass.getpass("再輸入一次：") != p1:
        print("兩次輸入不一樣，沒有變更。")
        return 1
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(make_record(p1), f)
    os.replace(tmp, path)
    print(f"已設定錄影開關密碼（只存雜湊，在 {path}）。網頁下次切換錄影時會要求輸入。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
