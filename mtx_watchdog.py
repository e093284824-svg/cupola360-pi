"""MediaMTX 看門狗：串流卡住時自動重啟 MediaMTX。

背景：攝影機存檔 Video 設定時會重啟編碼器，MediaMTX 的 RTSP 來源連線卻不會斷，
只是再也收不到影像，畫面就停住了。主串流帶有音訊，音訊還會繼續送一點點資料
（約 130 kbps），所以不能只看「有沒有資料」，要看速率。

這裡定期問 MediaMTX 的本機 API：有人在看（readers 不是空的），但收到的速率
低於 min_kbps 超過 stall_seconds，就用 `sudo -n systemctl restart cupola-mediamtx`
重啟（sudoers 已允許免密碼）。影像正常時主串流約 5000 kbps、子串流約 3000 kbps。

有影像轉送（rtp_relay.VideoRelay，例如 cam → camv）時：轉送的目的路徑卡住，但來源路徑
最近還有正常速率，表示問題在轉送程式，只讓轉送重連（不重啟 MediaMTX，正在看網頁的人
不會斷線）；來源也卡住，或 cooldown 內已經重連過還是卡住，才重啟 MediaMTX。
"""

import json
import subprocess
import threading
import time
import urllib.request

RESTART_CMD = ["sudo", "-n", "systemctl", "restart", "cupola-mediamtx"]


class MtxWatchdog:
    def __init__(self, api="http://127.0.0.1:9997", interval=2.0, stall_seconds=8.0,
                 cooldown=30.0, min_kbps=300.0, log=print, fetch=None, restart=None,
                 clock=time.monotonic, always=(), relays=()):
        self.api = api.rstrip("/")
        # 一直在錄影的路徑：就算沒人在看也要檢查（錄影不算在 readers 裡）
        self.always = set(always)
        self.interval = interval
        self.stall_seconds = stall_seconds
        self.min_bytes_per_sec = min_kbps * 1000 / 8
        self.cooldown = cooldown
        self.log = log
        self.fetch = fetch or self._fetch
        self.restart = restart or self._restart
        self.clock = clock
        self.state = {}            # path -> (上次的 inboundBytes, 上次取樣時間, 最後一次速率正常的時間)
        self.last_restart = -1e9
        self.restarts = 0
        # 目的路徑名稱 -> 轉送物件（要有 src_path 和 reconnect()）
        self.relays = {r.dst_path: r for r in relays}
        self.last_kick = {}        # 目的路徑 -> 上次讓轉送重連的時間
        self.relay_kicks = 0

    def _fetch(self):
        with urllib.request.urlopen(f"{self.api}/v3/paths/list", timeout=3) as r:
            return json.load(r).get("items", [])

    def _restart(self):
        r = subprocess.run(RESTART_CMD, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            self.log(f"看門狗：重啟 MediaMTX 失敗：{r.stderr.strip()}")
        return r.returncode == 0

    def check(self):
        """檢查一次；有重啟就回傳卡住的路徑名稱，否則回傳 None。"""
        now = self.clock()
        try:
            items = self.fetch()
        except Exception:
            return None  # MediaMTX 正在重啟或還沒起來，下次再看
        stalled = []
        seen = set()
        for it in items:
            name = it.get("name")
            watched = bool(it.get("readers")) or name in self.always
            if not watched:
                self.state.pop(name, None)   # 沒人看也沒在錄，不算卡住
                continue
            if not it.get("ready"):
                # 還沒連上攝影機（例如攝影機剛重開）：MediaMTX 自己會重試，不算卡住
                self.state.pop(name, None)
                continue
            seen.add(name)
            nbytes = it.get("inboundBytes", it.get("bytesReceived", 0))
            prev = self.state.get(name)
            if prev is None or nbytes < prev[0]:
                self.state[name] = (nbytes, now, now)   # 第一次看到或計數器歸零
                continue
            last_bytes, last_t, healthy_t = prev
            dt = now - last_t
            if dt > 0 and (nbytes - last_bytes) / dt >= self.min_bytes_per_sec:
                healthy_t = now
            self.state[name] = (nbytes, now, healthy_t)
            if now - healthy_t >= self.stall_seconds:
                stalled.append(name)
        for name in list(self.state):
            if name not in seen:
                self.state.pop(name)
        need_restart = None
        for name in stalled:
            if self._try_relay(name, now):
                continue
            need_restart = need_restart or name
        stalled = need_restart
        if stalled and now - self.last_restart >= self.cooldown:
            self.log(f"看門狗：{stalled} 有人在看但 {self.stall_seconds:.0f} 秒都沒收到影像"
                     f"（速率低於 {self.min_bytes_per_sec * 8 / 1000:.0f} kbps），重啟 MediaMTX")
            self.last_restart = now
            self.restarts += 1
            self.state.clear()
            self.restart()
            return stalled
        return None

    def _src_healthy(self, src, now):
        st = self.state.get(src)
        return st is not None and now - st[2] < self.stall_seconds

    def _try_relay(self, name, now):
        """卡住的是轉送目的路徑、來源正常、最近沒重連過：只讓轉送重連，回傳 True。"""
        relay = self.relays.get(name)
        if relay is None or not self._src_healthy(relay.src_path, now):
            return False
        if now - self.last_kick.get(name, -1e9) < self.cooldown:
            return False   # 剛重連過還是卡住，改重啟 MediaMTX
        self.log(f"看門狗：{name} {self.stall_seconds:.0f} 秒沒收到影像，但來源 {relay.src_path} 正常，"
                 f"只讓影像轉送重連（不重啟 MediaMTX）")
        self.last_kick[name] = now
        self.relay_kicks += 1
        self.state.pop(name, None)
        relay.reconnect()
        return True

    def run_forever(self):
        while True:
            try:
                self.check()
            except Exception as e:  # 看門狗本身不能讓網頁服務掛掉
                self.log(f"看門狗錯誤：{e}")
            time.sleep(self.interval)

    def start(self):
        threading.Thread(target=self.run_forever, daemon=True).start()
        return self
