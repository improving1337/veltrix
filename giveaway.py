"""Read explicit Telegram giveaway instructions and deadlines."""
import re
from datetime import datetime, timedelta, timezone

MOSCOW = timezone(timedelta(hours=3))
GIVEAWAY = re.compile(r"\b(?:розыгрыш\w*|giveaway|разыгра\w*|конкурс\w*)\b", re.I)
JOIN = re.compile(r"\b(?:подписат\w*|подпиш\w*|подписывай\w*|вступ\w*)\b", re.I)
PRESS = re.compile(r"\b(?:наж\w*|жм\w*|клик\w*)\b[^\n]{0,60}?(?:\n[ \t]*)?\bкноп\w*", re.I)
DEADLINE = re.compile(r"\b(?:итог\w*|заверш\w*|оконч\w*|результат\w*|до)\b", re.I)
DATE = re.compile(
    r"(?<!\d)(\d{1,2})[./](\d{1,2})(?!\d)(?:[./](\d{4}|\d{2})(?![\d:]))?"
    r"(?:[./]?[ \t]*(?:в[ \t]*)?(\d{1,2}):(\d{2}))?(?![\d:]|[./]\d)", re.I
)
GIVEAWAY_MAX_SCHEDULE_SECONDS = 24 * 60 * 60
RELATIVE = re.compile(r"\bчерез\s+(\d{1,3})\s*(день|дня|дней|сутки|суток|час\w*|минут\w*)\b", re.I)
CHANNEL = re.compile(r"(?<![\w./])(?:https?://)?(?:t\.me|telegram\.me)/(?:\+[-_\w]+|joinchat/[-_\w]+|[A-Za-z][A-Za-z0-9_]{3,})(?![\w/])|(?<![\w@])@[A-Za-z][A-Za-z0-9_]{3,}", re.I)
POST = re.compile(r'(?<![\w./])(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,})/(\d+)(?![\w/])', re.I)
PARTICIPATE = r'\b(?:поучаств\w*|участв(?:овать|уй\w*)|прин(?:ять|ими\w*)\s+участие)\b'
BOT_START = r'\b(?:запуст\w*|старт\w*|откр\w*|перей\w*)\b[^\n,.]{0,40}\bбот\w*'
CONDITION = re.compile(rf'(?P<bot>{BOT_START})|(?P<join>{JOIN.pattern})|(?P<entry>{PARTICIPATE})|(?:{PRESS.pattern}|{DEADLINE.pattern})', re.I)

BOT_LINK = re.compile(r'(?:https?://)?(?:t\.me|telegram\.me)/[A-Za-z0-9_]+\?(?:[^\s()<>]*&)?(?:start|startapp|startgroup|startchannel)(?:=[^\s()<>]*)?(?=$|[\s()<>])', re.I)
NAMED_INVITE = re.compile(r'(@[A-Za-z][A-Za-z0-9_]{3,})[ \t]*\(\s*((?:https?://)?(?:t\.me|telegram\.me)/(?:\+|joinchat/)[-\w]+)\s*\)', re.I)


def telegram_link(link):
    return link if link.lower().startswith(("@", "http")) else "https://" + link


def relative_offset(match):
    value, units = match.groups()
    units = units.lower()
    unit = "hours" if units.startswith("час") else "minutes" if units.startswith("минут") else "days"
    return timedelta(**{unit: int(value)})


def giveaway_deadline(text, published):
    local = published.astimezone(MOSCOW)
    lines = text.splitlines()
    for index, line in enumerate(lines):
        marker = DEADLINE.search(line)
        if not marker:
            continue
        clause = line[marker.end():]
        if index + 1 < len(lines) and not clause.strip(" :—-"):
            clause = lines[index + 1]
        if match := RELATIVE.search(clause):
            return local + relative_offset(match)
        if match := DATE.search(clause):
            day, month, year, hour, minute = match.groups()
            year = local.year if year is None else int(year) + (2000 if len(year) == 2 else 0)
            try:
                return datetime(year, int(month), int(day), int(hour or 0), int(minute or 0), tzinfo=MOSCOW)
            except ValueError:
                return None
    # A relative time can stand alone, e.g. “через 3 дня”.
    for line in lines:
        if match := RELATIVE.fullmatch(line.strip(" .!🎁🏆")):
            return local + relative_offset(match)
    return None


def giveaway_schedule_deadline(deadline, now, dependencies=()):
    return min(deadline, now + GIVEAWAY_MAX_SCHEDULE_SECONDS, *(entry["deadline"] for entry in dependencies))


def select_button(buttons, heart):
    candidates = [button for button in buttons if not heart or "❤" in button.text]
    return candidates[0] if len(candidates) == 1 else None


def read_giveaway(text, published, buttons, *, fallback_deadline=None):
    text = text.translate({0x200b: None, 0x2060: None, 0xfeff: None})
    press = PRESS.search(text)
    if not buttons and not (GIVEAWAY.search(text) and press):
        return None
    deadline = giveaway_deadline(text, published) or fallback_deadline
    timing = {"deadline": deadline.isoformat()} if deadline else {}
    heart = bool(press and "❤" in text[press.end():].split("\n", 1)[0])
    if select_button(buttons, heart) is None:
        return {"status":"skipped", "note":"Не удалось однозначно определить кнопку" + (" ❤️" if heart else ""), **timing}
    skipped = ["Запуск бота"] if BOT_LINK.search(text) or re.search(BOT_START, text, re.I) else []
    text = BOT_LINK.sub('', text)
    channels, related, aliases = [], [], {}
    conditions = list(CONDITION.finditer(text))
    boundaries = [condition.start() for condition in conditions[1:]] + [len(text)]
    for condition, end in zip(conditions, boundaries):
        clause = text[condition.end():end]
        if condition.lastgroup == 'join':
            # Bare links can continue on the next line. New instructions cannot.
            lines = clause.split('\n')
            parts = lines[:1]
            for line in lines[1:]:
                if not line.strip():
                    continue
                if not CHANNEL.match(line.strip()):
                    break
                parts.append(line)
            clause = '\n'.join(parts)
            for named in NAMED_INVITE.finditer(clause):
                username, invite = named.groups()
                aliases[username[1:].lower()] = telegram_link(invite)
            clause = NAMED_INVITE.sub(lambda match: match[2], clause)
            channels.extend(telegram_link(link) for link in CHANNEL.findall(POST.sub('', clause)))
        elif condition.lastgroup == 'entry':
            related.extend(f'https://t.me/{channel.lower()}/{int(mid)}' for channel, mid in POST.findall(clause))
    if JOIN.search(text) and not channels:
        return {"status":"skipped", "note":"В условиях подписки нет ссылок на каналы", **timing}
    if deadline is None:
        return {"status":"skipped", "note":"Не удалось определить срок"}
    return {"status":"pending", "channels":list(dict.fromkeys(channels)), "skipped_conditions":skipped,
            **({"invite_aliases": aliases} if aliases else {}),
            "related":list(dict.fromkeys(related)), "deadline":deadline.isoformat(), "heart":heart}
