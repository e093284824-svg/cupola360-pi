"""網頁 API：/status 回報錄影狀態、/api/record 檢查格式與密碼。用真的 HTTP 伺服器測。"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from rec_auth import RecAuth, make_record
from web_viewer import make_handler


class FakeHub:
    connected = True
    size = (1920, 960)
    fps = 15.0
    clients = 0


class FakeControl:
    def __init__(self):
        self.enabled = True
        self.calls = []

    def set(self, on):
        self.calls.append(on)
        self.enabled = on
        return self.status()

    def status(self):
        return {"enabled": self.enabled, "active": self.enabled, "disk_ok": True, "stalled": False}


class WebApiTest(unittest.TestCase):
    def start(self, auth=None, control=True):
        self.control = FakeControl() if control else None
        handler = make_handler(FakeHub(), "test", "http://127.0.0.1:1", control=self.control, auth=auth)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(self, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        req = urllib.request.Request(self.base + "/api/record", data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def status(self):
        with urllib.request.urlopen(self.base + "/status", timeout=5) as r:
            return json.load(r)

    def test_status_reports_control(self):
        self.start()
        s = self.status()
        self.assertEqual(s["rec_control"]["enabled"], True)
        self.assertFalse(s["rec_auth"])

    def test_record_toggle(self):
        self.start()
        code, body = self.post({"on": False})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["enabled"], False)
        self.assertEqual(self.control.calls, [False])

    def test_bad_body_rejected(self):
        self.start()
        for body in (b"not json", {"on": "yes"}, {"off": True}):
            code, _ = self.post(body)
            self.assertEqual(code, 400, body)
        self.assertEqual(self.control.calls, [])

    def test_password_required_when_set(self):
        path = os.path.join(tempfile.mkdtemp(), "rec_password")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(make_record("test-pass-1234"), f)
        self.start(auth=RecAuth(path, log=lambda *_: None))
        self.assertTrue(self.status()["rec_auth"])
        self.assertEqual(self.post({"on": False})[0], 403)
        self.assertEqual(self.control.calls, [])
        self.assertEqual(self.post({"on": False, "password": "test-pass-1234"})[0], 200)
        self.assertEqual(self.control.calls, [False])

    def test_no_control_returns_404(self):
        self.start(control=False)
        self.assertEqual(self.post({"on": True})[0], 404)


if __name__ == "__main__":
    unittest.main()
