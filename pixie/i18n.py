"""Езиците: какво казва и показва асистентът, на какъв език слуша и с какъв глас говори.

Изходният текст в кода е на български. За всеки друг език pixie/locales/<език>.json съдържа превода на всяко
изречение („Готово!“ → "Done!"). Изреченията с променливи са шаблони с {0}, {1}… („Звукът е {0} процента.“) –
стойностите се вадят от казаното и се слагат на мястото им в превода. Каквото няма превод, остава както е.

Командите на другите езици се разбират от модела за смисъл (pixie/locales/phrases_<език>.json – примери)
и от езиковия модел (той следва указанието да отговаря на избрания език)."""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

log = logging.getLogger("pixie.i18n")

LOCALES = Path(__file__).resolve().parent / "locales"

# код → как се казва езикът (на самия него, на английски и на български), Whisper, гласът (Piper; bg – вграденият)
LANGUAGES: dict[str, dict] = {
    "bg": {"name": "Български", "english": "Bulgarian", "bg_name": "български", "whisper": "bg", "voice": None},
    "en": {"name": "English", "english": "English", "bg_name": "английски", "whisper": "en",
           "voice": "en_US-amy-medium.onnx"},
    "ru": {"name": "Русский", "english": "Russian", "bg_name": "руски", "whisper": "ru",
           "voice": "ru_RU-irina-medium.onnx"},
    "de": {"name": "Deutsch", "english": "German", "bg_name": "немски", "whisper": "de",
           "voice": "de_DE-kerstin-low.onnx"},
    "es": {"name": "Español", "english": "Spanish", "bg_name": "испански", "whisper": "es",
           "voice": "es_AR-daniela-high.onnx"},
}

def wake_words(words: list[str], lang: str | None = None, extra: dict | None = None) -> list[str]:
    """Думите за повикване + как Whisper чува името на избрания език (extra: {"es": ["…"]} – от профила на
    героя, „wake_extra“). Без повторения, редът се пази."""
    out = list(words or [])
    for w in (extra or {}).get(normalize(lang or _current), []):
        if w not in out:
            out.append(w)
    return out


# ---------------------------------------------------------------- името на героя (може да се смени от менюто)

_LATIN = re.compile(r"[A-Za-z]")


def plain_latin(s: str) -> str:
    """Латинските букви без ударения („é“ → „e“, „ü“ → „u“); кирилицата не се пипа („й“ остава „й“)."""
    import unicodedata
    return "".join(unicodedata.normalize("NFD", ch)[0] if ch.isascii() is False and "LATIN" in unicodedata.name(ch, "")
                   else ch for ch in s)


def to_cyrillic(name: str) -> str:
    """„Pixie“ → „Пикси“ (както би го прочел човек на български/руски)."""
    from .discord_ui import spoken_name
    return spoken_name(plain_latin(name), cyrillic=True) or name


def to_latin(name: str) -> str:
    """„Мими“ → „Mimi“."""
    from .text import translit
    return " ".join(w[:1].upper() + w[1:] for w in translit(name).split()) or name


def spoken_names(cfg: dict, lang: str | None = None) -> dict[str, str]:
    """Името → както да го каже гласът на избрания език: българският и руският четат само кирилица,
    английският, немският и испанският – само латиница."""
    name = str(cfg.get("name") or "").strip()
    if not name:
        return {}
    lang = normalize(lang or _current)
    if lang in ("bg", "ru"):
        if _LATIN.search(name):
            said = str(cfg.get("say_name") or "") or to_cyrillic(name)
            return {name: said} if said and said != name else {}
        return {}
    if _CYR.search(name):
        return {name: to_latin(name)}
    return {}


def wake_for_name(name: str) -> list[str]:
    """Думите, на които се отзовава с това име: както е написано, на латиница и на кирилица (Whisper го пише
    с буквите на езика, на който слуша). Първите две се сравняват и приблизително."""
    name = re.sub(r"[^\w\s\-]", " ", name or "")      # емоджи, запетаи и кавички не се чуват – не са част от думите за повикване
    base = re.sub(r"\s+", " ", name).strip().lower()
    base = plain_latin(base).replace("ё", "йо")       # „Zoé“ → „zoe“ (Whisper пише и двете), „Ёжик“ → „йожик“ (както го вижда norm)
    parts = [w for w in base.split(" ") if len(re.sub(r"\W", "", w)) >= 3] or [base]   # „Мис Кити“ → всяка дума
    out: list[str] = []
    for part in parts:
        for w in (part, to_latin(part).lower(), to_cyrillic(part).lower()):
            if w and w not in out:
                out.append(w)
    for w in re.sub(r"\s+", " ", name or "").strip().lower().split(" "):      # и с ударението, както е написано
        if len(re.sub(r"\W", "", w)) >= 3 and w not in out and "ё" not in w:
            out.append(w)
    if len(out) == 1:                       # и двете изписвания съвпадат (напр. само цифри) – пак два основни
        out.append(out[0])
    return out


