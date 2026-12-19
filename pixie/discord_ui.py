"""Discord: в кой гласов канал си и кой е вътре – само ЧЕТЕ прозореца (достъпността на Windows, както екранен четец).

Без ботове, без токени, нищо не се пише и не се праща."""

from __future__ import annotations

import logging
import re

log = logging.getLogger("pixie.discord")

VOICE_MARK = " (voice channel)"


# след хората Discord изрежда и какво правят: „…, Active activities in Лоби channel: Rocket League, Spotify“
_ACTIVITIES = re.compile(r",?\s*active activit(?:y|ies)\b.*$", re.I | re.S)
# статуси и дейности, които стоят като отделен елемент в списъка (не са хора)
_NOT_PEOPLE = re.compile(r"^(?:private channel|locked|limited|user limit|\d+ users?|full|unread|mentions?|"
                         r".*\(locked\)|.*users? in voice.*|playing\b.*|listening to\b.*|watching\b.*|"
                         r"streaming\b.*|competing in\b.*|live|go live|muted|deafened|server muted|server deafened|"
                         r"camera on|video|screen ?share|speaking)$", re.I)


def parse_voice_item(name: str) -> tuple[str, list[str]]:
    """'Лоби (voice channel), Alex, Sam, Active activities in Лоби channel: Spotify, Private Channel (locked)'
    → ('Лоби', ['Alex', 'Sam']) – без дейностите (игри, музика) и без статусите."""
    if VOICE_MARK not in name:
        return "", []
    chan, rest = name.split(VOICE_MARK, 1)
    rest = _ACTIVITIES.sub("", rest)
    parts = [p.strip() for p in rest.split(",") if p.strip()]
    members = [p for p in parts if not _NOT_PEOPLE.match(p)]
    return chan.strip(), members


# ---------------------------------------------------------------- как да се изговори името

# чести английски имена, които не следват правилата
_COMMON = {"michael": "Майкъл", "steve": "Стийв", "ryan": "Райън", "peter": "Питър", "luke": "Люк", "james": "Джеймс",
           "john": "Джон", "david": "Дейвид", "sarah": "Сара", "emily": "Емили", "chloe": "Клоуи", "zoe": "Зоуи",
           "george": "Джордж", "jack": "Джак", "noah": "Ноа", "liam": "Лиам", "olivia": "Оливия", "ethan": "Итън",
           "nathan": "Нейтън", "jason": "Джейсън", "kevin": "Кевин", "brian": "Брайън", "simon": "Саймън",
           "matthew": "Матю", "andrew": "Андрю", "lily": "Лили", "lucy": "Луси", "grace": "Грейс", "adam": "Адам"}
