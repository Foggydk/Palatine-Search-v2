"""Доставка в Telegram. В общей ветке хранятся только идентификаторы и статусы."""
import html
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlsplit
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

import digest_rules as digest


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


PROJECT_URL = re.compile(r"https://www\.fl\.ru/projects/([0-9]{1,12})/")
FREE_MARK = re.compile(r"\s+\((?:Бюджет:[^()]*,\s*)?для всех\)\s*$", re.I)


def eligible(row, now):
    if (not isinstance(row, dict) or row.get("source") != "Заказы · FL.ru"
            or row.get("assessment") != "Запрос исполнителя"
            or not isinstance(row.get("url"), str) or not PROJECT_URL.fullmatch(row["url"])
            or not isinstance(row.get("title"), str) or not FREE_MARK.search(row["title"])
            or not isinstance(row.get("evidence"), str)):
        return False
    try:
        stamp = datetime.fromisoformat(row.get("published") or "")
    except (TypeError, ValueError):
        return False
    return stamp.tzinfo is not None and timedelta(0) <= now-stamp <= timedelta(hours=24)


def normalize_title(text):
    return " ".join(html.unescape(text).split())


class ProjectPage(HTMLParser):
    """Проверяем живую карточку FL.ru, её заголовок и кнопку отклика."""
    VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self, number):
        super().__init__()
        self.number = number
        self.stack = []
        self.canonical = None
        self.title = []
        self.reply = []
        self.has_reply = False

    @staticmethod
    def hidden(tag, attrs):
        return (tag in {"template", "noscript"} or any(k in attrs for k in ("hidden", "disabled", "inert"))
                or any((attrs.get(k) or "").lower() == "true" for k in ("aria-hidden", "aria-disabled"))
                or bool({"d-none", "hidden", "disabled", "_disabled", "invisible"} & set((attrs.get("class") or "").split()))
                or bool(re.search(r"(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))\b",
                                  attrs.get("style") or "", re.I)))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        hidden = self.hidden(tag, a) or any(frame[2] for frame in self.stack)
        if tag == "link" and not hidden and any(frame[0] == "head" for frame in self.stack):
            if "canonical" in (a.get("rel") or "").lower().split():
                self.canonical = a.get("href")
        if tag in self.VOID:
            return
        capture = ""
        if not hidden:
            if tag == "h1" and a.get("id") == "prj_name_" + self.number:
                self.title = []
                capture = "title"
            elif (tag == "a" and a.get("id") == "reply_offer"
                  and any(frame[1] == "project_info_" + self.number for frame in self.stack)):
                # У открытой карточки гостя кнопка ведёт на регистрацию исполнителя.
                target = urlsplit(a.get("href") or "")
                if ((target.scheme, target.netloc) in (("", ""), ("https", "www.fl.ru"))
                        and target.path == "/account/registration/"
                        and target.query == "providerType=1" and not target.fragment):
                    self.reply = []
                    capture = "reply"
        self.stack.append((tag, a.get("id"), hidden, capture))

    def handle_data(self, data):
        if self.stack and not self.stack[-1][2]:
            if any(frame[3] == "title" for frame in self.stack):
                self.title.append(data)
            if any(frame[3] == "reply" for frame in self.stack):
                self.reply.append(data)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            frame = self.stack[i]
            if frame[0] == tag:
                if frame[3] == "reply":
                    self.has_reply |= normalize_title("".join(self.reply)).casefold() == "откликнуться"
                del self.stack[i:]
                break


def fl_access(url, rss_title):
    from monitor import fetch, plain
    match = PROJECT_URL.fullmatch(url)
    if not match or not isinstance(rss_title, str):
        return None
    try:
        page = fetch(url).decode("utf-8")
        page = re.sub(r"<!--.*?-->|<(script|style)\b.*?</\1>", " ", page, flags=re.I | re.S)
        card = ProjectPage(match[1])
        card.feed(page)
        card.close()
        canonical = urlsplit(card.canonical or "")
        canonical_path = re.fullmatch(r"/projects/([0-9]{1,12})/(?:[^/]+\.html)?", canonical.path)
        if (canonical.scheme != "https" or canonical.netloc != "www.fl.ru" or not canonical_path
                or canonical_path[1] != match[1] or not card.has_reply or not card.title):
            return None
        actual = normalize_title("".join(card.title))
        without_mark = normalize_title(FREE_MARK.sub("", rss_title))
        original_title = normalize_title(rss_title)
        without_budget = normalize_title(digest.TITLE_MARK.sub("", rss_title))
        if not actual or actual not in (original_title, without_mark, without_budget):
            return None
        free = bool(FREE_MARK.search(rss_title) and actual == without_mark and actual != original_title)
    except (OSError, UnicodeError, HTTPException, ValueError):
        return None
    if re.search(r"заказ закрыт|проект закрыт|в архиве|исполнитель выбран|при[её]м откликов заверш[её]н",
                 plain(page), re.I):
        return None
    return "free" if free else "unconfirmed"


def still_open(url, rss_title):
    return fl_access(url, rss_title) == "free"


def run(folder, mode, candidates, transport, *, now=None, save=None):
    path = folder / "delivery.json"
    save = save or persist
    if mode == "test":
        text = ("ТЕСТ · Palatine Speech · вымышленный заказ\n"
                "Нужна автоматическая расшифровка звонков в CRM.\n"
                "Подойдёт Speech API. Условие теста — бесплатный отклик.\n"
                "https://palatine-search.web.app/")
        first = deliver(path, "test-v1", text, transport, save)
        print("Тест Telegram:", first)
        if first not in ("sent", "duplicate"):
            return False
        second = deliver(path, "test-v1", text, transport, save)
        print("Повтор:", second)
        return second == "duplicate"
    if mode != "live":
        raise ValueError("Неизвестный режим")
    fixed_now = now
    clock = lambda: fixed_now or datetime.now(timezone.utc)
    now = clock()
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(state, dict):
        raise ValueError("Некорректная история доставки")
    window = digest.slot_id(now)
    new_count = sum(isinstance(row, dict) and row.get("new") is True for row in candidates)
    if window in state or digest.cooldown(state, now):
        print("Telegram: окно уже использовано, новых публикаций на сайте", new_count)
        return True
    items = digest.choose(candidates, state, now, fl_access)
    # Запросы к страницам FL.ru занимают время. Повторно проверяем интервал и свежесть
    # прямо перед резервированием отправки.
    now = clock()
    window = digest.slot_id(now)
    if window in state or digest.cooldown(state, now):
        print("Telegram: окно уже использовано, новых публикаций на сайте", new_count)
        return True
    items = [item for item in items if digest.classify(item.row, now) is not None]
    text, included = digest.build_digest(items, now)
    if not included:
        print("Telegram: новых публикаций", new_count, "сильных сигналов для сводки нет")
        return True
    # Резервируем весь пакет до сетевого запроса. При сбое/таймауте не дублируем его.
    state[window] = {
        "status": "unknown", "attempts": 1, "reserved_at": now.isoformat(),
        "members": sorted({item.member for item in included}),
        "aliases": sorted(set().union(*(item.aliases for item in included))),
    }
    save(path, state)
    result = transport(text)
    if result in ("sent", "rejected"):
        state[window]["status"] = result
    state[window]["finished_at"] = clock().isoformat()
    save(path, state)
    print("Telegram: сводка", result, "карточек", len(included),
          "новых без отправки (на сайте)", max(0, new_count-len(included)))
    return result == "sent"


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
