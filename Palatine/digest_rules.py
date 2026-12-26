"""Правила короткой Telegram-сводки. Только локальные регулярные выражения, без платных API."""
import hashlib
import html
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from dataclasses import dataclass

import monitor as m

MAX_CARDS = 5
MAX_INDIRECT = 1
MAX_MARKET = 1
MAX_FL_CHECKS = 5
MAX_MESSAGE_UNITS = 3500  # Telegram допускает 4096; оставляем запас.
PRECISE_MAX_AGE = timedelta(hours=24)
FIRST_MAX_AGE = timedelta(hours=6)
DATE_MAX_DAYS = 1  # Если времени нет, только сегодня и вчера по МСК.
WINDOW_SECONDS = 6 * 3600
UNKNOWN_GRACE = timedelta(minutes=12)  # Предельное время рабочего workflow при обрыве.

SOURCE_CODES = {
    m.PROJECTS: "fl", m.FREELANCE: "freelance_ru", m.TENDERS: "tender",
    m.WORKSPACE: "workspace", m.JOBS: "habr", m.ISSUES: "github",
    m.HUNT: "hunt", m.INTERNATIONAL: "international",
}
PRIORITY = {
    m.PROJECTS: 100, m.TENDERS: 90, m.FREELANCE: 80, m.WORKSPACE: 80,
    m.JOBS: 55, m.ISSUES: 50, m.HUNT: 35, m.INTERNATIONAL: 35,
}

# Упоминание AI, модели или звонка само по себе не подходит.
SPEECH_TASK = re.compile(
    r"speech[ -]to[ -]text|speech (?:recognition|analytics|synthesis)|voice (?:transcription|recognition)"
    r"|audio transcription|call (?:transcription|analytics)|(?:text[ -]to[ -]speech|\bTTS\b)"
    r"|синтез\w* речи|распознаван\w* голоса|\b(?:ASR|STT|Whisper|Deepgram)\b", re.I
)
WORK_CONTEXT = re.compile(
    r"реч[ьи]|речев|звон|аудио|голос|телефони|запис|интервью|разговор|CRM\b"
    r"|\b(?:speech|voice|audio|call|calls|conversation|recordings?|streaming|telephony)\b", re.I
)
TECH = re.compile(
    r"автомат|интегр|внедр|подключ|разработ|настро|бот\b|движок|модел"
    r"|\b(?:API|SDK|integration|integrate|implement|implementation|develop|development|build|backend|pipeline|streaming|real.time|provider|alternative)\b", re.I
)
REQUEST = re.compile(
    r"нужн|требу|необходим|ищ[еу]|хотим|заказ|разработ|созда|интегр|внедр|подключ|автоматиз|сделат"
    r"|\b(?:need|needed|require|required|looking for|want|seeking|build|develop|implement|integration|integrate|automate|request|alternative|replace|support)\b", re.I
)
SELLER = re.compile(
    r"\bпредлага(?:ю|ем)\s+(?:свои\s+)?услуг|\b(?:готов|готовы)\s+(?:разработать|настроить|внедрить)\s+для\s+вас"
    r"|\b(?:выполню|разработаю|настрою|внедрю)\s+(?:для\s+вас|под\s+ключ)"
    r"|\b(?:мы|я)\s+(?:предоставляем|предоставляю|оказываем|оказываю)\s+услуг"
    r"|\b(?:i|we)\s+(?:offer|provide)\s+(?:our\s+|my\s+)?(?:services?|transcription)"
    r"|\b(?:hire me|my services|our services)\b", re.I
)
CLOSED = re.compile(r"заказ закрыт|проект закрыт|в архиве|исполнитель выбран|при[её]м откликов заверш[её]н|\bproject closed\b|\bbidding closed\b", re.I)
ONE_OFF = re.compile(r"одн[оу] (?:интервью|запись)|один (?:файл|звонок)|разов\w* (?:работ|задач|расшифров)|single (?:file|recording)|one.off transcription", re.I)
TITLE_MARK = re.compile(r"\s+\((?:Бюджет:[^()]*,\s*)?для всех\)\s*$|\s+\(Бюджет:[^()]*\)\s*$", re.I)


def clean(text):
    return " ".join(html.unescape(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(text or ""))).split())


def speech_fit(text):
    return bool((m.SPEECH.search(text) or m.VOICE_TASK.search(text) or m.TO_TEXT.search(text)
                 or m.DIRECT_SPEECH.search(text) or SPEECH_TASK.search(text))
                and WORK_CONTEXT.search(text))


