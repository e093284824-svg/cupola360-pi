"""錄影開關：從網頁開始／停止錄影，狀態存在檔案裡，重開機或服務重啟後維持上次的狀態。

做法：
- 想要的狀態（開／關）存在 state_file（寫入後 fsync，突然斷電也不會壞）；沒有這個檔時預設「開」。
- 每 interval 秒用 MediaMTX 本機 API 確認錄影路徑的 record 跟想要的狀態一致，不一致就改：
  開：record=true、sourceOnDemand=false（一直向攝影機拉 4K 來錄）
  關：record=false、sourceOnDemand=true（不錄，有人看時才拉流）
- MediaMTX 重啟會重新讀設定檔（record: yes），若目前是「關」，這裡會在幾秒內再把它關掉。
- can_record（例如隨身碟有沒有掛載）回傳 False 時暫停錄影，網頁顯示原因；掛上後自動恢復。
- 有 relay（rtp_relay.VideoRelay，只轉影像）時：錄影路徑是 relay 推上去的路徑，
  要錄就啟動 relay、不錄就停掉（來源串流沒人看就不再向攝影機拉 4K），這時只切 record。
- 有 last_write（回傳最新錄影檔的修改時間）時：開著錄影卻超過 stall_after 秒沒有新寫入，
  status 的 stalled 變成 True（網頁顯示紅色警告）並寫一行紀錄；恢復時也記一行。
- 錄影時要讓看門狗一直檢查這條路徑，停止錄影後就不用（on_change 通知 web_viewer）。
"""

import json
import os
import threading
import time
import urllib.request


class RecControl:
    def __init__(self, path="cam", state_file="rec_state.json", api="http://127.0.0.1:9997",
                 interval=2.0, default_on=True, log=print, http=None, on_change=None,
                 can_record=None, relay=None, last_write=None, stall_after=120.0, clock=time.time):
        self.path = path
        self.state_file = state_file
        self.api = api.rstrip("/")
        self.interval = interval
        self.log = log
        self.http = http or self._http
        self.on_change = on_change
        self.can_record = can_record or (lambda: True)
        self.relay = relay
        self.last_write = last_write
        self.stall_after = stall_after
        self.clock = clock
        self.want_since = None   # 這次開始「應該在錄」的時間
        self.stalled = False
        self.last_write_at = None
        self.disk_ok = True
        self.lock = threading.Lock()
        # check() 會同時被背景執行緒和網頁按鈕（set）呼叫，要排隊，避免重複送設定、重複記錄
        self._check_lock = threading.Lock()
        self.enabled = default_on
        self.changed_at = None   # 上次切換的時間（epoch 秒）
        self.active = False      # MediaMTX 實際上正在錄（record 開著且攝影機有連上）
        self.applied = None      # 上次確認過 MediaMTX 的 record 值
        self._load()

    # ---- 狀態檔 ----
    def _load(self):
        try:
            with open(self.state_file, encoding="utf-8") as f:
                s = json.load(f)
            self.enabled = bool(s.get("enabled", self.enabled))
            self.changed_at = s.get("changed_at")
        except (OSError, ValueError):
            pass

    def _save(self):
        tmp = self.state_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"enabled": self.enabled, "changed_at": self.changed_at}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_file)
        except OSError as e:
            self.log(f"錄影開關：無法儲存狀態：{e}")

    # ---- MediaMTX API ----
    def _http(self, method, url, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            raw = r.read()
            return json.loads(raw) if raw else None

    # ---- 主邏輯 ----
    def set(self, on):
        on = bool(on)
        with self.lock:
            if on == self.enabled:
                return self.status()
            self.enabled = on
            self.changed_at = time.time()
            self._save()
        self.log(f"錄影開關：{'開始' if on else '停止'}錄影（網頁操作）")
        if self.on_change:
            self.on_change(on)
        self.check()
        return self.status()

    def check(self):
        with self._check_lock:
            self._check()

    def _check(self):
        disk_ok = bool(self.can_record())
        if disk_ok != self.disk_ok:
            self.log("錄影開關：錄影碟已掛載" if disk_ok else "錄影開關：錄影碟沒有掛載，暫停錄影")
            self.disk_ok = disk_ok
        want = self.enabled and disk_ok
        self._check_stall(want)
        if self.relay:
            (self.relay.start if want else self.relay.stop)()
        try:
            cfg = self.http("GET", f"{self.api}/v3/config/paths/get/{self.path}") or {}
            if bool(cfg.get("record")) != want:
                body = {"record": want} if self.relay else {"record": want, "sourceOnDemand": not want}
                self.http("PATCH", f"{self.api}/v3/config/paths/patch/{self.path}", body)
                if self.applied is not None or not want:  # 開機第一次照常開著就不用記
                    self.log(f"錄影開關：已把 MediaMTX 錄影設為{'開' if want else '關'}")
            self.applied = want
            d = self.http("GET", f"{self.api}/v3/paths/get/{self.path}") or {}
            self.active = want and bool(d.get("ready"))
        except Exception:
            self.active = False  # MediaMTX 還沒起來或正在重啟，下次再試

    def _check_stall(self, want):
        now = self.clock()
        if not want:
            self.want_since = None
            stalled = False
        else:
            if self.want_since is None:
                self.want_since = now
            last = None
            if self.last_write:
                try:
                    last = self.last_write()
                except Exception:
                    last = None
            self.last_write_at = last
            ref = max(last or 0, self.want_since)
            stalled = bool(self.last_write) and now - ref > self.stall_after
        if stalled != self.stalled:
            if stalled:
                self.log(f"錄影警告：開著錄影但超過 {self.stall_after / 60:g} 分鐘沒有新的錄影寫入"
                         f"（攝影機、網路線或錄影碟可能有問題）")
            else:
                self.log("錄影警告解除：錄影又開始寫入")
            self.stalled = stalled

    def status(self):
        return {"path": self.path, "enabled": self.enabled, "active": self.active,
                "disk_ok": self.disk_ok, "changed_at": self.changed_at,
                "stalled": self.stalled, "last_write_at": self.last_write_at,
                "stall_after_s": self.stall_after}

    def run_forever(self):
        while True:
            self.check()
            time.sleep(self.interval)

    def start(self):
        if self.on_change:
            self.on_change(self.enabled)
        threading.Thread(target=self.run_forever, daemon=True).start()
        return self
