# SPDX-License-Identifier: MIT OR Apache-2.0
"""Full-stack Web Mailer HTTP server and API for NoeMailer."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import json
import os
import sqlite3
import sys
import threading
import time
import uuid

RUNTIME_DIR = Path(__file__).resolve().parent
ROOT_DIR = RUNTIME_DIR.parent
WEB_DIR = ROOT_DIR / "web"
if str(RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(RUNTIME_DIR))

from smtp_transport import compose, mailbox  # noqa: E402


class MailStore:
    def __init__(self, db_path=":memory:"):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    folder TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    recipients TEXT NOT NULL,
                    cc TEXT NOT NULL DEFAULT '[]',
                    bcc TEXT NOT NULL DEFAULT '[]',
                    subject TEXT NOT NULL,
                    text_body TEXT NOT NULL DEFAULT '',
                    html_body TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'sent',
                    is_read INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def add_message(self, *, folder, sender, recipients, cc=None, bcc=None,
                    subject="", text_body="", html_body="", status="sent", is_read=0):
        msg_id = uuid.uuid4().hex[:16]
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO messages
                (id, folder, sender, recipients, cc, bcc, subject, text_body, html_body, status, is_read, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    folder,
                    sender,
                    json.dumps(recipients),
                    json.dumps(cc or []),
                    json.dumps(bcc or []),
                    subject,
                    text_body,
                    html_body,
                    status,
                    int(bool(is_read)),
                    now,
                ),
            )
            self._conn.commit()
        return self.get_message(msg_id)

    def list_messages(self, folder="all"):
        with self._lock:
            if folder and folder != "all":
                rows = self._conn.execute(
                    "SELECT * FROM messages WHERE folder = ? ORDER BY created_at DESC",
                    (folder,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM messages ORDER BY created_at DESC"
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_message(self, msg_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM messages WHERE id = ?", (msg_id,)
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def mark_read(self, msg_id, is_read=True):
        with self._lock:
            cur = self._conn.execute(
                "UPDATE messages SET is_read = ? WHERE id = ?",
                (int(bool(is_read)), msg_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_message(self, msg_id):
        with self._lock:
            cur = self._conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def stats(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT folder, COUNT(*) AS cnt, SUM(CASE WHEN is_read = 0 THEN 1 ELSE 0 END) AS unread FROM messages GROUP BY folder"
            ).fetchall()
        counts = {r["folder"]: {"total": r["cnt"], "unread": r["unread"] or 0} for r in rows}
        return counts

    @staticmethod
    def _row_to_dict(row):
        return {
            "id": row["id"],
            "folder": row["folder"],
            "sender": row["sender"],
            "recipients": json.loads(row["recipients"]),
            "cc": json.loads(row["cc"]),
            "bcc": json.loads(row["bcc"]),
            "subject": row["subject"],
            "text": row["text_body"],
            "html": row["html_body"],
            "status": row["status"],
            "is_read": bool(row["is_read"]),
            "created_at": row["created_at"],
        }


def _parse_addr_list(val):
    if not val:
        return []
    if isinstance(val, str):
        items = [x.strip() for x in val.split(",") if x.strip()]
    elif isinstance(val, list):
        items = [str(x).strip() for x in val if str(x).strip()]
    else:
        raise ValueError("addresses must be a string or list")
    return [mailbox(a) for a in items]


def make_handler(store: MailStore):
    class WebMailerHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_json(self, code, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1024 * 1024:
                raise ValueError("invalid request body size")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                index_file = WEB_DIR / "index.html"
                if not index_file.is_file():
                    self._send_json(404, {"error": "frontend not found"})
                    return
                content = index_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

            if path == "/api/health":
                self._send_json(200, {
                    "ok": True,
                    "service": "noemailer-web",
                    "stats": store.stats(),
                })
                return

            if path == "/api/messages":
                qs = parse_qs(parsed.query)
                folder = qs.get("folder", ["all"])[0]
                self._send_json(200, {"messages": store.list_messages(folder)})
                return

            if path.startswith("/api/messages/"):
                msg_id = path[len("/api/messages/"):].strip("/")
                msg = store.get_message(msg_id)
                if not msg:
                    self._send_json(404, {"error": "message not found"})
                    return
                self._send_json(200, {"message": msg})
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/send":
                try:
                    data = self._read_json()
                    sender = mailbox(data.get("from", ""))
                    to_list = _parse_addr_list(data.get("to"))
                    cc_list = _parse_addr_list(data.get("cc"))
                    bcc_list = _parse_addr_list(data.get("bcc"))
                    if not to_list:
                        raise ValueError("at least one recipient in 'to' is required")
                    subject = str(data.get("subject", ""))
                    text_body = str(data.get("text", ""))
                    html_body = str(data.get("html", ""))
                    # Validate & compose RFC 5322 wire message via NoeMailer core
                    compose(
                        sender,
                        to_list,
                        cc=cc_list,
                        bcc=bcc_list,
                        subject=subject,
                        text=text_body or None,
                        html=html_body or None,
                    )
                    msg = store.add_message(
                        folder="sent",
                        sender=sender,
                        recipients=to_list,
                        cc=cc_list,
                        bcc=bcc_list,
                        subject=subject,
                        text_body=text_body,
                        html_body=html_body,
                        status="delivered (local)",
                        is_read=1,
                    )
                    self._send_json(201, {"ok": True, "message": msg})
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path == "/api/inbox/simulate":
                try:
                    data = self._read_json()
                    sender = mailbox(data.get("from", "noreply@example.com"))
                    to_list = _parse_addr_list(data.get("to", "you@noemailer.local"))
                    subject = str(data.get("subject", "Welcome to NoeMailer"))
                    text_body = str(data.get("text", "Hello from NoeMailer!"))
                    msg = store.add_message(
                        folder="inbox",
                        sender=sender,
                        recipients=to_list,
                        subject=subject,
                        text_body=text_body,
                        status="received",
                        is_read=0,
                    )
                    self._send_json(201, {"ok": True, "message": msg})
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path.startswith("/api/messages/") and path.endswith("/read"):
                msg_id = path[len("/api/messages/"):-len("/read")].strip("/")
                try:
                    data = self._read_json()
                    is_read = bool(data.get("is_read", True))
                except Exception:
                    is_read = True
                if not store.mark_read(msg_id, is_read=is_read):
                    self._send_json(404, {"error": "message not found"})
                    return
                self._send_json(200, {"ok": True})
                return

            self._send_json(404, {"error": "not found"})

        def do_DELETE(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/messages/"):
                msg_id = path[len("/api/messages/"):].strip("/")
                if not store.delete_message(msg_id):
                    self._send_json(404, {"error": "message not found"})
                    return
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"error": "not found"})

    return WebMailerHandler


def create_server(host="127.0.0.1", port=8025, db_path=":memory:"):
    store = MailStore(db_path=db_path)
    server = ThreadingHTTPServer((host, port), make_handler(store))
    return server, store


def main():
    host = os.environ.get("NOEMAILER_HOST", "127.0.0.1")
    port = int(os.environ.get("NOEMAILER_PORT", "8025"))
    db_path = os.environ.get("NOEMAILER_DB", str(ROOT_DIR / "noemailer_web.db"))
    server, store = create_server(host=host, port=port, db_path=db_path)
    print(f"NoeMailer Web UI listening on http://{host}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


if __name__ == "__main__":
    main()