def technical(text):
    return bool(TECH.search(text) or m.DIRECT_TECH.search(text))


def relevant(row):
    title = clean(row.get("title"))
    evidence = clean(row.get("evidence"))
    text = title + " " + evidence
    if (not isinstance(row.get("title"), str) or not isinstance(row.get("evidence"), str)
            or not title or not evidence or not speech_fit(text) or CLOSED.search(text)
            or m.MANUAL.search(text) or m.COPY_AUDIO.search(text)
            or m.DIRECT_MANUAL.search(text) or ONE_OFF.search(text)
            or SELLER.search(title) or SELLER.search(evidence)):
        return False
    return True


def safe_date(raw):
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return None


def fresh_publication(raw, now):
    stamp = safe_date(raw)
    if not stamp:
        return False
    if stamp.tzinfo is None:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw)
                    and 0 <= (now.astimezone(m.MSK).date() - stamp.date()).days <= DATE_MAX_DAYS)
    return timedelta(0) <= now - stamp <= PRECISE_MAX_AGE


def first_seen_recent(raw, now):
    stamp = safe_date(raw)
    return bool(stamp and stamp.tzinfo is not None and timedelta(0) <= now-stamp <= FIRST_MAX_AGE)


def deadline_current(raw, now):
    stamp = safe_date(raw)
    if not stamp:
        return False
    if stamp.tzinfo is not None:
        return stamp > now
    # Без времени/часового пояса сегодняшний срок нельзя уверенно считать открытым.
    return stamp.date() > now.astimezone(m.MSK).date()


def source_url(row):
    source, raw = row.get("source"), row.get("url")
    if not isinstance(raw, str) or len(raw) > 400 or any(ord(c) < 33 for c in raw):
        return None
    try:
        url = urlsplit(raw)
        host = url.netloc
    except ValueError:
        return None
    if url.scheme != "https" or not host or url.fragment:
        return None
    hosts_paths = {
        m.PROJECTS: ({"www.fl.ru"}, r"/projects/[0-9]{1,12}/"),
        m.FREELANCE: ({"freelance.ru"}, r"/task/view/[0-9]+/?"),
        m.TENDERS: ({"sprosradar.ru"}, r"/zakupki/[^/]+/[0-9]+/?"),
        m.WORKSPACE: ({"workspace.ru"}, r"/tenders/[\w-]+-[0-9]+/?"),
        m.JOBS: ({"career.habr.com"}, r"/vacancies/[0-9]+/?"),
        m.ISSUES: ({"github.com"}, r"/(?:chatwoot/chatwoot|zammad/zammad|RocketChat/Rocket.Chat)/issues/[0-9]+/?"),
        m.HUNT: ({"freelancehunt.com"}, r"/project/[^/]+/[0-9]+\.html"),
        m.INTERNATIONAL: ({"www.freelancer.com"}, r"/projects/[\w-]+/[\w-]+/?"),
    }
    if source not in hosts_paths:
        return None
    if source == m.TENDERS and host == "zakupki.gov.ru":
        # Если агрегатор вернул официальный путь ЕИС, номер должен совпасть с номером закупки.
        if (re.fullmatch(r"/epz/order/notice/[a-zA-Z0-9]+/view/common-info\.html", url.path)
                and url.query == "regNumber=" + str(row.get("key", ""))
                and re.fullmatch(r"[0-9]+", str(row.get("key", "")))):
            return raw
        return None
    hosts, path = hosts_paths[source]
    if host not in hosts or not re.fullmatch(path, url.path, re.I):
        return None
    # Ссылки сборщика уже канонизированы; исключаем произвольные параметры/переадресации.
    if url.query:
        return None
    return raw


