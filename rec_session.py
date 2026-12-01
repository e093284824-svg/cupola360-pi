"""每次通電只錄固定時間（預設 10 分鐘）就停止錄影。

做法：
- MediaMTX 設定檔裡 cam 預設 record: yes，開機一連上攝影機就馬上開始錄（不用等這支程式）。
- 這裡從「攝影機第一次連上、開始錄影」起算；錄滿 duration 後，透過 MediaMTX 本機 API
  把 cam 改成 record: false、sourceOnDemand: true（不錄了，也不再一直向攝影機拉 4K）。
- 計時存在 /tmp，記下這次開機的 boot_id，用的是開機後的單調時鐘：
  所以網頁服務或 MediaMTX 中途重啟都不會重新計時，只有重新通電（boot_id 不同）才會再錄一輪。
  不放 /dev/shm：systemd-logind 的 RemoveIPC 會在 leo 的登入（SSH）全部登出時清掉 leo 在 /dev/shm 的檔案，
  之後服務一重啟就會重新計時（2026-12-01 實測）。
- MediaMTX 重啟後會重新讀設定檔（record: yes），這裡會在幾秒內再把它關掉。
"""

import json
import os
import threading
import time
import urllib.request

STATE_FILE = "/tmp/cupola_rec_session.json"


def _boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except OSError:
        return "unknown"


class RecSession:
    def __init__(self, path="cam", duration=600.0, api="http://127.0.0.1:9997", interval=2.0,
                 log=print, state_file=STATE_FILE, clock=time.monotonic, http=None,
                 boot_id=_boot_id, on_stop=None, can_record=None, stop_fields=None):
        self.path = path
        self.duration = duration
        self.api = api.rstrip("/")
        self.interval = interval
        self.log = log
        self.state_file = state_file
        self.clock = clock
        self.http = http or self._http
        self.boot_id = boot_id()
        self.on_stop = on_stop
        # 能不能真的寫進隨身碟（例如有沒有掛載）；不能寫的話不開始計時
        self.can_record = can_record or (lambda: True)
        # 錄完時要改的 MediaMTX 設定：攝影機路徑順便改成有人看才拉流；
        # 錄的是轉送路徑（來源是推流）時只能關 record，不能設 sourceOnDemand
        self.stop_fields = stop_fields or {"record": False, "sourceOnDemand": True}
        self.start = None     # 這次通電開始錄影的時間（單調時鐘）
        self.stopped = False
        self._load()

    # ---- 狀態（只在這次開機有效）----
    def _load(self):
        try:
            with open(self.state_file) as f:
                s = json.load(f)
            if s.get("boot_id") == self.boot_id and s.get("path") == self.path:
                self.start = s.get("start")
                self.stopped = bool(s.get("stopped"))
        except (OSError, ValueError):
            pass

    def _save(self):
        try:
            tmp = self.state_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"boot_id": self.boot_id, "path": self.path,
                           "start": self.start, "stopped": self.stopped}, f)
            os.replace(tmp, self.state_file)
        except OSError as e:
            self.log(f"錄影控制：無法儲存狀態：{e}")

    # ---- MediaMTX API ----
    def _http(self, method, url, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            raw = r.read()
            return json.loads(raw) if raw else None

    def _path_ready(self):
        d = self.http("GET", f"{self.api}/v3/paths/get/{self.path}")
        return bool(d and d.get("ready"))

    def _config(self):
        return self.http("GET", f"{self.api}/v3/config/paths/get/{self.path}") or {}

    def _patch(self, **fields):
        self.http("PATCH", f"{self.api}/v3/config/paths/patch/{self.path}", fields)

    # ---- 主邏輯 ----
    def remaining(self):
        if self.stopped:
            return 0.0
        if self.start is None:
            return self.duration
        return max(0.0, self.duration - (self.clock() - self.start))

    def status(self):
        return {"path": self.path, "duration_s": self.duration,
                "started": self.start is not None, "stopped": self.stopped,
                "remaining_s": round(self.remaining())}

    def check(self):
        try:
            if self.stopped:
                # 已經錄完：確保 MediaMTX（例如重啟後）沒有又開始錄
                if self._config().get("record"):
                    self._patch(**self.stop_fields)
                    self.log("錄影控制：MediaMTX 重啟後又開始錄影，已重新關閉")
                return
            if self.start is None:
                if self.can_record() and self._path_ready():
                    self.start = self.clock()
                    self._save()
                    self.log(f"錄影控制：攝影機已連上，開始計時，錄 {self.duration / 60:.0f} 分鐘後停止")
                return
            if self.clock() - self.start >= self.duration:
                self._patch(**self.stop_fields)
                self.stopped = True
                self._save()
                self.log(f"錄影控制：已錄滿 {self.duration / 60:.0f} 分鐘，停止錄影（下次通電會再錄）")
                if self.on_stop:
                    self.on_stop()
        except Exception:
            pass  # MediaMTX 還沒起來或正在重啟，下次再試

    def run_forever(self):
        while True:
            self.check()
            time.sleep(self.interval)

    def start_thread(self):
        threading.Thread(target=self.run_forever, daemon=True).start()
        return self
