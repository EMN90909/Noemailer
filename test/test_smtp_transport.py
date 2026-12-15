# SPDX-License-Identifier: MIT OR Apache-2.0
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from email import policy
from email.parser import BytesParser
import smtplib
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from smtp_transport import (compose, Attachment, SMTPConfig, SMTPTransport, SMTPPool,
                            DeliveryError, mailbox)

class SMTPTests(unittest.TestCase):
    def config(self):
        return SMTPConfig("smtp.example.com")
    def message(self):
        return compose("a@example.com", ["b@example.com", "c@example.com"],
                       subject="Hello", text="World")
    def client(self):
        c = Mock()
        c.esmtp_features = {"size": "100000"}
        c.has_extn.side_effect = lambda x: x in ("size", "starttls")
        c.ehlo.return_value = (250, b"ok")
        c.noop.return_value = (250, b"ok")
        c.mail.return_value = (250, b"ok")
        c.rcpt.return_value = (250, b"ok")
        c.data.return_value = (250, b"queued")
        return c
    def test_mime_and_blind_copy(self):
        m = compose("a@example.com", "b@example.com", bcc="c@example.com",
                    subject="Héllo", text="héllo", html="<img src='cid:logo'>",
                    attachments=[Attachment("logo.png", b"png", "image/png", "logo"),
                                 Attachment("x.txt", b"xyz", "text/plain")])
        parsed = BytesParser(policy=policy.default).parsebytes(m.data)
        self.assertEqual(parsed["Subject"], "Héllo")
        self.assertIsNone(parsed["Bcc"])
        self.assertEqual(m.recipients, ("b@example.com", "c@example.com"))
        self.assertIn("<logo>", [p["Content-ID"] for p in parsed.walk()])
        self.assertTrue(m.data.isascii())
    def test_validation(self):
        for bad in ("a..b@example.com", "a@-example.com", "a@example.com\r\nRCPT TO:x"):
            with self.assertRaises(ValueError):
                mailbox(bad)
        with self.assertRaises(ValueError):
            compose("a@example.com", "b@example.com", subject="bad\nBcc: c")
        with self.assertRaises(ValueError):
            SMTPConfig("host", mode="plain")
    def test_starttls_before_login(self):
        c = self.client()
        with patch("smtp_transport.smtplib.SMTP", return_value=c):
            SMTPTransport(SMTPConfig("smtp.example.com", username="u", password="p")).verify()
        methods = [call[0] for call in c.method_calls]
        self.assertLess(methods.index("starttls"), methods.index("login"))
        self.assertEqual(c.ehlo.call_count, 2)
    def test_no_downgrade(self):
        c = self.client()
        c.has_extn.side_effect = None
        c.has_extn.return_value = False
        with patch("smtp_transport.smtplib.SMTP", return_value=c):
            with self.assertRaises(DeliveryError):
                SMTPTransport(self.config()).verify()
        c.login.assert_not_called()
        c.close.assert_called_once()
    def test_partial(self):
        c = self.client()
        c.rcpt.side_effect = [(251, b"forward"), (450, b"later")]
        with patch.object(SMTPTransport, "connect", return_value=c):
            result = SMTPTransport(self.config()).send(self.message())
        self.assertEqual(result.accepted[0].address, "b@example.com")
        self.assertTrue(result.rejected[0].retryable)
        c.data.assert_called_once()
    def test_all_rejected(self):
        c = self.client()
        c.rcpt.return_value = (550, b"no")
        with patch.object(SMTPTransport, "connect", return_value=c):
            with self.assertRaises(DeliveryError):
                SMTPTransport(self.config()).send(self.message())
        c.data.assert_not_called()
    def test_ambiguous_data(self):
        c = self.client()
        c.data.side_effect = smtplib.SMTPServerDisconnected()
        with patch.object(SMTPTransport, "connect", return_value=c):
            with self.assertRaises(DeliveryError) as e:
                SMTPTransport(self.config()).send(self.message())
        self.assertTrue(e.exception.uncertain)
        self.assertFalse(e.exception.retryable)
        c.data.assert_called_once()
    def test_size(self):
        c = self.client()
        c.esmtp_features["size"] = "5"
        with patch.object(SMTPTransport, "connect", return_value=c):
            with self.assertRaises(DeliveryError):
                SMTPTransport(self.config()).send(self.message())
        c.mail.assert_not_called()
    def test_pool(self):
        c = self.client()
        with patch.object(SMTPTransport, "connect", return_value=c) as connect:
            with SMTPPool(self.config(), max_connections=1, max_messages=2) as pool:
                pool.send(self.message())
                pool.send(self.message())
                self.assertEqual(connect.call_count, 1)
                c.close.assert_called_once()
            with self.assertRaises(RuntimeError):
                pool.send(self.message())
