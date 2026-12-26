"""palatine search — поиск сигналов спроса на Palatine Speech. Python 3.10+, стандартная библиотека."""
import argparse
from collections import Counter
import csv
import html
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from string import Template
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

if __package__:
    from .fl_mail import read_orders
else:
    from fl_mail import read_orders

MSK = timezone(timedelta(hours=3))
TENDERS = "Закупки · СпросРадар"
JOBS = "Вакансии · Хабр Карьера"
PROJECTS = "Заказы · FL.ru"
FREELANCE = "Заказы · Freelance.ru"
ISSUES = "Запросы функций · GitHub"
WORKSPACE = "Тендеры · Workspace"
HUNT = "Заказы · Freelancehunt"
INTERNATIONAL = "Заказы · Freelancer.com"
REPLY_RULES = {
    PROJECTS: "Бесплатный отклик по отметке «для всех». Для Telegram дополнительно проверяем свежесть и доступность заказа.",
    FREELANCE: "Для отклика нужен пакет или премиум. В Telegram — только сильный новый сигнал с пометкой стоимости.",
    WORKSPACE: "Самостоятельный отклик требует PRO. Бесплатно только по приглашению. Проверяем задачу и срок тендера.",
    HUNT: "Площадка объявляла об отказе в работе пользователям из РФ. В Telegram — только рыночный сигнал, без предложения отклика.",
    INTERNATIONAL: "Площадка не допускает пользователей и компании из России. В Telegram — только рыночный сигнал, без предложения отклика.",
}
SPEECH = re.compile(r"речев\w*\s+аналитик|транскри[пб]\w*|распознаван\w*\s+(?:русской\s+)?речи|расшифров\w*\s+(?:аудио|звонк|встреч|запис)|\bASR\b|speech.to.text|transcri(?:pt|b)", re.I)
ACTION = re.compile(r"разрабат|разработ|настраив|улучша|дообуч|внедр|интегр|создава|пилот|тестир|оптимиз", re.I)
DEMAND = re.compile(r"нуж[ен]|требуется|необходим|ищем|ищу|сделать|настроить|разработать|подключить|реализовать|внедрить", re.I)
CONTEXT = re.compile(r"\bCRM\b|срм|телефон|звон[ко]|встреч|голосов|совещани|диктофон|интервью|аудио|(?:колл?|контакт|call)[ -]?(?:центр|center|centre)|разговор|битрикс|amocrm|запис[ьи]|речи в текст|качества операторов", re.I)
TO_TEXT = re.compile(r"(?:звонк|голосов|аудио|разговор|запис).{0,55}в текст|перевод.{0,30}речи в текст|голосов\w* (?:бот|робот)|контрол\w* качества (?:звонков|разговоров|операторов)", re.I)
MANUAL = re.compile(r"вручную|ручн\w* (?:расшифров|транскри)|без (?:ии\b|нейросет|автоматизац)|нужен транскрибатор", re.I)
PAID = re.compile(r"только (?:для )?(?:pro\b|премиум)|платный отклик", re.I)
AUTOMATION = re.compile(r"автомат|интегр|внедр|подключ|API\b|разработ|настро|бот\b|сервис|систем|программ|регуляр|кажд\w+ (?:день|звонок)|потоков", re.I)
PROVIDER = re.compile(r"provider|alternative|self.host|on.prem|data residency|cost|privacy", re.I)
ISSUE_DEMAND = re.compile(r"support|allow|add\b|would like|request|need\b|please|option", re.I)


def fetch(url, params=None):
    if params:
        url += "?" + urlencode(params)
    with urlopen(Request(url, headers={"User-Agent": "SpeechSignalsDemo/1.0"}), timeout=15) as r:
        return r.read()


def plain(raw):
    raw = re.sub(r"<(?:/p|/li|br|/h[1-6])\b[^>]*>", "\n", raw or "", flags=re.I)
    return html.unescape(re.sub(r"<[^>]{1,300}>", " ", raw))


def excerpts(raw):
    return [" ".join(s.split()) for s in re.split(r"[\n\r•]+|(?<=[.!?])\s+", plain(raw)) if s.strip()]


def snippet(line, pattern):
    match = pattern.search(line)
    start = max(0, match.start()-85) if match else 0
    return ("…" if start else "") + line[start:start+250] + ("…" if len(line)>start+250 else "")


