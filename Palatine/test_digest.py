"""Проверка всех источников, интервала, миграции журнала и отправки без сетевых вызовов."""
import json
import os
import runpy
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import digest_rules as d
import monitor as m
import telegram_delivery as tg
import history

NOW = datetime(2026, 12, 26, 5, 59, tzinfo=timezone.utc)

SOURCE_FIXTURES = {
    m.PROJECTS: ("https://www.fl.ru/projects/101/", "Интеграция ASR в CRM (для всех)",
                 "Нужно распознавание звонков через API", "Запрос исполнителя"),
    m.FREELANCE: ("https://freelance.ru/task/view/102", "Нужна обработка телефонных разговоров",
                  "Нужно внедрить автоматическую речевую аналитику в CRM", "Нужна проверка"),
    m.TENDERS: ("https://sprosradar.ru/zakupki/44/103/", "Закупка системы распознавания речи",
                 "Услуги распознавания речи и автоматического анализа звонков", "Явная потребность"),
    m.WORKSPACE: ("https://workspace.ru/tenders/voice-104/", "Разработка речевого сервиса для поддержки",
                   "Нужна интеграция распознавания речи через API", "Нужна проверка"),
    m.JOBS: ("https://career.habr.com/vacancies/105", "Разработчик речевой платформы",
              "Разрабатывать модели ASR для распознавания речи в звонках", "Косвенный спрос"),
    m.ISSUES: ("https://github.com/chatwoot/chatwoot/issues/106", "Voice transcription provider",
                "Need alternative audio transcription provider API integration", "Запрос функции"),
    m.HUNT: ("https://freelancehunt.com/project/voice/107.html", "Voice transcription for support",
              "Need to implement audio transcription integration via API", "Нужна проверка"),
    m.INTERNATIONAL: ("https://www.freelancer.com/projects/ai/voice-108", "Deepgram replacement for recorded calls",
                       "Need a speech recognition API pipeline for recorded calls", "Нужна проверка"),
}


def row(source=m.PROJECTS, now=NOW, **overrides):
    url, title, evidence, assessment = SOURCE_FIXTURES[source]
    value = m.signal("id", "Компания X", title, url, (now-timedelta(hours=1)).isoformat(), evidence,
                     assessment, "Проверить", deadline=(now+timedelta(days=3)).isoformat())
    value.update(source=source, new=True, first=(now-timedelta(minutes=2)).isoformat())
    value.update(overrides)
    return value


def local_save(path, state):
    path.write_text(json.dumps(state), encoding="utf-8")


class DigestTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder/"delivery.json"
        self.send = Mock(return_value="sent")

    def live(self, rows, now=NOW, transport=None, save=local_save):
        return tg.run(self.folder, "live", rows, transport or self.send, now=now, save=save)

    def test_all_eight_sources_have_specific_reason_and_access(self):
        for source in SOURCE_FIXTURES:
            with self.subTest(source=source):
                pick = d.choose([row(source)], {}, NOW, lambda *_: "free")
                self.assertEqual(len(pick), 1)
                text, selected = d.build_digest(pick, NOW)
                self.assertEqual(len(selected), 1)
                self.assertIn(source, text)
                self.assertIn(pick[0].reason, text)
                if source in (m.HUNT, m.INTERNATIONAL):
                    self.assertIn("Рыночный сигнал", text)
                    self.assertIn("не предлагать отклик", text)
                elif source in (m.JOBS, m.ISSUES):
                    self.assertIn("Косвенный спрос", text)
                    self.assertIn("не подтвержд", text)
                if source != m.PROJECTS:
                    self.assertNotIn("бесплатный отклик («для всех»)", text)

    def test_priority_and_limits(self):
        picks = d.choose([row(s) for s in SOURCE_FIXTURES], {}, NOW, lambda *_: "free")
        # Четыре прямых сигнала плюс один косвенный. Рыночные не вытесняют прямые.
        self.assertEqual(len(picks), 5)
        self.assertEqual([x.group for x in picks], ["direct"]*4+["indirect"])
        picks = d.choose([row(s) for s in (m.JOBS,m.ISSUES,m.INTERNATIONAL,m.HUNT)], {}, NOW, lambda *_: "free")
        self.assertEqual(len(picks), 2)
        self.assertEqual([x.group for x in picks], ["indirect", "market"])

    def test_reject_stale_closed_ambiguous_offers_and_generic_ai(self):
        negatives = [
            row(new=False), row(first=(NOW-timedelta(days=1)).isoformat()),
            row(published=(NOW-timedelta(hours=25)).isoformat()),
            row(published=(NOW+timedelta(seconds=1)).isoformat()),
            row(published="2026-12-24"), row(published="not a date"), row(key=None),
            row(source=m.FREELANCE, url="https://example.org/task/view/102"),
            row(source=m.TENDERS, deadline=(NOW-timedelta(seconds=1)).isoformat()),
            row(source=m.TENDERS, assessment="Уточнить статус процедуры"),
            row(source=m.TENDERS, org="Организация не указана"),
            row(source=m.WORKSPACE, deadline=""),
            row(source=m.FREELANCE, title="Предлагаю услуги по интеграции распознавания речи",
                evidence="Готов разработать для вашего отдела API автоматической расшифровки звонков"),
            row(source=m.FREELANCE, title="Нужно AI приложение", evidence="Нужен современный чат-бот"),
            row(source=m.FREELANCE, title="Разовая работа по расшифровке аудио", evidence="Один файл, транскрибация вручную"),
            row(source=m.FREELANCE, title="Нужны лиды", evidence="Нужно увеличить количество звонков через рекламу"),
            row(source=m.INTERNATIONAL, evidence="Заказ закрыт. Need a speech recognition API"),
            row(source=m.ISSUES, assessment="Нужна проверка"),
        ]
        for item in negatives:
            with self.subTest(item=item):
                self.assertEqual(d.choose([item], {}, NOW, lambda *_: "free"), [])
        self.assertTrue(self.live(negatives))
        self.send.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_legacy_journal_and_no_repeat_after_unknown(self):
        old = {"test-v1": {"status":"sent","attempts":2}, "fl-101":{"status":"sent","attempts":1}}
        local_save(self.path, old)
        with patch.object(tg,"fl_access") as check:
            self.assertTrue(self.live([row()]))
            check.assert_not_called()
        self.send.assert_not_called()
        first = row(m.TENDERS)
        self.send.side_effect = TimeoutError("after request")
        with self.assertRaises(TimeoutError):
            self.live([first])
        after = json.loads(self.path.read_text())
        self.assertEqual(after["test-v1"],old["test-v1"])
        self.assertEqual(after["fl-101"],old["fl-101"])
        entry = after[d.slot_id(NOW)]
        self.assertEqual((entry["status"],entry["attempts"]),("unknown",1))
        self.assertNotIn(first["title"],self.path.read_text())
        self.send.side_effect = None
        self.assertTrue(self.live([row(m.FREELANCE, now=NOW+timedelta(minutes=1))], NOW+timedelta(minutes=1)))
        self.assertEqual(self.send.call_count,1)  # 05:59 → 06:00: нового окна недостаточно.
        later = NOW+timedelta(hours=6,minutes=13)
        self.assertTrue(self.live([row(m.TENDERS, now=later),row(m.FREELANCE, now=later)],later))
        self.assertEqual(self.send.call_count,2)
        self.assertNotIn(first["url"], self.send.call_args.args[0])
        self.assertIn(SOURCE_FIXTURES[m.FREELANCE][0],self.send.call_args.args[0])

    def test_actual_reservation_time_after_page_check(self):
        later=NOW+timedelta(seconds=30)
        finished=later+timedelta(seconds=15)
        with patch.object(tg,"datetime") as clock, patch.object(tg,"fl_access",return_value="free"):
            clock.now.side_effect=[NOW,later,finished]
            self.assertTrue(tg.run(self.folder,"live",[row()],self.send,save=local_save))
        entry=json.loads(self.path.read_text())[d.slot_id(later)]
        self.assertEqual(entry["reserved_at"],later.isoformat())
        self.assertEqual(entry["finished_at"],finished.isoformat())
        self.assertTrue(d.cooldown(json.loads(self.path.read_text()),finished+timedelta(hours=6,seconds=-1)))
        self.assertFalse(d.cooldown(json.loads(self.path.read_text()),finished+timedelta(hours=6)))

    def test_failure_to_reserve_prevents_network_and_rejection_no_retry(self):
        with self.assertRaises(OSError):
            self.live([row(m.TENDERS)], save=Mock(side_effect=OSError()))
        self.send.assert_not_called()
        self.send.return_value = "rejected"
        self.assertFalse(self.live([row(m.TENDERS)]))
        self.assertTrue(self.live([row(m.TENDERS)]))
        self.send.assert_called_once()

    def test_dedup_cross_site_not_same_title_alone(self):
        same = dict(title="Нужно внедрить распознавание телефонных звонков в систему CRM",
                    evidence="Нужна интеграция автоматического распознавания речи через API для поддержки")
        a = row(m.PROJECTS, **same, url="https://www.fl.ru/projects/201/", key="201")
        b = row(m.FREELANCE, **same, key="202")
        self.assertEqual(len(d.choose([a,b],{},NOW,lambda *_:"unconfirmed")),1)
        c = dict(b, evidence="Нужно внедрить распознавание речи через API для обучения сотрудников", key="203",org="Компания Y")
        self.assertEqual(len(d.choose([a,c],{},NOW,lambda *_:"unconfirmed")),2)
        t = row(m.TENDERS, **same, key="301", org="Заказчик A", url="https://sprosradar.ru/zakupki/44/301/")
        u = dict(t, key="302", org="Заказчик Б", url="https://sprosradar.ru/zakupki/44/302/")
        self.assertEqual(len(d.choose([t,u],{},NOW,lambda *_:"free")),2)

    def test_limit_live_checks_and_length_and_private_contacts(self):
        fl = [row(key=str(i), url=f"https://www.fl.ru/projects/{i}/",
                  published=(NOW-timedelta(minutes=i)).isoformat()) for i in range(10,20)]
        page = Mock(return_value=None)
        self.assertFalse(d.choose(fl,{},NOW,page))
        self.assertEqual(page.call_count,d.MAX_FL_CHECKS)
        self.assertEqual(page.call_args_list[0].args[0],"https://www.fl.ru/projects/10/")
        # Высокая длина и emoji: строки обрезаются, итог не превышает лимит Telegram.
        rows = [row(m.TENDERS, key=str(i), url=f"https://sprosradar.ru/zakupki/44/{i}/",
                    org="Компания "+str(i), title="Система распознавания речи "+str(i)+" 😀"*300,
                    evidence="Распознавание речи через API @private_username t.me/private email@example.com "+"😀"*500)
                for i in range(5)]
        text, included = d.build_digest(d.choose(rows,{},NOW,lambda *_:"free"),NOW)
        self.assertEqual(len(included),5)
        self.assertLessEqual(d.message_units(text),d.MAX_MESSAGE_UNITS)
        self.assertNotIn("@private_username",text)
        self.assertNotIn("t.me/private",text)
        self.assertNotIn("email@example.com",text)

    @patch("builtins.print")
    def test_scan_feeds_all_sources_and_preserves_no_archive_on_next_run(self, _):
        fixtures = {source: row(source, now=datetime.now(timezone.utc)) for source in SOURCE_FIXTURES}
        def fetcher(source):
            return lambda run: iter([dict(fixtures[source])])
        names = {m.PROJECTS:"freelance_search",m.FREELANCE:"freelance_ru_search",m.TENDERS:"tender_search",
                 m.JOBS:"job_search",m.ISSUES:"issue_search",m.INTERNATIONAL:"freelancer_search"}
        for source, name in names.items():
            patcher = patch.object(m,name,fetcher(source))
            patcher.start()
            self.addCleanup(patcher.stop)
        with patch.object(m,"direct_rss",side_effect=lambda run,workspace:fetcher(m.WORKSPACE if workspace else m.HUNT)(run)):
            first, second = self.folder/"one",self.folder/"two"
            ledger = self.folder/"seen.json"
            candidates=[]
            m.scan(first,candidates)
            self.assertEqual({r["source"] for r in candidates},set(SOURCE_FIXTURES))
            self.assertTrue(all(r["new"] for r in candidates))
            history.save(first/"history.sqlite",ledger)
            second.mkdir()
            history.restore(ledger,second/"history.sqlite")
            again=[]
            m.scan(second,again)
            self.assertEqual(len(again),8)
            self.assertTrue(all(not r["new"] for r in again))
            self.assertTrue(self.live(again,datetime.now(timezone.utc)))
            self.send.assert_not_called()

    def test_workflow_cli_entry_point_mocked_end_to_end(self):
        script=Path(tg.__file__).resolve()
        state=self.folder/".state"
        state.mkdir()
        ledger=state/"delivery.json"
        local_save(ledger,{"test-v1":{"status":"sent","attempts":2}})
        candidates=self.folder/"candidates.json"
        now=datetime.now(timezone.utc)
        candidates.write_text(json.dumps([row(m.TENDERS,now=now)]),encoding="utf-8")
        def response(**result):
            return Mock(status=200,read=lambda:json.dumps({"ok":True,"result":result}).encode())
        original=Path.cwd()
        try:
            os.chdir(self.folder)
            with (
                patch.dict(os.environ,TELEGRAM_BOT_TOKEN="fixture-token",TELEGRAM_CHAT_ID="-10042",
                           CANDIDATES=str(candidates)),
                patch.object(sys,"argv",[str(script),"live"]),
                patch("http.client.HTTPSConnection") as conn,
                patch("subprocess.run") as git,
            ):
                conn.return_value.getresponse.side_effect=[
                    response(id=42),response(type="supergroup"),response(status="member"),response(message_id=7)]
                runpy.run_path(str(script),run_name="__main__")
                methods=[call.args[1].split("/")[-1] for call in conn.return_value.request.call_args_list]
                self.assertEqual(methods,["getMe","getChat","getChatMember","sendMessage"])
                self.assertEqual(git.call_count,6)
                text=json.loads(conn.return_value.request.call_args.args[2])["text"]
                self.assertIn("Прямой спрос",text)
                self.assertNotIn("fixture-token",text)
        finally:
            os.chdir(original)
        stored=json.loads(ledger.read_text())
        self.assertEqual(stored["test-v1"]["attempts"],2)
        digest_entries=[entry for key,entry in stored.items() if key.startswith("digest-v1-")]
        self.assertEqual(len(digest_entries),1)
        self.assertEqual(digest_entries[0]["status"],"sent")

    def test_missing_or_corrupt_digest_metadata_fails_closed(self):
        local_save(self.path, {"digest-v1-old":{"status":"sent","attempts":1}})
        with self.assertRaises(ValueError):
            self.live([row(m.TENDERS)])
        self.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
