"""Разбор рассылки FL.ru из отдельного ящика Beget. Текст писем не публикуется."""
import imaplib
import re
import ssl
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

SENDERS = ("no_reply@fl.ru", "no_reply@free-lance.ru", "news@email.fl.ru")
PROJECT = re.compile(r"https?://(?:www\.)?fl\.ru/projects/([0-9]{1,12})(?=[/?#\s]|$)", re.I)
MAX_MESSAGES = 80


class Digest(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip = True
        if tag == "a" and not self.skip:
            href = dict(attrs).get("href") or ""
            if PROJECT.match(href):
                self.parts.append(href)

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip = False

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def parse_digest(message):
    if parseaddr(str(message.get("From", "")))[1].lower() not in SENDERS:
        return {}
    body = message.get_body(preferencelist=("html", "plain"))
    if not body:
        return {}
    text = body.get_content()
    if body.get_content_subtype() == "html":
        parser = Digest()
        parser.feed(text)
        parser.close()
        text = " ".join(parser.parts)
    links = list(PROJECT.finditer(text))
    if not links:
        return {}
    ids = {link[1] for link in links}
    if len(ids) == 1:
        return {links[0][1]: str(message.get("Subject", "")) + " " + text}
    # В дайджесте каждое описание относится только к ссылке перед ним.
    orders = {}
    for i, link in enumerate(links):
        end = links[i+1].start() if i+1 < len(links) else len(text)
        orders.setdefault(link[1], []).append(text[link.end():end])
    return {key: " ".join(parts) for key, parts in orders.items()}


def read_orders(user, password, notes, stats):
    today = datetime.now(timezone.utc)
    since = imaplib.Time2Internaldate(today - timedelta(days=7))[1:12].strip()
    stats["stage"] = "CONNECT"
    with imaplib.IMAP4_SSL("imap.beget.com", 993, ssl_context=ssl.create_default_context(), timeout=15) as box:
        stats["stage"] = "LOGIN"
        try:
            box.login(user.strip(), password.rstrip("\r\n"))
        except imaplib.IMAP4.error as exc:
            # В журнал попадает только код из фиксированного списка.
            response = str(exc).upper()
            for code in ("AUTHENTICATIONFAILED", "AUTHORIZATIONFAILED", "UNAVAILABLE", "PRIVACYREQUIRED", "CONTACTADMIN"):
                if code in response:
                    stats["stage"] = "LOGIN_" + code
                    break
            raise
        stats["stage"] = "INBOX"
        if box.select("INBOX", readonly=True)[0] != "OK":
            raise ValueError("INBOX")
        stats["stage"] = "SEARCH"
        status, data = box.uid("SEARCH", None, "SINCE", since, "SMALLER", "1048576",
                               "OR", "FROM", SENDERS[0], "OR", "FROM", SENDERS[1], "FROM", SENDERS[2])
        if status != "OK":
            raise ValueError("SEARCH")
        uids = data[0].split()
        if len(uids) > MAX_MESSAGES:
            notes.add(f"Проверены последние {MAX_MESSAGES} писем FL.ru")
        if not uids:
            notes.add("Нет рассылок FL.ru за 7 дней")
        found = False
        for uid in reversed(uids[-MAX_MESSAGES:]):
            stats["stage"] = "FETCH"
            status, parts = box.uid("FETCH", uid, "(BODY.PEEK[])")
            if status != "OK" or not parts or not isinstance(parts[0], tuple):
                stats["errors"] += 1
                notes.add("Часть писем FL.ru недоступна")
                continue
            stats["letters"] += 1
            stats["stage"] = "PARSE"
            raw = parts[0][1]
            try:
                message = BytesParser(policy=policy.default).parsebytes(raw)
                date = parsedate_to_datetime(str(message.get("Date", "")))
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                if not today - timedelta(days=7) <= date <= today + timedelta(minutes=10):
                    continue
                orders = parse_digest(message)
            except (ValueError, TypeError, LookupError, OverflowError, AttributeError):
                stats["errors"] += 1
                notes.add("Не удалось разобрать часть писем FL.ru")
                continue
            for number, text in orders.items():
                found = True
                yield number, date.date().isoformat(), " ".join(text.split())
        if uids and not found:
            notes.add("Письма FL.ru найдены, прямые ссылки на заказы не распознаны")
        stats["stage"] = "LOGOUT"
