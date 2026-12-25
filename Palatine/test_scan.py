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
    def test_order_filter(self):
        examples = [
            ("Требуется внедрить распознавание речи в колл-центр. Для всех", "Запрос исполнителя"),
            ("Нужно автоматически переводить звонки в текст", "Нужна проверка"),
            ("Хотим автоматизировать контроль качества операторов", "Нужна проверка"),
            ("Ищем разработчика голосового бота для телефонии", "Нужна проверка"),
            ("Нужно внедрить речевую аналитику для CRM. Только PRO", None),
            ("Нужна ручная транскрибация интервью", None),
            ("Необходима расшифровка аудио, один файл", None),
            ("Нужно настроить телефонию в CRM", None),
            ("Интеграция Whisper в CRM для звонков", "Нужна проверка"),
            ("Нужна разработка системы анализа звонков для операторов", "Нужна проверка"),
            ("Прослушивание аудио и перепечатка текстов. Нужно ежедневно слушать записи", None),
            ("Нужно увеличить количество звонков через рекламу", None),
            ("Автоматизированная обработка входящих звонков в тоновом режиме DTMF", None),
        ]
        for text, expected in examples:
            with self.subTest(text=text):
                self.assertEqual(monitor.order_grade(text), expected)

    def test_deadline_with_offset(self):
        run = dict(now=datetime.fromisoformat("2026-12-25T06:00:00+03:00"), today="2026-12-25")
        self.assertTrue(monitor.expired("2026-12-25T08:00:00+05:00", run))
        self.assertFalse(monitor.expired("2026-12-25T08:01:00+05:00", run))
        self.assertFalse(monitor.expired("2026-12-25", run))

    @patch("monitor.fetch")
    def test_catalog(self, fetch):
        card = """<article class="task-card"><a class="task-card__title-link" href="/task/view/12">Ищем интегратора</a>
        <p class="task-card__desc">Нужно внедрить ASR в CRM</p>
        <span title="24.12.2026 18:00">вчера</span></article>"""
        paid = card.replace('class="task-card"', 'class="task-card task-card--premium"').replace("/12", "/13")
        fetch.return_value = (card + paid).encode()
        run = dict(since="2026-12-01", notes=set(), seen=set())
        self.assertEqual([x["key"] for x in monitor.freelance_ru_search(run)], ["12"])
        self.assertEqual(len(run["seen"]), 2)

    @patch("builtins.print")
    @patch("monitor.freelance_ru_search", return_value=[])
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