def iso_day(raw):
    return (raw or "")[:10]


def signal(key, org, title, url, published, evidence, assessment, next_step, money="", deadline=""):
    if urlsplit(url).scheme not in {"https", "http"}:
        raise ValueError("Некорректная ссылка в ответе источника")
    return dict(key=key, org=org or "Организация не указана", title=title, url=url, published=published,
                evidence=evidence, assessment=assessment, next_step=next_step, money=money, deadline=deadline)


def expired(due, run):
    if not due:
        return False
    if len(due) == 10:
        return due < run["today"]
    try:
        deadline = datetime.fromisoformat(due.replace("Z", "+00:00"))
    except ValueError:
        return False
    # Без смещения не угадываем местное время заказчика.
    return deadline <= run["now"] if deadline.tzinfo else due[:10] < run["today"]


def tender_search(run):
    for query in ("речевой аналитики", "распознавания речи", "автоматизированной обработке вызовов", "транскрибация"):
        params = dict(q=query, state="all", published_from=run["since"], limit=20)
        for page in range(2):
            data = json.loads(fetch("https://sprosradar.ru/api/tenders", params))
            stale = bool((data.get("freshness") or {}).get("snapshot_stale"))
            if stale:
                run["notes"].add("Источник отмечает устаревший срез")
            broken = 0
            for row in data["results"]:
                try:
                    number = row["purchase_number"]
                    if number is None or not str(number).strip():
                        raise ValueError("Нет номера закупки")
                    key = str(number)
                    run["seen"].add(key)
                    state = row["currentness"]["state"]
                    if state not in {"open", "unknown"} or row["currentness"].get("phase") != "invitation":
                        continue
                    due = row.get("application_deadline") or ""
                    valid_due = False
                    if isinstance(due, str) and due:
                        try:
                            datetime.fromisoformat(due.replace("Z", "+00:00"))
                            valid_due = True
                        except ValueError:
                            run["notes"].add("Есть закупки с некорректным сроком")
                    if valid_due and expired(due, run):
                        continue
                    if state == "unknown" and not due:
                        continue
                    if not valid_due:
                        due = ""
                    title = row["title"]
                    positions = [(p.get("name") or "", p.get("sum")) for p in (row.get("purchase_objects") or [])]
                    found = next(((s, v) for s,v in positions if SPEECH.search(s)), None)
                    if not found and not SPEECH.search(title):
                        continue
                    line, amount = found or (title, None)
                    currency = row.get("currency") or ""
                    value = f"Вся закупка: {row['price']} {currency}" if row.get("price") else ""
                    if amount:
                        value += f". Позиция: {amount} {currency}"
                    step = "Сверить ТЗ с возможностями Speech API и выяснить, нужен ли интегратор."
                    grade = "Явная потребность" if state=="open" and valid_due and not stale else "Уточнить статус процедуры"
                    if "сопровожд" in title.lower():
                        grade = "Нужна проверка"
                        step = "Сопровождение действующей системы. Проверить, допускается ли замена компонента."
                    elif re.search("speechkit|роботел", title+" "+line, re.I):
                        grade = "Нужна проверка"
                        step = "Указан конкретный продукт. Сверить в ТЗ допустимость аналога и требования к API."
                    elif "аудиобейдж" in title.lower():
                        grade = "Нужна проверка"
                        step = "Закупка оборудования. Найти интегратора и уточнить, кто выбирает распознавание речи."
                    yield signal(key,row.get("customer_name"),title,row.get("sprosradar_url") or row["canonical_url"],
                                 iso_day(row.get("source_published_at")),snippet(line,SPEECH),grade,step,value,due)
                except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                    broken += 1
            if broken:
                run["notes"].add(f"Пропущено повреждённых записей закупок: {broken}")
            cursor = data.get("next_cursor")
            if not cursor:
                break
            if page == 1:
                run["notes"].add("Достигнут предел 40 результатов на запрос")
            params["cursor"] = cursor


class JobParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.active = dict(attrs).get("type") == "application/ld+json"

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def rss(url, params=None):
    channel = ET.fromstring(fetch(url,params)).find("channel")
    if channel is None:
        raise ValueError("В ответе нет канала RSS")
    return channel.findall("item")


