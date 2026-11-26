"""用樹莓派的綠燈（ACT，led0）顯示錄影狀態。

  慢閃（亮 1 秒、暗 1 秒）：錄影中
  恆亮              ：這次通電已錄滿，停止錄影
  快閃（0.15 秒）    ：沒有在錄，但應該要錄（等攝影機連上、隨身碟沒插、串流卡住）

需要 led0 的 trigger / brightness 可以被 leo 寫入（由 99-cupola-led.rules 設定）。
程式結束時會把綠燈還原成原本的 SD 卡讀寫燈（mmc0）。
"""

import json
import os
import threading
import time
import urllib.request

LED = "/sys/class/leds/led0"
PATTERNS = {             # (亮的秒數, 暗的秒數)；暗 0 = 恆亮
    "recording": (1.0, 1.0),
    "done": (1.0, 0.0),
    "problem": (0.15, 0.15),
}


class LedStatus:
    def __init__(self, session, janitor, path="cam", api="http://127.0.0.1:9997",
                 min_kbps=300.0, led=LED, log=print):
        self.session = session
        self.janitor = janitor
        self.path = path
        self.api = api.rstrip("/")
        self.min_bps = min_kbps * 1000 / 8
        self.led = led
        self.log = log
        self.state = "problem"
        self._last = None           # (inboundBytes, 時間)
        self._stop = threading.Event()

    def available(self):
        return os.access(f"{self.led}/trigger", os.W_OK) and os.access(f"{self.led}/brightness", os.W_OK)

    def _write(self, name, value):
        try:
            with open(f"{self.led}/{name}", "w") as f:
                f.write(value)
        except OSError:
            pass

    def _recording_ok(self):
        try:
            with urllib.request.urlopen(f"{self.api}/v3/paths/get/{self.path}", timeout=2) as r:
                d = json.load(r)
        except Exception:
            self._last = None
            return False
        if not d.get("ready"):
            self._last = None
            return False
        now, nbytes = time.monotonic(), d.get("inboundBytes", 0)
        ok = False
        if self._last and now > self._last[1]:
            ok = (nbytes - self._last[0]) / (now - self._last[1]) >= self.min_bps
        elif self._last is None:
            ok = True   # 第一次取樣，先當作正常，下次再算速率
        self._last = (nbytes, now)
        return ok

    def compute(self):
        if self.session is not None and self.session.stopped:
            return "done"
        mounted = bool(self.janitor and self.janitor.status().get("mounted"))
        if mounted and self._recording_ok():
            return "recording"
        return "problem"

    def _state_loop(self):
        while not self._stop.is_set():
            try:
                self.state = self.compute()
            except Exception:
                self.state = "problem"
            self._stop.wait(2.0)

    def _blink_loop(self):
        self._write("trigger", "none")
        try:
            while not self._stop.is_set():
                on, off = PATTERNS.get(self.state, PATTERNS["problem"])
                self._write("brightness", "1")
                if self._stop.wait(on):
                    break
                if off > 0:
                    self._write("brightness", "0")
                    self._stop.wait(off)
        finally:
            self.restore()

    def restore(self):
        self._write("trigger", "mmc0")

    def _begin(self):
        threading.Thread(target=self._state_loop, daemon=True).start()
        threading.Thread(target=self._blink_loop, daemon=True).start()
        self.log("綠燈指示已啟動：慢閃＝錄影中、恆亮＝已錄滿、快閃＝沒在錄")

    def start(self):
        if self.available():
            self._begin()
            return self
        self.log("綠燈指示：還沒有權限控制 led0（sudo ~/cupola360/systemd/setup_led.sh），設定好後會自動啟用")

        def wait_permission():
            while not self._stop.is_set() and not self.available():
                self._stop.wait(10)
            if not self._stop.is_set():
                self._begin()
        threading.Thread(target=wait_permission, daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        self.restore()
