import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import telegram_delivery as tg
import digest_rules as digest


def local_save(path, state):
    path.write_text(json.dumps(state), encoding="utf-8")


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder/"delivery.json"
        self.row = dict(source="Заказы · FL.ru", title="Интеграция ASR в CRM (для всех)",
                        evidence="Нужно распознавание звонков", assessment="Запрос исполнителя",
                        published=datetime.now(timezone.utc).isoformat(),
                        url="https://www.fl.ru/projects/101/", key="101", first=datetime.now(timezone.utc).isoformat(), new=True)

    def test_test_chat_separate_from_live_and_no_archive(self):
        send = Mock(return_value="sent")
        with patch.object(tg, "fl_access", return_value="free"):
            self.assertTrue(tg.run(self.folder, "test", [], send, save=local_save))
            self.assertTrue(tg.run(self.folder, "test", [], send, save=local_save))
            self.assertEqual(send.call_count, 1)
            self.assertIn("ТЕСТ", send.call_args.args[0])
            self.assertTrue(tg.run(self.folder, "live", [dict(self.row, new=False)], send, save=local_save))
            self.assertEqual(send.call_count, 1)
            self.assertTrue(tg.run(self.folder, "live", [self.row, self.row], send, save=local_save))
            self.assertEqual(send.call_count, 2)
            self.assertIn(self.row["url"], send.call_args.args[0])
            self.assertNotIn(self.row["title"], self.path.read_text())

    def test_uncertain_or_interrupted_send_is_never_replayed(self):
        send = Mock(side_effect=RuntimeError("crash after request"))
        with self.assertRaises(RuntimeError):
            tg.deliver(self.path, "key", "text", send, local_save)
        self.assertEqual(tg.deliver(self.path, "key", "text", send, local_save), "unknown")
        send.assert_called_once()

    def test_persistence_failure_prevents_send(self):
        send = Mock()
        with self.assertRaises(OSError):
            tg.deliver(self.path, "key", "text", send, Mock(side_effect=OSError()))
        send.assert_not_called()

    def test_explicit_rejections_bounded(self):
        send = Mock(return_value="rejected")
        for _ in range(3):
            self.assertEqual(tg.deliver(self.path, "key", "text", send, local_save), "rejected")
        self.assertEqual(send.call_count, 2)

    @patch("monitor.fetch")
    def test_closed_and_unavailable_pages(self, fetch):
        canonical = '<head><link rel="canonical" href="https://www.fl.ru/projects/101/example.html"></head>'
        title = '<h1 id="prj_name_101">Интеграция ASR в CRM</h1>'
        reply = '<a id="reply_offer" href="/account/registration/?providerType=1">Откликнуться</a>'
        def card(button=reply, header=title):
            return canonical + header + '<div id="project_info_101">' + button + '</div>'
        for body, expected in [
            (card(), True),
            (card("<p>Кнопка Откликнуться</p>"), False),
            (card("<!-- " + reply + " -->"), False),
            (card("<script>" + reply + "</script>"), False),
            (card("<template>" + reply + "</template>"), False),
            (card().replace("/101/", "/1010/"), False),
            (card().replace("/101/", "/101/../102/"), False),
            (card().replace("www.fl.ru", "example.org"), False),
            (card().replace("project_info_101", "project_info_102"), False),
            (card().replace("prj_name_101", "prj_name_102"), False),
            (card(reply.replace('<a ', '<a aria-disabled="true" ')), False),
            (card(reply.replace('<a ', '<a style="display: none" ')), False),
            (card(reply.replace('<a ', '<a class="d-none" ')), False),
            (card('<div hidden>' + reply + '</div>'), False),
            (card(reply.replace('/account/registration/?providerType=1', '#')), False),
            (card(reply.replace('/account/registration/?providerType=1', 'javascript:void(0)')), False),
            (card(reply.replace('/account/registration/?providerType=1', '//example.org/account/registration/?providerType=1')), False),
            (card(header=title.replace("CRM", "CRM (для всех)")), False),
            (card() + "<p>Заказ закрыт</p>", False),
        ]:
            with self.subTest(body=body):
                fetch.return_value = body.encode()
                self.assertEqual(tg.still_open(self.row["url"], self.row["title"]), expected)
        fetch.return_value = card().encode()
        self.assertTrue(tg.still_open(self.row["url"], "Интеграция ASR в CRM (Бюджет: 5 000 ₽, для всех)"))
        self.assertFalse(tg.still_open(self.row["url"], "Интеграция ASR в CRM"))
        fetch.side_effect = TimeoutError()
        self.assertFalse(tg.still_open(self.row["url"], self.row["title"]))

    def test_invalid_or_future_dates_do_not_abort_a_live_batch(self):
        send = Mock(return_value="sent")
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        with patch.object(tg, "fl_access", return_value="free") as page:
            rows = [dict(self.row, published=x) for x in ("нет даты", None, future, "2026-99-99", 123)]
            rows.extend([dict(self.row, url=None), dict(self.row, title=None), {}, None, self.row])
            self.assertTrue(tg.run(self.folder, "live", rows, send, save=local_save))
        page.assert_called_once_with(self.row["url"], self.row["title"])
        send.assert_called_once()

    def test_live_delivery_uses_page_gate_and_keeps_history(self):
        send = Mock(return_value="sent")
        page = ('<head><link rel="canonical" href="https://www.fl.ru/projects/101/example.html"></head>'
                '<h1 id="prj_name_101">Интеграция ASR в CRM</h1>'
                '<div id="project_info_101">'
                '<a id="reply_offer" href="/account/registration/?providerType=1">Откликнуться</a></div>')
        with patch("monitor.fetch") as fetch:
            fetch.return_value = page.replace("reply_offer", "wrong").encode()
            self.assertTrue(tg.run(self.folder, "live", [self.row], send, save=local_save))
            send.assert_not_called()
            self.assertFalse(self.path.exists())
            fetch.return_value = page.encode()
            self.assertTrue(tg.run(self.folder, "live", [self.row], send, save=local_save))
            self.assertTrue(tg.run(self.folder, "live", [self.row], send, save=local_save))
            send.assert_called_once()
            entry = next(iter(json.loads(self.path.read_text()).values()))
            self.assertEqual((entry["status"], entry["attempts"], len(entry["members"])), ("sent", 1, 1))

    def test_only_recent_verified_orders(self):
        now = datetime.now(timezone.utc)
        for source in ("Тендеры · Workspace", "Заказы · Freelancehunt", "Заказы · Freelancer.com", "Заказы · Freelance.ru"):
            self.assertFalse(tg.eligible(dict(self.row, source=source), now))
        self.assertIn("Бесплатный отклик", tg.message(self.row))
        for override in [dict(assessment="Нужна проверка"), dict(title="Ищем подрядчика для всех клиентов"),
                         dict(published=(now-timedelta(hours=25)).isoformat()), dict(published="2026-12-25"),
                         dict(published=(now-timedelta(hours=24, microseconds=1)).isoformat())]:
            self.assertFalse(tg.eligible(dict(self.row, **override), now))
        self.assertTrue(tg.eligible(dict(self.row, published=(now-timedelta(hours=24)).isoformat()), now))

    @patch("telegram_delivery.telegram_api")
    def test_check_only_reads_bot_group_and_permissions(self, api):
        def ok(**values):
            return 200, {"ok": True, "result": values}
        bot = ok(id=123)
        group = ok(type="supergroup")
        for chat, results, reason in [
            ("-42", [(401, {"description": "hidden"})], "токен"),
            ("123", [bot], "самого бота"),
            ("42", [bot], "минус"),
            ("-42", [bot, (400, {})], "недоступна"),
            ("-42", [bot, ok(type="channel")], "не является группой"),
            ("-42", [bot, group, ok(status="left")], "не состоит"),
            ("-42", [bot, group, ok(status="restricted", is_member=True, can_send_messages=False)], "запрещено"),
        ]:
            api.side_effect = results
            with self.assertRaisesRegex(SystemExit, reason) as error:
                tg.check_access("fake", chat)
            self.assertNotIn("hidden", str(error.exception))
        api.side_effect = [bot, group, ok(status="member")]
        tg.check_access("fake", "-42")
        self.assertEqual({call.args[1] for call in api.call_args_list}, {"getMe", "getChat", "getChatMember"})

    @patch("telegram_delivery.HTTPSConnection")
    def test_telegram_api_outcomes(self, client):
        conn = client.return_value
        conn.getresponse.side_effect = [
            Mock(status=200, read=lambda: b'{"ok":true,"result":{"message_id":1}}'),
            Mock(status=403, read=lambda: b'{"ok":false}'), TimeoutError(),
        ]
        for expected in ["sent", "rejected", "unknown"]:
            self.assertEqual(tg.send("fake", "-123", "test"), expected)
        self.assertEqual(json.loads(conn.request.call_args.args[2])["chat_id"], "-123")