def job_search(run):
    for query in ("ASR", "речевая аналитика"):
        items = rss("https://career.habr.com/vacancies/rss", {"q":query, "per_page":25, "page":1})
        if len(items)>=25:
            run["notes"].add("Проверена первая страница каждой выдачи")
        for item in items:
            try:
                link = urlsplit(item.findtext("link") or "")
                vacancy = re.fullmatch(r"/vacancies/([0-9]+)/?", link.path)
                if link.scheme != "https" or link.netloc != "career.habr.com" or not vacancy:
                    continue
                # В штатной RSS guid — тот же числовой ID, что и в URL вакансии.
                key = (item.findtext("guid") or "").strip() or vacancy[1]
                url = "https://career.habr.com/vacancies/" + vacancy[1]
            except ValueError:
                run["notes"].add("Пропущена вакансия с некорректной ссылкой")
                continue
            if key in run["seen"]:
                continue
            run["seen"].add(key)
            try:
                parser = JobParser()
                parser.feed(fetch(url).decode("utf-8"))
                docs = [json.loads(p) for p in parser.parts]
                job = next(d for d in docs if isinstance(d,dict) and d.get("@type")=="JobPosting")
                if (job.get("validThrough") and iso_day(job["validThrough"]) < run["today"]):
                    continue
                if iso_day(job["datePosted"]) < run["since"]:
                    continue
                lines = excerpts(job["description"])
                found = next((s for s in lines if SPEECH.search(s) and ACTION.search(s)
                              and not re.search(r"^(мы |опыт |навыки|практический опыт|требован)|различные AI-модели",s,re.I)),None)
                if found:
                    yield signal(key,item.findtext("author"),job["title"],url,iso_day(job["datePosted"]),
                                 snippet(found,SPEECH),"Косвенный спрос","Проверить продукт команды и готовность сравнить внешний Speech API с собственной разработкой.")
            except Exception as exc:
                run["notes"].add(f"Не прочитана вакансия {key} ({type(exc).__name__})")


VOICE_TASK = re.compile(r"\b(?:stt|whisper)\b|речев\w* и текстов\w* аналитик|(?:транскриби|транскрипт|транскрибац)\w*|(?:обработк|анализ)\w* (?:записей )?(?:звонков|разговоров)", re.I)
COPY_AUDIO = re.compile(r"(?:прослуш\w*.{0,100}(?:перепечат|выписыва)|перепечат\w*.{0,35}голосов)", re.I)


def rejection(text):
    if PAID.search(text):
        return "платный отклик"
    if MANUAL.search(text) or (COPY_AUDIO.search(text) and not re.search(r"автомат|интегр|\bAPI\b", text, re.I)):
        return "ручная работа"
    if not (SPEECH.search(text) or TO_TEXT.search(text) or VOICE_TASK.search(text)):
        return "нет речевой задачи"
    if not CONTEXT.search(text):
        return "нет контекста"
    if not (DEMAND.search(text) or re.search(r"хотим|нужн|требуются|автоматизировать|создать|внедрение|интеграция|разработка", text, re.I)):
        return "нет явного запроса"
    if not AUTOMATION.search(text):
        if re.search(r"разов\w* (?:работ|задач|расшифров)|одн[оу] (?:интервью|запись)|один (?:файл|звонок)", text, re.I):
            return "разовая работа"
    return ""


def order_grade(text):
    if rejection(text):
        return None
    if not AUTOMATION.search(text):
        return "Нужна проверка"
    return "Запрос исполнителя" if re.search(r"\bдля всех\b", text, re.I) else "Нужна проверка"


