import os
import unittest
from datetime import datetime, timezone
from email.message import EmailMessage
from unittest.mock import patch

import monitor


def digest(body, subtype="html", sender="no_reply@fl.ru"):
    msg = EmailMessage()
    msg["From"] = sender
    msg["Date"] = datetime.now(timezone.utc)
    msg["Subject"] = "Заказы FL.ru"
    msg.set_content(body, subtype=subtype)
    return msg.as_bytes()


@patch.dict(os.environ, FL_MAIL_USER="test@example.org", FL_MAIL_PASSWORD="dummy")
@patch("fl_mail.imaplib.IMAP4_SSL")
class MailTests(unittest.TestCase):
    def setUp(self):
        self.run_state = {"seen": set(), "notes": set()}

    @patch("monitor.rss", return_value=[])
    def test_digest_privacy_and_deduplication(self, rss, client):
        box = client.return_value.__enter__.return_value
        box.select.return_value = ("OK", [])
        body = "Нужно настроить распознавание речи для звонков, private@example.org"
        messages = [
            digest(f'<a href="https://www.fl.ru/projects/101/test.html?secret=private">{body}</a>'
                   '<a href="https://www.fl.ru/projects/102/">Логотип</a>'),
            digest(f"https://fl.ru/projects/101/ {body}", "plain"),
            digest(f"https://fl.ru/projects/103/ {body}", "plain", "no_reply@fl.ru.example.org"),
        ]
        box.uid.side_effect = [("OK", [b"1 2 3"])] + [("OK", [(b"", raw)]) for raw in messages]
        records = list(monitor.freelance_search(self.run_state))
        self.assertEqual(self.run_state["seen"], {"101", "102"})
        self.assertEqual([r["url"] for r in records], ["https://www.fl.ru/projects/101/"])
        self.assertNotIn("private", str(records))
        box.select.assert_called_once_with("INBOX", readonly=True)

    @patch("monitor.rss", return_value=[])
    @patch("builtins.print")
    def test_mail_error_does_not_expose_details(self, log, rss, client):
        client.side_effect = OSError("private mailbox details")
        self.assertEqual(list(monitor.freelance_search(self.run_state)), [])
        rss.assert_called_once()
        self.assertNotIn("private", str(self.run_state))
        self.assertNotIn("private", str(log.call_args))

    @patch("monitor.rss", return_value=[])
    def test_unrecognized_links_do_not_skip_rss(self, rss, client):
        box = client.return_value.__enter__.return_value
        box.select.return_value = ("OK", [])
        raw = digest('<a href="https://tracking.example.org/1">Заказ</a>')
        box.uid.side_effect = [("OK", [b"1"]), ("OK", [(b"", raw)])]
        self.assertEqual(list(monitor.freelance_search(self.run_state)), [])
        rss.assert_called_once()
        self.assertIn("не распознаны", str(self.run_state["notes"]))


if __name__ == "__main__":
    unittest.main()
