import os
import tempfile
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

import history
import monitor


def order(number, text):
    item = ET.Element("item")
    ET.SubElement(item, "title").text = text
    ET.SubElement(item, "link").text = f"https://fl.ru/projects/{number}/example.html?utm_source=rss"
    ET.SubElement(item, "pubDate").text = format_datetime(datetime.now(timezone.utc))
    return item


class ScanTest(unittest.TestCase):
    @patch("builtins.print")
    @patch.dict(os.environ, FL_MAIL_USER="test", FL_MAIL_PASSWORD="dummy")
    @patch("monitor.issue_search", return_value=[])
    @patch("monitor.tender_search", return_value=[])
    @patch("monitor.job_search", return_value=[])
    @patch("monitor.read_orders")
    @patch("monitor.rss")
    def test_two_clean_runs(self, rss, mail, *_):
        title = "Нужно настроить распознавание речи для звонков"
        mail.return_value = [("123", "2026-12-24", title)]
        rss.return_value = [order(123, title), order(123, title)]
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp)/"one", Path(tmp)/"two"
            ledger = Path(tmp)/"seen.json"
            self.assertEqual(monitor.scan(first)[2][1:4], (1, 1, 1))
            history.save(first/"history.sqlite", ledger)
            self.assertNotIn(title, ledger.read_text(encoding="utf-8"))
            second.mkdir()
            history.restore(ledger, second/"history.sqlite")
            mail.return_value = []
            self.assertEqual(monitor.scan(second)[2][1:4], (1, 1, 0))
            self.assertEqual((second/"report.html").read_text(encoding="utf-8").count("<article>"), 1)
            ledger.write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                history.restore(ledger, second/"invalid.sqlite")
