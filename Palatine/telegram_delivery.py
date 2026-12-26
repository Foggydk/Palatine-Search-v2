"""Доставка в Telegram. В общей ветке хранятся только идентификаторы и статусы."""
import html
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
from pathlib import Path


def message(row):
    lines = ["Palatine Speech · Заказы на обработку речи",
             row["source"] + " · " + row["published"],
             html.unescape(row["title"])[:260], row["evidence"][:550]]
    if row.get("org") and row["org"] != "Организация не указана":
        lines.append("Автор или компания — " + row["org"][:150])
    lines.extend(["Можно предложить распознавание речи через Speech API.",
                  "Бесплатный отклик · FL.ru · «для всех».", row["url"]])
    return "\n".join(lines)


def telegram_api(token, method, params):
    # Не записываем URL с токеном и содержимое ответа в логи.
    conn = HTTPSConnection("api.telegram.org", timeout=15)
    try:
        payload = json.dumps(params).encode()
        conn.request("POST", "/bot"+token+"/"+method, payload, {"Content-Type":"application/json"})
        response = conn.getresponse()
        data = json.loads(response.read())
        if isinstance(data, dict):
            return response.status, data
    except (OSError, ValueError, HTTPException, AttributeError):
        pass
    finally:
        conn.close()
    return 0, {}


def check_access(token, chat):
    def lookup(method, params, reason):
        status, data = telegram_api(token, method, params)
        if status == 200 and data.get("ok") is True and isinstance(data.get("result"), dict):
            return data["result"]
        if status not in (400, 401, 403, 404):
            raise SystemExit("Telegram: временная ошибка проверки " + method)
        raise SystemExit("Telegram: " + reason)

    bot = lookup("getMe", {}, "проверьте токен бота")
    if str(bot.get("id")) == chat:
        raise SystemExit("Telegram: вместо ID группы указан ID самого бота")
    if not re.fullmatch(r"-[1-9][0-9]*", chat):
        raise SystemExit("Telegram: требуется числовой ID тестовой группы со знаком минус")
    group = lookup("getChat", {"chat_id": chat}, "группа недоступна, проверьте ID и добавление бота")
    if group.get("type") not in ("group", "supergroup"):
        raise SystemExit("Telegram: указанный чат не является группой")
    member = lookup("getChatMember", {"chat_id": chat, "user_id": bot["id"]},
                    "не удалось подтвердить участие бота в группе")
    role = member.get("status")
    if role in ("left", "kicked") or (role == "restricted" and not member.get("is_member")):
        raise SystemExit("Telegram: бот не состоит в группе")
    if ((role == "member" and group.get("permissions", {}).get("can_send_messages") is False)
            or (role == "restricted" and not member.get("can_send_messages"))):
        raise SystemExit("Telegram: боту запрещено отправлять сообщения")
    print("Telegram: доступ к тестовой группе подтверждён")


def send(token, chat, text):
    status, data = telegram_api(token, "sendMessage", {"chat_id": chat, "text": text,
                                                      "link_preview_options": {"is_disabled": True}})
    result = data.get("result")
    if status == 200 and data.get("ok") is True and isinstance(result, dict) and result.get("message_id"):
        return "sent"
    if 400 <= status < 500 and data.get("ok") is False:
        print("Telegram: отказ в отправке, HTTP", status)
        return "rejected"
    return "unknown"


def persist(path, state):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, sort_keys=True, indent=2)+"\n", encoding="utf-8")
    temp.replace(path)
    for args in (["add", path.name], ["commit", "-m", "Зафиксировать статус уведомления"],
                 ["push", "origin", "HEAD:refs/heads/palatine-history"]):
        subprocess.run(["git", *args], cwd=path.parent, check=True)


def deliver(path, key, text, transport, save=persist):
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    previous = state.get(key, {"status":"pending", "attempts":0})
    if previous["status"] == "sent":
        return "duplicate"
    if previous["status"] != "pending" and previous["status"] != "rejected":
        return "unknown"
    if previous["attempts"] >= 2:
        return "rejected"
    # Сначала закрепляем попытку. При обрыве после отправки повтор требует проверки чата.
    state[key] = {"status":"unknown", "attempts":previous["attempts"]+1}
    save(path, state)
    result = transport(text)
    if result in ("sent", "rejected"):
        state[key]["status"] = result
        save(path, state)
    return result


def eligible(row, now):
    if (row["source"] != "Заказы · FL.ru" or row["assessment"] != "Запрос исполнителя"
            or not re.fullmatch(r"https://www\.fl\.ru/projects/\d+/", row["url"])
            or not re.search(r"(?:\(|,)\s*для всех\)\s*$", row["title"], re.I)):
        return False
    stamp = datetime.fromisoformat(row["published"])
    return stamp.tzinfo is not None and timedelta(0) <= now-stamp <= timedelta(hours=24)


def still_open(url):
    from monitor import fetch, plain
    try:
        page = fetch(url).decode("utf-8")
    except (OSError, UnicodeError, HTTPException):
        return False
    text = plain(re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.I | re.S))
    closed = re.search(r"заказ закрыт|проект закрыт|в архиве|исполнитель выбран|при[её]м откликов заверш[её]н", text, re.I)
    return not closed and "Откликнуться" in text


def run(folder, mode, candidates, transport):
    path = folder / "delivery.json"
    if mode == "test":
        text = ("ТЕСТ · Palatine Speech · вымышленный заказ\n"
                "Нужна автоматическая расшифровка звонков в CRM.\n"
                "Подойдёт Speech API. Условие теста — бесплатный отклик.\n"
                "https://palatine-search.web.app/")
        first = deliver(path, "test-v1", text, transport)
        print("Тест Telegram:", first)
        if first not in ("sent", "duplicate"):
            return False
        second = deliver(path, "test-v1", text, transport)
        print("Повтор:", second)
        return second == "duplicate"
    if mode != "live":
        raise ValueError("Неизвестный режим")
    # Только карточки текущего запуска. Повторять можно лишь явно отклонённую попытку.
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    ok = True
    sent = 0
    for row in candidates:
        if not eligible(row, datetime.now(timezone.utc)):
            continue
        key = "fl-" + row["url"].split("/")[-2]
        if not row["new"] and key not in state:
            continue
        if not still_open(row["url"]):
            print("Telegram", key, "активность не подтверждена, пропускаем")
            continue
        status = deliver(path, key, message(row), transport)
        sent += status == "sent"
        print("Telegram", key, status)
        if status in ("unknown", "rejected"):
            ok = False
    print("Telegram: отправлено новых заказов с бесплатным откликом", sent)
    return ok


if __name__ == "__main__":
    mode = sys.argv[1]
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_TEST_CHAT_ID" if mode in ("test", "check") else "TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        raise SystemExit("Не настроены секреты бота или чата")
    if mode in ("test", "check", "live"):
        check_access(token, chat)
        if mode == "check":
            raise SystemExit(0)
    rows = [] if mode == "test" else json.loads(Path(os.environ["CANDIDATES"]).read_text(encoding="utf-8"))
    if not run(Path(".state"), mode, rows, lambda text: send(token, chat, text)):
        raise SystemExit("Проверить Telegram и статус доставки в delivery.json")