_LAT = [("igh", "ай"), ("chr", "кр"), ("sch", "ш"), ("tch", "ч"), ("ei", "ей"), ("ai", "ай"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"), ("ph", "ф"), ("th", "т"),
        ("ck", "к"), ("ts", "ц"), ("tz", "ц"), ("qu", "кв"), ("oo", "у"), ("ee", "и"), ("ea", "и"), ("ya", "я"),
        ("yu", "ю"), ("ja", "я"), ("ju", "ю"), ("yo", "йо"), ("ay", "ей"), ("ey", "ей"), ("oy", "ой")]
_ONE = {"a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к",
        "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
        "w": "у", "x": "кс", "y": "и", "z": "з"}


def _cyr_word(w: str) -> str:
    """Една дума на латиница → както би я прочел човек на български („Alex“ → „Алекс“, „Mike“ → „Мик“)."""
    low = w.lower()
    if low in _COMMON:
        return _COMMON[low] if w[:1].isupper() else _COMMON[low].lower()
    magic = re.fullmatch(r"(.*?)([aiyou])([b-df-hj-np-tv-z])e", low)
    if len(low) > 3 and low.endswith("ie"):                                   # Charlie → Чарли
        low = low[:-1]
    elif magic and len(low) >= 4:                                            # нямо „e“: Game → Гейм, Mike → Майк
        low = magic.group(1) + {"a": "ei", "i": "ai", "y": "ai", "o": "ou", "u": "u"}[magic.group(2)] + magic.group(3)
    elif len(low) > 3 and low.endswith("e") and low[-2] not in "aeiouy":
        low = low[:-1]
    out, i = [], 0
    while i < len(low):
        for a, b in _LAT:
            if low.startswith(a, i):
                out.append(b)
                i += len(a)
                break
        else:
            ch = low[i]
            if ch == "c" and low[i + 1:i + 2] in ("e", "i", "y"):
                out.append("с")
            elif ch == "y" and i == 0:
                out.append("й")
            else:
                out.append(_ONE.get(ch, ch))
            i += 1
    s = "".join(out)
    return s[:1].upper() + s[1:] if w[:1].isupper() else s


def spoken_name(name: str, cyrillic: bool = True) -> str:
    """Името от Discord така, че гласът да го каже нормално: без емоджита, украшения, „_“ и цифри накрая,
    „DarkWolf“ → „Dark Wolf“; с cyrillic=True латиницата се изписва на кирилица (българският глас чете само нея)."""
    s = re.sub(r"[^\w\s'.-]", " ", name or "")                        # емоджита и украшения
    s = re.sub(r"[_.]+", " ", s)
    s = re.sub(r"(?<=[a-zа-я])(?=[A-ZА-Я])", " ", s)                    # DarkWolf → Dark Wolf
    s = re.sub(r"(?<=\D)\d+\b", "", s)                                  # Sam99 → Sam
    s = re.sub(r"\s+", " ", s).strip(" -'")
    words = [w for w in s.split(" ") if not re.fullmatch(r"[xX]{1,3}", w)]   # геймърските „xX … Xx“
    s = " ".join(words) if words else s
    if cyrillic:
        s = re.sub(r"[A-Za-z]+", lambda m: _cyr_word(m.group(0)), s)
    return s


_SERVER_NOISE = re.compile(r"^(?:unread messages|\d+ unread messages?|\d+ mentions?)\s*,\s*", re.I)


def voice_status(names: list[str], me: str = "") -> dict:
    """Чиста логика върху имената от дървото на Discord (за тестове без Discord).
    Ако два канала се казват еднакво, взема този, в който си ти (me), иначе най-пълния."""
    out = {"connected": False, "server": "", "channel": "", "members": []}
    for n in names:
        m = re.match(r"^In voice \((.+)\)$", n)
        if m:
            out["channel"] = m.group(1)
            out["connected"] = True
        if n.startswith("Voice Details Voice Connected") or n == "Voice Connected":
            out["connected"] = True
        if n.endswith("Voice call active"):
            base = n[:-len("Voice call active")].rstrip().rstrip(",").strip()
            prev = None
            while prev != base:                      # „Unread messages, 2 mentions, Сървър“ → „Сървър“
                prev, base = base, _SERVER_NOISE.sub("", base)
            if base and "," in n:
                out["server"] = base
    if out["channel"]:
        same = []
        for n in names:
            chan, members = parse_voice_item(n)
            if chan and chan == out["channel"]:
                same.append(members)
        if same:
            mine = [m for m in same if me and any(x.lower() == me.lower() for x in m)]
            out["members"] = (mine or sorted(same, key=lambda m: not m))[0]
    return out


def read_names(max_elements: int = 8000, timeout: float = 3.0) -> list[str]:
    """Имената на всички елементи в прозореца на Discord (само четене)."""
    import time

    import uiautomation as auto

    from . import pc
    wins = pc.app_windows("discord")
    if not wins:
        return []
    names: list[str] = []
    t0 = time.monotonic()
    for hwnd, _, _ in wins:
        try:
            root = auto.ControlFromHandle(hwnd)
        except Exception:
            continue
        stack = [(root, 0)]
        while stack and len(names) < max_elements and time.monotonic() - t0 < timeout:
            c, d = stack.pop()
            try:
                kids = c.GetChildren()
            except Exception:
                continue
            for k in kids:
                try:
                    nm = k.Name or ""
                except Exception:
                    nm = ""
                if nm:
                    names.append(nm)
                if d < 45:
                    stack.append((k, d + 1))
    return names


def current_voice(me: str = "") -> dict:
    try:
        st = voice_status(read_names(), me)
    except Exception:
        log.exception("discord ui")
        return {"connected": False, "server": "", "channel": "", "members": [], "error": True}
    if me:
        st["members"] = [m for m in st["members"] if m.lower() != me.lower()]
    return st