def freelance_search(run):
    user, password = os.getenv("FL_MAIL_USER"), os.getenv("FL_MAIL_PASSWORD")
    notes = run["notes"]
    matches, excluded = {}, set()
    reasons = {"почта": {}, "RSS": {}}
    free = set()

    def add(number, day, content, title=None):
        run["seen"].add(number)
        reason = rejection(content)
        channel = "почта" if title is None else "RSS"
        reasons[channel][number] = reason or "совпадение"
        if title and re.search(r"(?:\(|,)\s*для всех\)\s*$", title, re.I):
            free.add(number)
        if reason in {"платный отклик", "ручная работа"}:
            excluded.add(number)
        grade = order_grade(content)
        if not grade:
            return False
        url = f"https://www.fl.ru/projects/{number}/"
        topic = "Речевые технологии"
        # Письма остаются в памяти, публиковать фрагмент можно только из RSS.
        if title or number not in matches:
            matches[number] = signal(url, None, title or f"{topic} · заказ №{number}", url, day,
                snippet(content,SPEECH if SPEECH.search(content) else TO_TEXT) if title else "Совпадение в рассылке FL.ru. Указана дата письма.",
                grade, "Проверить срок, возможность бесплатного отклика и автоматизации обработки речи.")
        return True

    if user and password:
        stats = dict(stage="CONNECT", letters=0, errors=0)
        mail, hits = set(), set()
        try:
            for number, day, content in read_orders(user, password, notes, stats):
                mail.add(number)
                if add(number, day, content):
                    hits.add(number)
        except Exception as exc:
            stats["errors"] += 1
            reason = "TIMEOUT" if isinstance(exc, TimeoutError) else type(exc).__name__
            print("FL IMAP", stats["stage"], reason, flush=True)
            notes.add("Почта недоступна на этапе " + stats["stage"] + ". Охват неполный")
        notes.add(f"Писем {stats['letters']}, заказов {len(mail)}, совпадений {len(hits)}, ошибок {stats['errors']}")
    elif user or password:
        notes.add("Почта настроена не полностью")

    feed, hits, errors = set(), set(), 0
    try:
        for item in rss("https://www.fl.ru/rss/all.xml"):
            try:
                link = urlsplit(item.findtext("link") or "")
                match = re.match(r"^/projects/([0-9]{1,12})(?:/|$)", link.path)
                if link.hostname not in {"fl.ru","www.fl.ru"} or not match:
                    continue
                number = match[1]
                published = parsedate_to_datetime(item.findtext("pubDate") or "")
                if published.date().isoformat() < run["since"]:
                    continue
                title = item.findtext("title") or ""
                content = title + ". " + " ".join(excerpts(item.findtext("description")))
                feed.add(number)
                if add(number, published.isoformat(timespec="minutes"), content, title):
                    hits.add(number)
            except (TypeError, ValueError, OverflowError):
                errors += 1
    except (OSError, ET.ParseError, ValueError) as exc:
        errors += 1
        code = getattr(exc, "code", "сбой")
        notes.add(f"RSS недоступен ({code}). Охват неполный")
        if not run["seen"]:
            notes.add("Сбор прерван")
    notes.add(f"RSS: заказов {len(feed)}, совпадений {len(hits)}, ошибок {errors}")
    for channel, decisions in reasons.items():
        if decisions:
            print("FL.ru", channel, dict(Counter(decisions.values())))
    print("FL.ru RSS, отметка для всех:", len(free))
    for number, result in matches.items():
        if number not in excluded:
            if number not in free:
                result["assessment"] = "Нужна проверка"
            yield result


def freelance_ru_search(run):
    """Первая страница открытых заданий. Видимость не гарантирует бесплатный отклик."""
    catalog = fetch("https://freelance.ru/project/search").decode("utf-8")
    cards = re.findall(r'<article class="task-card\b([^"]*)">(.*?)</article>', catalog, re.S)
    if not cards:
        raise ValueError("Карточки Freelance.ru не найдены, проверьте формат каталога")
    premium = broken = 0
    reasons = Counter()
    for flags, card in cards:
        link = re.search(r'href="/task/view/(\d+)"[^>]*>(.*?)</a>', card, re.S)
        stamp = re.search(r'title="(\d\d\.\d\d\.\d{4}) \d\d:\d\d"', card)
        desc = re.search(r'<p class="task-card__desc">(.*?)</p>', card, re.S)
        if not link or not stamp:
            broken += 1
            continue
        key = link[1]
        run["seen"].add(key)
        if "task-card--premium" in flags or "Только для Премиум" in card:
            premium += 1
            continue
        day = datetime.strptime(stamp[1], "%d.%m.%Y").date().isoformat()
        title = " ".join(plain(link[2]).split())
        text = title + ". " + (" ".join(plain(desc[1]).split()) if desc else "")
        reasons[rejection(text) or "совпадение"] += 1
        if day >= run["since"] and order_grade(text):
            yield signal(key, None, title, "https://freelance.ru/task/view/"+key, day,
                         snippet(text, SPEECH if SPEECH.search(text) else TO_TEXT), "Нужна проверка",
                         "Уточнить условия отклика и проверить, нужна ли автоматизация.")
    if not run["seen"]:
        raise ValueError("Нет читаемых карточек Freelance.ru")
    print("Freelance.ru без Премиум", dict(reasons))
    run["notes"].add(f"Первая страница. Пропущено премиум-заданий {premium}, нечитаемых карточек {broken}")


