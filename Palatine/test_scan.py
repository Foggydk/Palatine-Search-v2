import os
import json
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
    def test_tenders_continue_after_damaged_row_and_keep_uncertain_status(self, fetch):
        now = datetime.fromisoformat("2026-12-26T06:00:00+03:00")
        run = dict(now=now, today="2026-12-26", since="2026-11-26", seen=set(), notes=set())
        def purchase(number, **overrides):
            row = dict(purchase_number=number, currentness={"state":"open","phase":"invitation"},
                       title="Внедрение системы распознавания речи", customer_name="Заказчик",
                       sprosradar_url=f"https://sprosradar.ru/zakupki/44/{number}/",
                       application_deadline="2026-12-28T15:00:00+03:00", source_published_at="2026-12-26")
            row.update(overrides)
            return row
        rows=[purchase("101"), {"purchase_number":"102"}, purchase("103"),
              purchase("104",application_deadline="неизвестно")]
        fetch.return_value=json.dumps({"results":rows}).encode()
        findings={x["key"]:x for x in monitor.tender_search(run)}
        self.assertEqual(set(findings),{"101","103","104"})
        self.assertEqual(findings["103"]["assessment"],"Явная потребность")
        self.assertEqual(findings["104"]["assessment"],"Уточнить статус процедуры")
        self.assertEqual(findings["104"]["deadline"],"")
        self.assertTrue(any("повреждённых" in note for note in run["notes"]))
        fetch.return_value=json.dumps({"results":[purchase("105")], "freshness":{"snapshot_stale":True}}).encode()
        stale=list(monitor.tender_search(run))
        self.assertTrue(stale)
        self.assertTrue(all(x["assessment"]=="Уточнить статус процедуры" for x in stale))

    @patch("monitor.freelance_search", return_value=[])
    @patch("monitor.freelance_ru_search", return_value=[])
    @patch("monitor.tender_search", return_value=[])
    @patch("monitor.direct_rss", return_value=[])
    @patch("monitor.freelancer_search", return_value=[])
    @patch("monitor.issue_search")
    @patch("monitor.rss")
    @patch("monitor.fetch")
    def test_scan_habr_vacancy_without_guid_and_bad_key(self, fetch, rss, issues, *_):
        node=ET.Element("item")
        ET.SubElement(node,"link").text="https://career.habr.com/vacancies/123/?utm_source=rss"
        ET.SubElement(node,"author").text="Компания"
        duplicate=ET.fromstring(ET.tostring(node))
        ET.SubElement(duplicate,"guid").text="123"
        rss.return_value=[node,duplicate]
        doc={"@type":"JobPosting","title":"Речевая платформа","datePosted":datetime.now(monitor.MSK).date().isoformat(),
             "description":"Разрабатывать модели распознавания речи для звонков"}
        fetch.return_value=('<script type="application/ld+json">'+json.dumps(doc)+'</script>').encode()
        invalid=monitor.signal(None,None,"Нет ID","https://github.com/chatwoot/chatwoot/issues/1",
                               "2026-12-26","Описание","Запрос функции","Проверить")
        issues.return_value=[invalid]
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/"scan"
            candidates=[]
            stats=monitor.scan(folder,candidates)
            self.assertEqual(len(candidates),1)
            self.assertEqual(candidates[0]["key"],"123")
            self.assertEqual(candidates[0]["url"],"https://career.habr.com/vacancies/123")
            self.assertEqual(candidates[0]["source"],monitor.JOBS)
            self.assertTrue(candidates[0]["new"])
            self.assertEqual(stats[1][1:4],(1,1,1))
            self.assertIn("без идентификатора",stats[3][4])
            history.save(folder/"history.sqlite",Path(tmp)/"seen.json")
            again=[]
            monitor.scan(folder,again)
            self.assertEqual(len(again),1)
            self.assertFalse(again[0]["new"])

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

    @patch("monitor.rss")
    def test_direct_feeds(self, rss):
        run = dict(today="2026-12-25", since="2026-11-25", notes=set(), seen=set())
        def item(url, desc):
            node = order(1, "Интеграция распознавания речи через API")
            node.find("link").text = url
            node.find("pubDate").text = "Thu, 24 Dec 2026 10:00:00 +0300"
            ET.SubElement(node, "description").text = desc
            return node
        url = "https://workspace.ru/tenders/voice-"
        desc = "<b>Бюджет</b>: 500 руб<br/>Крайний срок приема заявок: "
        rss.return_value = [item(url+"1/", desc+"26.12.2026"), item(url+"2/", desc+"24.12.2026"),
                            item(url+"3/", desc+"?"), item("https://example.org/tenders/x-4/", desc+"26.12.2026")]
        rows = list(monitor.direct_rss(run, True))
        self.assertEqual([(x["key"], x["money"], x["deadline"]) for x in rows], [("1","500 руб","2026-12-26")])
        link = "https://freelancehunt.com/project/voice/44.html"
        rss.return_value = [item(link+"?utm_source=rss",""),item(link,"")]
        self.assertEqual([x["url"] for x in monitor.direct_rss(run, False)], [link])

    @patch("monitor.fetch")
    def test_active_api_projects(self, fetch):
        now = datetime.fromisoformat("2026-12-25T10:00:00+03:00")
        run = dict(now=now, today="2026-12-25", since="2026-11-25", notes=set(), seen=set())
        row = dict(id=1, title="Voice app", description="Integrate streaming STT via API",
                   status="active", time_submitted=now.timestamp()-86400, bidperiod=7, seo_url="ai/voice")
        fetch.return_value = json.dumps({"result":{"projects":[row, dict(row,id=2,status="closed"),
            dict(row,id=3,bidperiod=1), dict(row,id=4,description="Native speakers for ASR audio evaluation via API"),
            dict(row,id=5,seo_url="../redirect")]}})
        self.assertEqual([x["key"] for x in monitor.freelancer_search(run)], ["1"])
        self.assertEqual(len(run["seen"]), 5)

    @patch("monitor.direct_rss", return_value=[])
    @patch("monitor.freelancer_search", return_value=[])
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
