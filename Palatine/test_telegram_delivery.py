import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import telegram_delivery as tg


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
                        url="https://www.fl.ru/projects/101/", new=True)

    def test_test_chat_separate_from_live_and_no_archive(self):
        original = tg.deliver
        def local(*args):
            return original(*args, save=local_save)
        send = Mock(return_value="sent")
        with patch.object(tg, "deliver", local), patch.object(tg, "still_open", return_value=True):
            self.assertTrue(tg.run(self.folder, "test", [], send))
            self.assertTrue(tg.run(self.folder, "test", [], send))
            self.assertEqual(send.call_count, 1)
            self.assertIn("ТЕСТ", send.call_args.args[0])
            self.assertTrue(tg.run(self.folder, "live", [dict(self.row, new=False)], send))
            self.assertEqual(send.call_count, 1)
            self.assertTrue(tg.run(self.folder, "live", [self.row, self.row], send))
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
        fetch.side_effect = ["Откликнуться".encode(), "Заказ закрыт. Откликнуться".encode(), TimeoutError()]
        self.assertTrue(tg.still_open(self.row["url"]))
        self.assertFalse(tg.still_open(self.row["url"]))
        self.assertFalse(tg.still_open(self.row["url"]))

    def test_only_recent_verified_orders(self):
        now = datetime.now(timezone.utc)
        for source in ("Тендеры · Workspace", "Заказы · Freelancehunt", "Заказы · Freelancer.com", "Заказы · Freelance.ru"):
            self.assertFalse(tg.eligible(dict(self.row, source=source), now))
        self.assertIn("Бесплатный отклик", tg.message(self.row))
        for override in [dict(assessment="Нужна проверка"), dict(title="Ищем подрядчика для всех клиентов"),
                         dict(published=(now-timedelta(hours=25)).isoformat()), dict(published="2026-12-25")]:
            self.assertFalse(tg.eligible(dict(self.row, **override), now))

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