DIRECT_SPEECH = re.compile(
    r"распознаван\w*\s+(?:\w+\s+){0,2}речи|речев\w+ аналитик|розпізнаван\w+ (?:мовлення|мови)"
    r"|транскри[пб]\w*|расшифров\w* (?:аудио|звонк|встреч|запис)|speech[ -]to[ -]text"
    r"|speech recognition|voice transcription|audio transcription|\b(?:STT|ASR|Deepgram|Whisper)\b", re.I)
DIRECT_TECH = re.compile(
    r"\b(?:api|sdk|backend|pipeline|integration|integrate|implement|websocket|real.time|streaming|chatbot)\b"
    r"|интеграц|інтеграц|интегрир|внедр|автоматич|автоматиз|підключ|подключ|разработ|розроб|бот\b", re.I)
DIRECT_MANUAL = re.compile(
    r"manual transcription|human transcrib|native speakers?|record (?:your|yourself)|sentence recording"
    r"|audio evaluation|without ai|no ai\b|вручну\b|без ші\b", re.I)


def direct_match(text):
    if PAID.search(text) or MANUAL.search(text) or DIRECT_MANUAL.search(text):
        return None
    for match in DIRECT_SPEECH.finditer(text):
        if DIRECT_TECH.search(text[max(0, match.start()-220):match.end()+220]):
            return snippet(text[max(0, match.start()-85):], DIRECT_SPEECH)
    if order_grade(text) and AUTOMATION.search(text):
        return snippet(text, VOICE_TASK if VOICE_TASK.search(text) else TO_TEXT)


def direct_rss(run, workspace):
    host, feed, pattern = (
        ("workspace.ru", "/tenders/rss/", r"/tenders/[\w-]+-(\d+)/?")
        if workspace else ("freelancehunt.com", "/projects.rss", r"/project/[^/]+/(\d+)\.html"))
    items = rss("https://" + host + feed)
    run["notes"].add(f"Открытая RSS-лента · {len(items)} публикаций.")
    for item in items:
        link = urlsplit((item.findtext("link") or "").strip())
        match = re.fullmatch(pattern, link.path)
        if link.scheme != "https" or link.netloc != host or not match:
            run["notes"].add("Пропущены ссылки неизвестного формата.")
            continue
        key = match[1]
        if key in run["seen"]:
            continue
        run["seen"].add(key)
        title = " ".join(excerpts(item.findtext("title")))
        lines = excerpts(item.findtext("description"))
        fields = {}
        if workspace:
            for line in lines:
                label, sep, value = line.partition(":")
                if sep and label.strip() == "Описание проекта":
                    break
                if sep:
                    fields.setdefault(label.strip(), value.strip())
        try:
            def date_field(label):
                return datetime.strptime(fields[label], "%d.%m.%Y").date().isoformat()
            day = (date_field("Дата публикации") if "Дата публикации" in fields else
                   parsedate_to_datetime(item.findtext("pubDate") or "").astimezone(MSK).date().isoformat())
            due = date_field("Крайний срок приема заявок") if workspace else ""
        except (ValueError, KeyError, TypeError, OverflowError):
            run["notes"].add("Пропущены публикации без корректной даты или срока.")
            continue
        if not title or not run["since"] <= day <= run["today"] or expired(due, run):
            continue
        evidence = direct_match(" ".join([title, *lines]))
        if evidence:
            yield signal(key, fields.get("Организатор"), title, "https://" + host + link.path,
                         day, evidence, "Нужна проверка",
                         "Проверить приём заявок, стоимость отклика и возможность подключить Speech API.",
                         fields.get("Бюджет", ""), due)