def hash_key(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def tokens(value):
    return " ".join(re.findall(r"\w+", value.casefold().replace("ё", "е")))


def identity(row):
    code = SOURCE_CODES[row["source"]]
    return code + ":" + hash_key(str(row["key"]))


def fingerprints(row):
    # URL всегда уникален. Другое объявление считаем репостом только при совпадении
    # достаточно длинных названия и выдержки. Не сливаем разные закупочные процедуры.
    aliases = {"url:" + hash_key(row["url"])}
    title = tokens(TITLE_MARK.sub("", clean(row["title"])))
    evidence = tokens(clean(row["evidence"]))
    org = tokens(clean(row.get("org")))
    if (row["source"] != m.TENDERS and len(title) >= 30 and len(title.split()) >= 5
            and len(evidence) >= 50 and len(evidence.split()) >= 7):
        aliases.add("publication:" + hash_key(title + "|" + evidence))
    if (row["source"] != m.TENDERS and org and org != tokens("Организация не указана")
            and len(title) >= 30 and len(title.split()) >= 5):
        aliases.add("orgtitle:" + hash_key(org + "|" + title))
    return aliases

def prior_delivery(state):
    members, aliases = set(), set()
    for key, entry in state.items():
        if key.startswith("digest-v1-"):
            if not isinstance(entry, dict):
                raise ValueError("Повреждена история сводок")
            for field, target in (("members", members), ("aliases", aliases)):
                values = entry.get(field)
                if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                    raise ValueError("Повреждена история сводок")
                target.update(values)
    return members, aliases


def cooldown(state, now):
    for key, entry in state.items():
        if key.startswith("digest-v1-"):
            stamp = safe_date(entry.get("reserved_at")) if isinstance(entry, dict) else None
            if stamp is None or stamp.tzinfo is None:
                raise ValueError("Повреждён интервал отправки сводки")
            finished = safe_date(entry.get("finished_at"))
            if finished is not None:
                if finished.tzinfo is None or finished < stamp:
                    raise ValueError("Повреждено время результата сводки")
                stamp = finished
            elif entry.get("status") == "unknown":
                stamp += UNKNOWN_GRACE
            if now - stamp < timedelta(seconds=WINDOW_SECONDS):
                return True
    return False

def slot_id(now):
    return "digest-v1-" + str(int(now.timestamp()) // WINDOW_SECONDS)


@dataclass
class Pick:
    row: dict
    member: str
    aliases: set
    group: str
    score: int
    reason: str
    access: str


def classify(row, now):
    if (not isinstance(row, dict) or row.get("new") is not True
            or row.get("source") not in SOURCE_CODES or not isinstance(row.get("key"), str)
            or not row["key"] or not source_url(row)
            or not fresh_publication(row.get("published"), now)
            or not first_seen_recent(row.get("first"), now) or not relevant(row)):
        return None
    source = row["source"]
    title = clean(row["title"])
    text = title + " " + clean(row["evidence"])
    grade = row.get("assessment")
    score, group = PRIORITY[source], "direct"
    access = "Проверить условия участия; бесплатность не подтверждена."
    if source == m.TENDERS:
        if (grade != "Явная потребность" or not deadline_current(row.get("deadline"), now)
                or row.get("org") in (None, "", "Организация не указана")):
            return None
        reason = "Открытая закупка речевого решения"
        access = "Есть срок подачи; проверить ТЗ и условия участия."
    elif source == m.JOBS:
        if grade != "Косвенный спрос" or not technical(text) or not m.ACTION.search(clean(row["evidence"])):
            return None
        group, reason = "indirect", "Команда разрабатывает речевое решение"
        access = "Вакансия; потребность в стороннем API и бюджет не подтверждены."
    elif source == m.ISSUES:
        if (grade != "Запрос функции" or not m.PROVIDER.search(text)
                or not m.ISSUE_DEMAND.search(text) or not technical(text)):
            return None
        group, reason = "indirect", "Запрос на речевую интеграцию или поставщика"
        access = "Запрос функции, не заказ; покупатель и бюджет не подтверждены."
    else:
        if (grade not in ("Запрос исполнителя", "Нужна проверка") or not technical(text)
                or not REQUEST.search(text)):
            return None
        if source == m.WORKSPACE:
            if not deadline_current(row.get("deadline"), now):
                return None
            reason = "Тендер на речевую автоматизацию"
            access = "Самостоятельный отклик требует PRO; бесплатно только по приглашению."
        elif source == m.FREELANCE:
            reason = "Заказ на автоматизацию обработки речи"
            access = "Для отклика нужен пакет или премиум."
        elif source == m.PROJECTS:
            # Состояние и метку стоимости проверяет fl_access на самой карточке.
            reason = "Заказ на автоматизацию обработки речи"
        elif source == m.INTERNATIONAL:
            if row.get("deadline") and not deadline_current(row.get("deadline"), now):
                return None
            group, reason = "market", "Рыночный сигнал: запрос речевой технологии"
            access = "Freelancer.com ограничивает работу из РФ; не предлагать отклик."
        else:
            group, reason = "market", "Рыночный сигнал: заказ на речевую автоматизацию"
            access = "Freelancehunt объявлял об ограничении работы из РФ; не предлагать отклик."
    return Pick(row, identity(row), fingerprints(row), group, score, reason, access)


def choose(candidates, state, now, fl_access):
    seen_members, seen_aliases = prior_delivery(state)
    ranked = []
    for row in candidates:
        item = classify(row, now)
        if item is None:
            continue
        if item.row["source"] == m.PROJECTS:
            legacy = "fl-" + item.row["url"].split("/")[-2]
            if legacy in state:
                continue
        if item.member in seen_members or item.aliases & seen_aliases:
            continue
        ranked.append(item)

    # Сначала проверяем максимум несколько FL.ru; при ошибке заказа не отправляем.
    ranked.sort(key=lambda i: (-i.score, -publication_order(i.row["published"]), i.member))
    checked = []
    fl_checks = 0
    checked_members = set()
    for item in ranked:
        if item.member in checked_members:
            continue
        checked_members.add(item.member)
        if item.row["source"] == m.PROJECTS:
            if fl_checks >= MAX_FL_CHECKS:
                continue
            fl_checks += 1
            status = fl_access(item.row["url"], item.row["title"])
            if status == "free":
                item.access = "FL.ru: бесплатный отклик («для всех»)."
            elif status == "unconfirmed":
                item.score = 80
                item.access = "FL.ru: бесплатность не подтверждена; проверить тариф."
            else:
                continue
        checked.append(item)

    # При равном приоритете выбираем свежие публикации.
    checked.sort(key=lambda i: (-i.score, -publication_order(i.row["published"]), i.member))
    selected = []
    counts = {"indirect": 0, "market": 0}
    for item in checked:
        if len(selected) >= MAX_CARDS:
            break
        if item.member in seen_members or item.aliases & seen_aliases:
            continue
        if item.group == "indirect" and counts["indirect"] >= MAX_INDIRECT:
            continue
        if item.group == "market" and counts["market"] >= MAX_MARKET:
            continue
        selected.append(item)
        seen_members.add(item.member)
        seen_aliases.update(item.aliases)
        if item.group in counts:
            counts[item.group] += 1
    return selected


def publication_order(raw):
    stamp = safe_date(raw)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=m.MSK)
    return stamp.timestamp()


def clip(text, limit):
    value = clean(text)
    # Не переносим личные контакты и дополнительные ссылки из описания в Telegram.
    value = re.sub(r"https?://\S+|\b(?:t\.me|telegram\.me)/\S+|\b[^\s@]+@[^\s@]+\.[^\s@]+|(?<!\w)@[\w_]+", "[скрыто]", value)
    value = re.sub(r"(?<!\w)(?:\+?\d[ ()-]*){10,15}(?!\w)", "[скрыто]", value)
    return value if len(value) <= limit else value[:limit-1].rstrip() + "…"


def message_units(text):
    return len(text.encode("utf-16-le")) // 2


def build_digest(items, now):
    header = "Palatine Speech · Новые сигналы · " + now.astimezone(m.MSK).strftime("%d.%m %H:%M МСК")
    footer = "\n\nОстальные совпадения: https://palatine-search.web.app/"
    blocks, included = [], []
    for item in items[:MAX_CARDS]:
        row = item.row
        label = "Прямой спрос" if item.group == "direct" else ("Косвенный спрос" if item.group == "indirect" else "Рыночный сигнал")
        details = []
        if row.get("org") and row["org"] != "Организация не указана":
            details.append("Организация: " + clip(row["org"], 80))
        if row.get("deadline") and row["source"] in (m.TENDERS, m.WORKSPACE):
            deadline = safe_date(row["deadline"])
            if deadline and deadline.tzinfo is not None:
                details.append("Срок подачи: " + deadline.astimezone(m.MSK).strftime("%d.%m.%Y %H:%M МСК"))
            elif deadline:
                details.append("Срок подачи: " + deadline.strftime("%d.%m.%Y") + " (время не указано)")
        block = "\n".join([
            f"{len(included)+1}. {label} · {row['source']}",
            clip(row["title"], 125),
            *details,
            item.reason + ": " + clip(row["evidence"], 160),
            item.access,
            row["url"],
        ])
        candidate = header + "\n\n" + "\n\n".join([*blocks, block]) + footer
        if message_units(candidate) > MAX_MESSAGE_UNITS:
            continue
        blocks.append(block)
        included.append(item)
    return (header + "\n\n" + "\n\n".join(blocks) + footer, included) if included else ("", [])