# части от „Говориш [в канал X в Сървър] с [А и Б].“ – слагат се преди превода на цялото изречение
VOICE = {
    "bg": {"chan": "в канал {0}", "voice": "във войс канал", "server": " в {0}", "and": " и "},
    "en": {"chan": "in the {0} channel", "voice": "in a voice channel", "server": " on {0}", "and": " and "},
    "ru": {"chan": "в канале {0}", "voice": "в голосовом канале", "server": " на сервере {0}", "and": " и "},
    "de": {"chan": "im Kanal {0}", "voice": "in einem Sprachkanal", "server": " auf {0}", "and": " und "},
    "es": {"chan": "en el canal {0}", "voice": "en un canal de voz", "server": " en {0}", "and": " y "},
}

# какво казва, щом смениш езика (на новия език)
SWITCHED = {
    "bg": "Добре, вече говоря на български.",
    "en": "Okay, I'll speak English now.",
    "ru": "Хорошо, теперь я говорю по-русски.",
    "de": "Okay, ab jetzt spreche ich Deutsch.",
    "es": "¡Vale! Ahora hablo español.",
}

TIME = {                                   # колко е часът (на български – „Часът е 14 и 5.“ в assistant.py)
    "en": "It's {time}.",
    "ru": "Сейчас {time}.",
    "de": "Es ist {time} Uhr.",
    "es": "Son las {time}.",
}

WEEKDAYS = {
    "bg": ["понеделник", "вторник", "сряда", "четвъртък", "петък", "събота", "неделя"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "ru": ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"],
    "de": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
    "es": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"],
}
MONTHS = {
    "bg": ["януари", "февруари", "март", "април", "май", "юни", "юли", "август", "септември", "октомври",
           "ноември", "декември"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"],
    "ru": ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
           "ноября", "декабря"],
    "de": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
           "November", "Dezember"],
    "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
           "noviembre", "diciembre"],
}

_current = "bg"
_lock = threading.Lock()
_tables: dict[str, tuple[dict[str, str], list[tuple[re.Pattern, str, int]]]] = {}
_missing: set[str] = set()
_CYR = re.compile(r"[А-Яа-я]")
_SENT = re.compile(r"(?<=[.!?…])\s+")


def normalize(lang: str | None) -> str:
    lang = str(lang or "").lower()[:2]
    return lang if lang in LANGUAGES else "bg"


def set_language(lang: str | None) -> str:
    global _current
    _current = normalize(lang)
    return _current


def current() -> str:
    return _current


def info(lang: str | None = None) -> dict:
    return LANGUAGES[normalize(lang or _current)]


def _table(lang: str):
    """Преводите на езика: точни изречения и шаблони (по-конкретните – първи)."""
    with _lock:
        if lang in _tables:
            return _tables[lang]
        exact: dict[str, str] = {}
        templates: list[tuple[re.Pattern, str, int]] = []
        try:
            data = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("няма преводи за %s (%s)", lang, e)
            data = {}
        for src, dst in data.items():
            if not isinstance(src, str) or not isinstance(dst, str) or not dst:
                continue
            src = src.strip()
            n = len(re.findall(r"\{\d+\}", src))
            if not n:
                exact[src] = dst
                continue
            literal = re.sub(r"\{\d+\}", "", src)
            if len(literal.strip(" .,!?…:–-")) < 3:            # „{0}“ или „{0}.“ – твърде общо, би хванало всичко
                continue
            pattern = re.escape(src)
            for i in range(n):
                pattern = pattern.replace(re.escape("{%d}" % i), "(?P<g%d>.+?)" % i, 1)
            templates.append((re.compile(pattern, re.S), dst, len(literal)))
        templates.sort(key=lambda t: -t[2])
        _tables[lang] = (exact, templates)
        return _tables[lang]


# имена, които стоят вътре в изреченията (стойностите на шаблоните) – както се пишат навсякъде другаде
NAMES = {"ютуб": "YouTube", "гугъл": "Google", "дискорд": "Discord", "брейв": "Brave", "стийм": "Steam",
         "спотифай": "Spotify", "фейсбук": "Facebook", "инстаграм": "Instagram", "туич": "Twitch", "гмейл": "Gmail",
         "уикипедия": "Wikipedia", "нетфликс": "Netflix", "хром": "Chrome", "едж": "Edge", "пикси": "Pixie",
         "youtube": "YouTube", "google": "Google", "discord": "Discord", "facebook": "Facebook",
         "instagram": "Instagram", "twitch": "Twitch", "gmail": "Gmail", "wikipedia": "Wikipedia", "netflix": "Netflix",
         "spotify": "Spotify", "steam": "Steam", "github": "GitHub", "reddit": "Reddit", "tiktok": "TikTok"}


def _value(v: str, lang: str) -> str:
    """Стойност в шаблон: позната дума/израз → преводът ѝ; име (Ютуб) → както се пише; иначе – същата."""
    exact, _ = _table(lang)
    key = v.strip()
    if key in exact:
        return exact[key]
    name = NAMES.get(key.lower())
    if name and not (lang == "ru" and key.lower() == "пикси"):
        return name
    return v