def freelancer_search(run):
    run["notes"].add("Открытый API · до 50 активных заказов на запрос.")
    for query in ("Deepgram", "Whisper", "STT", "ASR"):
        data = json.loads(fetch("https://www.freelancer.com/api/projects/0.1/projects/active/",
                                {"query": query, "limit": 50, "full_description": "true"}))
        for project in data["result"]["projects"]:
            key = str(project.get("id"))
            if not key.isdigit() or key in run["seen"]:
                continue
            run["seen"].add(key)
            path = project.get("seo_url") or ""
            if (project.get("status") != "active" or project.get("deleted")
                    or not re.fullmatch(r"[\w-]+/[\w-]+", path)):
                continue
            try:
                stamp = datetime.fromtimestamp(project["time_submitted"], MSK)
                due = (stamp + timedelta(days=int(project["bidperiod"]))).isoformat() if project.get("bidperiod") else ""
            except (TypeError, KeyError, ValueError, OverflowError, OSError):
                run["notes"].add("Пропущены заказы с некорректной датой.")
                continue
            if not run["since"] <= stamp.date().isoformat() <= run["today"] or expired(due, run):
                continue
            title = project.get("title") or ""
            evidence = direct_match(" ".join(excerpts(title + " " + (project.get("description") or ""))))
            if title and evidence:
                yield signal(key, None, title, "https://www.freelancer.com/projects/" + path,
                             stamp.isoformat(), evidence, "Нужна проверка",
                             "Проверить язык речи, условия участия и готовность заказчика сменить поставщика API.")


def issue_search(run):
    query = "is:issue is:open repo:chatwoot/chatwoot repo:zammad/zammad repo:RocketChat/Rocket.Chat transcription in:title updated:>=" + run["github_since"]
    data = json.loads(fetch("https://api.github.com/search/issues", {"q":query,"per_page":50,"sort":"updated"}))
    if data["total_count"]>50 or data.get("incomplete_results"):
        run["notes"].add("Выдача GitHub неполная")
    for row in data["items"]:
        key = str(row["id"])
        run["seen"].add(key)
        title = row["title"]
        lines = excerpts(row.get("body") or "")
        found = next((s for s in lines if PROVIDER.search(s) and SPEECH.search(s) and ISSUE_DEMAND.search(s)),None)
        if found and SPEECH.search(title):
            repo = row["repository_url"].split("/repos/")[-1]
            yield signal(key, "Пользователь "+repo,title,row["html_url"],iso_day(row["created_at"]),
                         snippet(found,PROVIDER),"Запрос функции","Выяснить, у каких внедренцев есть такой запрос. Бюджет и позиция владельца продукта неизвестны.")


def atomic(path, content, encoding):
    with tempfile.NamedTemporaryFile("w",encoding=encoding,newline="",dir=path.parent,delete=False) as file:
        temp = Path(file.name)
        file.write(content)
    os.replace(temp,path)


def report(folder, stamp, stats, rows):
    esc = lambda v: html.escape(str(v or ""),quote=True)
    headers = {"source":"Источник","org":"Организация или автор запроса","title":"Публикация","published":"Дата",
               "evidence":"Признак в источнике","assessment":"Оценка","next_step":"Что проверить","money":"Сумма по источнику",
               "deadline":"Срок по источнику","url":"Ссылка","first":"Впервые обнаружено (МСК)"}
    out = io.StringIO()
    writer=csv.writer(out,delimiter=";")
    writer.writerow(headers.values())
    for r in rows:
        values = [str(r.get(k) or "") for k in headers]
        writer.writerow(["'"+v if v.lstrip().startswith(("=","+","-","@")) else v for v in values])
    atomic(folder/"signals.csv",out.getvalue(),"utf-8-sig")
    publications = []
    for row in rows:
        item = {key: esc(value) for key, value in row.items()}
        extra = "".join(
            f'<p class="detail"><b>{label}</b> {item[key]}</p>'
            for key, label in (("money", "Сумма"), ("deadline", "Срок по источнику"))
            if item.get(key)
        )
        publications.append(f"""
            <article><div class="meta"><span>{item['source']}</span><time>{item['published']}</time></div>
            <h3><a href="{item['url']}">{item['title']}</a></h3><p class="org">{item['org']}</p>
            <details><summary>{item['assessment']} · Подробнее</summary>
            <blockquote>{item['evidence']}</blockquote><p class="detail"><b>Что проверить.</b> {item['next_step']}</p>
            {extra}</details></article>""")
    sources = []
    for source, scanned, matches, new, status in stats:
        sources.append(f"""
            <div class="source"><div class="source-name">{esc(source)}</div>
            <p>Просмотрено {scanned} · Совпадений {matches} · Новых {new}</p>
            <p>{esc(status)}</p></div>""")
    template = Template(Path(__file__).with_name("report-template.html").read_text(encoding="utf-8"))
    page = template.substitute(
        stamp=esc(stamp), scanned=sum(s[1] for s in stats), matches=len(rows),
        fresh=sum(s[3] for s in stats), sources="".join(sources),
        publications="".join(publications) or '<p class="empty">В доступной выдаче совпадений нет.</p>',
    )
    atomic(folder/"report.html", page, "utf-8")


