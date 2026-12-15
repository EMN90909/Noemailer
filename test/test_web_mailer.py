# SPDX-License-Identifier: MIT OR Apache-2.0
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from web_mailer import create_server  # noqa: E402


class WebMailerTests(unittest.TestCase):
    def setUp(self):
        self.server, self.store = create_server(host="127.0.0.1", port=0, db_path=":memory:")
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.thread.join(timeout=2)

    def _req(self, path, method="GET", payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode("utf-8")

    def test_frontend_and_health(self):
        status, html = self._req("/")
        self.assertEqual(status, 200)
        self.assertIn("NoeMailer", html)

        status, body = self._req("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_send_list_read_delete_and_validation(self):
        # Invalid email should return 400
        status, _ = self._req("/api/send", "POST", {
            "from": "bad-email",
            "to": "b@example.com",
            "subject": "Test",
            "text": "Hi",
        })
        self.assertEqual(status, 400)

        # Valid send
        status, body = self._req("/api/send", "POST", {
            "from": "a@example.com",
            "to": "b@example.com",
            "subject": "Hello",
            "text": "World",
        })
        self.assertEqual(status, 201)
        sent_id = json.loads(body)["message"]["id"]

        # Simulate inbound
        status, body = self._req("/api/inbox/simulate", "POST", {
            "from": "sender@example.com",
            "to": "you@noemailer.local",
            "subject": "Inbound",
            "text": "Ping",
        })
        self.assertEqual(status, 201)
        inbox_id = json.loads(body)["message"]["id"]

        # List sent
        status, body = self._req("/api/messages?folder=sent")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["messages"]), 1)

        # Mark inbox read
        status, _ = self._req(f"/api/messages/{inbox_id}/read", "POST", {"is_read": True})
        self.assertEqual(status, 200)
        status, body = self._req(f"/api/messages/{inbox_id}")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["message"]["is_read"])

        # Delete sent
        status, _ = self._req(f"/api/messages/{sent_id}", "DELETE")
        self.assertEqual(status, 200)
        status, _ = self._req(f"/api/messages/{sent_id}")
        self.assertEqual(status, 404)