def _one(sentence: str, lang: str, templates_ok: bool = True) -> str | None:
    exact, templates = _table(lang)
    if sentence in exact:
        return exact[sentence]
    if not templates_ok:
        return None
    for rx, dst, _w in templates:
        m = rx.fullmatch(sentence)
        if m:
            values = {f"{i}": _value(v, lang) for i, v in enumerate(m.groups())}
            try:
                return re.sub(r"\{(\d+)\}", lambda k: values.get(k.group(1), k.group(0)), dst)
            except re.error:
                return None
    return None


def tr(text: str, lang: str | None = None) -> str:
    """Текстът на избрания език (изходният е на български). Без превод – остава какъвто е.
    Ред: цялото изречение/текст точно → по изречения (точно, после шаблон) → целият текст като шаблон."""
    lang = normalize(lang or _current)
    if lang == "bg" or not text or not _CYR.search(text):
        return text
    lead = text[:len(text) - len(text.lstrip())]
    tail = text[len(text.rstrip()):]
    core = text.strip()
    hit = _one(core, lang, templates_ok=False)
    if hit is None:
        parts = _SENT.split(core)
        if len(parts) > 1:                   # няколко изречения – всяко поотделно (шаблонът не гълта следващото)
            done = [_one(p, lang) for p in parts]
            if any(d is not None for d in done):
                hit = " ".join(d if d is not None else p for d, p in zip(done, parts))
        if hit is None:
            hit = _one(core, lang)
    if hit is None:
        if core not in _missing:
            _missing.add(core)
            log.debug("без превод (%s): %s", lang, core[:120])
        return text
    return lead + hit + tail


# мерните единици за таймера: (едно, малко/няколко, много) – английският, немският и испанският имат две форми,
# руският – три („1 минута“, „2 минуты“, „5 минут“)
_DURATION = {
    "en": {"s": ("second", "seconds", "seconds"), "m": ("minute", "minutes", "minutes"),
           "h": ("hour", "hours", "hours"), "and": " and "},
    "de": {"s": ("Sekunde", "Sekunden", "Sekunden"), "m": ("Minute", "Minuten", "Minuten"),
           "h": ("Stunde", "Stunden", "Stunden"), "and": " und "},
    "es": {"s": ("segundo", "segundos", "segundos"), "m": ("minuto", "minutos", "minutos"),
           "h": ("hora", "horas", "horas"), "and": " y "},
    "ru": {"s": ("секунда", "секунды", "секунд"), "m": ("минута", "минуты", "минут"),
           "h": ("час", "часа", "часов"), "and": " и "},
}


def _unit(n: int, forms: tuple[str, str, str], lang: str) -> str:
    if lang == "ru":
        few = n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14)
        word = forms[0] if n % 10 == 1 and n % 100 != 11 else forms[1] if few else forms[2]
    else:
        word = forms[0] if n == 1 else forms[1]
    return f"{n} {word}"


def duration_text(seconds: int, lang: str | None = None) -> str | None:
    """„90“ → „1 minute and 30 seconds“ на избрания език; на български (и без таблица) – None (там е по-друг запис)."""
    lang = normalize(lang or _current)
    f = _DURATION.get(lang)
    if f is None:
        return None
    seconds = max(0, int(seconds))
    if seconds < 60:
        return _unit(seconds, f["s"], lang)
    m, sec = divmod(seconds, 60)
    if m < 60:
        return _unit(m, f["m"], lang) + (f["and"] + _unit(sec, f["s"], lang) if sec else "")
    h, m = divmod(m, 60)
    return _unit(h, f["h"], lang) + (f["and"] + _unit(m, f["m"], lang) if m else "")


def date_text(dt: datetime | None = None, lang: str | None = None) -> str:
    """„петък, 19 декември 2026“ – на избрания език."""
    dt = dt or datetime.now()
    lang = normalize(lang or _current)
    wd, mo = WEEKDAYS[lang][dt.weekday()], MONTHS[lang][dt.month - 1]
    if lang == "en":
        return f"{wd}, {mo} {dt.day}, {dt.year}"
    if lang == "de":
        return f"{wd}, {dt.day}. {mo} {dt.year}"
    if lang == "es":
        return f"{wd}, {dt.day} de {mo} de {dt.year}"
    return f"{wd}, {dt.day} {mo} {dt.year}"


def prompt(text: str, lang: str | None = None) -> str:
    """Указание към езиковия модел (написано на български): на друг език – кажи му на кой да отговаря."""
    lang = normalize(lang or _current)
    if lang == "bg":
        return text
    i = LANGUAGES[lang]
    text = text.replace("разговорен български", f"разговорен {i['bg_name']}").replace("на български", f"на {i['bg_name']}")
    return text + f"\nIMPORTANT: the user speaks {i['english']}. Answer ONLY in {i['english']}, never in Bulgarian."
