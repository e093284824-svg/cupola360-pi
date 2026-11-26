"""看門狗：卡住才重啟；轉送卡住但來源正常時只讓轉送重連。"""
import unittest

from mtx_watchdog import MtxWatchdog


class FakeRelay:
    src_path = "cam"
    dst_path = "camv"

    def __init__(self):
        self.reconnects = 0

    def reconnect(self):
        self.reconnects += 1


class Env:
    """每次 check 前，依各路徑的速率（kbps）累加 inboundBytes。"""

    def __init__(self, paths):
        self.now = 0.0
        self.paths = {n: {"name": n, "ready": True, "readers": [{}], "inboundBytes": 0, "rate": 0}
                      for n in paths}
        self.restarts = 0

    def tick(self, dt=2.0):
        self.now += dt
        for p in self.paths.values():
            p["inboundBytes"] += int(p["rate"] * 1000 / 8 * dt)

    def fetch(self):
        return [dict(p) for p in self.paths.values()]

    def restart(self):
        self.restarts += 1
        return True


def make(env, **kw):
    return MtxWatchdog(fetch=env.fetch, restart=env.restart, clock=lambda: env.now,
                       log=lambda *_: None, **kw)


class WatchdogTest(unittest.TestCase):
    def run_for(self, wd, env, seconds):
        for _ in range(int(seconds / 2)):
            env.tick()
            wd.check()

    def test_healthy_stream_no_restart(self):
        env = Env(["cam"])
        env.paths["cam"]["rate"] = 5000
        wd = make(env)
        self.run_for(wd, env, 30)
        self.assertEqual(env.restarts, 0)

    def test_stalled_watched_stream_restarts(self):
        env = Env(["cam"])
        env.paths["cam"]["rate"] = 130     # 只剩聲音
        wd = make(env)
        self.run_for(wd, env, 12)
        self.assertEqual(env.restarts, 1)

    def test_unwatched_stream_ignored(self):
        env = Env(["sub"])
        env.paths["sub"]["readers"] = []
        wd = make(env)
        self.run_for(wd, env, 20)
        self.assertEqual(env.restarts, 0)

    def test_relay_stall_with_healthy_source_only_reconnects(self):
        env = Env(["cam", "camv"])
        env.paths["cam"]["rate"] = 5000
        env.paths["camv"]["rate"] = 0
        relay = FakeRelay()
        wd = make(env, always=["camv"], relays=[relay])
        self.run_for(wd, env, 12)
        self.assertEqual(relay.reconnects, 1)
        self.assertEqual(env.restarts, 0)

    def test_relay_still_stalled_after_reconnect_escalates(self):
        env = Env(["cam", "camv"])
        env.paths["cam"]["rate"] = 5000
        relay = FakeRelay()
        wd = make(env, always=["camv"], relays=[relay])
        self.run_for(wd, env, 24)
        self.assertEqual(relay.reconnects, 1)
        self.assertEqual(env.restarts, 1)

    def test_source_stalled_restarts_mediamtx(self):
        env = Env(["cam", "camv"])
        env.paths["cam"]["rate"] = 130
        relay = FakeRelay()
        wd = make(env, always=["camv"], relays=[relay])
        self.run_for(wd, env, 12)
        self.assertEqual(relay.reconnects, 0)
        self.assertEqual(env.restarts, 1)


if __name__ == "__main__":
    unittest.main()