def scan(folder, candidates=None):
    folder.mkdir(parents=True,exist_ok=True)
    now=datetime.now(MSK)
    stamp=now.isoformat(timespec="seconds")
    with closing(sqlite3.connect(folder/"history.sqlite", timeout=60)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS signals(source TEXT, key TEXT, first TEXT, last TEXT, data TEXT, PRIMARY KEY(source,key))")
        stats, rows = [], []
        for source, fetcher in [(TENDERS,tender_search),(JOBS,job_search),(PROJECTS,freelance_search),
                                (ISSUES,issue_search),(FREELANCE,freelance_ru_search),
                                (WORKSPACE, lambda run: direct_rss(run, True)),
                                (HUNT, lambda run: direct_rss(run, False)), (INTERNATIONAL, freelancer_search)]:
            run=dict(now=now,today=now.date().isoformat(),since=(now.date()-timedelta(days=30)).isoformat(),
                     github_since=(now.date()-timedelta(days=90)).isoformat(),notes=set(),seen=set())
            found = {}
            try:
                for item in fetcher(run):
                    key = item.get("key")
                    if not isinstance(key, str) or not key.strip():
                        run["notes"].add("Пропущена запись без идентификатора")
                        continue
                    if source in REPLY_RULES and source != PROJECTS:
                        item["next_step"] = REPLY_RULES[source]
                    found[item["key"]]=item
            except Exception as exc:
                run["notes"].add("Сбор прерван: "+str(exc))
            new = 0
            with db:
                for key,item in found.items():
                    item["source"] = source
                    saved=json.dumps(item,ensure_ascii=False)
                    added=db.execute("INSERT OR IGNORE INTO signals VALUES(?,?,?,?,?)",(source,key,stamp,stamp,saved)).rowcount
                    new+=added
                    if not added:
                        db.execute("UPDATE signals SET last=?,data=? WHERE source=? AND key=?",(stamp,saved,source,key))
                    item["first"]=db.execute("SELECT first FROM signals WHERE source=? AND key=?",(source,key)).fetchone()[0]
                    if candidates is not None:
                        candidates.append(dict(item, new=bool(added)))
                    rows.append(item)
            if source in REPLY_RULES:
                run["notes"].add(REPLY_RULES[source])
            status=" / ".join(sorted(run["notes"])) or "Проверено."
            stats.append((source,len(run["seen"]),len(found),new,status))
            print(source, f"просмотрено {len(run['seen'])}, совпадений {len(found)}, новых {new}.",status,flush=True)
        priority = {"Явная потребность":0,"Запрос исполнителя":1,"Запрос функции":2,"Уточнить статус процедуры":3,"Нужна проверка":4,"Косвенный спрос":5}
        rows.sort(key=lambda r: (priority[r["assessment"]],r["deadline"] or "9999",r["org"]))
        report(folder,now.strftime("%d.%m.%Y %H:%M"),stats,rows)
    return stats


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,default=Path(__file__).resolve().parent/"results")
    cli.add_argument("--every-hours",type=float,help="Повторять проверку, пока программа запущена (минимум 1 час)")
    args=cli.parse_args()
    if args.every_hours is not None and not 1<=args.every_hours<=8760:
        cli.error("--every-hours: от 1 до 8760")
    while True:
        scan(args.out)
        if args.every_hours is None:
            break
        time.sleep(args.every_hours*3600)
