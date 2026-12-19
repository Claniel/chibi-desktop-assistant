"""„Цъкни на …“: намира бутон, връзка, таб или точка от меню по име в активния прозорец (UI Automation)
и го натиска – първо без мишка (Invoke), а ако елементът не го позволява, с клик в средата му.

Нищо тук не се вика от тестовете върху истински прозорци: scan и press получават подменени обекти."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from rapidfuzz import fuzz

from .text import norm

log = logging.getLogger("pixie.ui_click")

KINDS = frozenset({"ButtonControl", "MenuItemControl", "HyperlinkControl", "TabItemControl", "ListItemControl",
                   "CheckBoxControl", "RadioButtonControl", "TreeItemControl", "SplitButtonControl",
                   "ComboBoxControl"})
GOOD = 82                # колко трябва да прилича казаното на името, за да се натисне
# дума на български → как обикновено пише на бутона на английски
WORDS = {
    "запази": "save", "запис": "save", "отказ": "cancel", "откажи": "cancel", "затвори": "close",
    "настройки": "settings", "настройките": "settings", "напред": "next", "следващ": "next", "назад": "back",
    "да": "yes", "не": "no", "добре": "ok", "окей": "ok", "търсене": "search", "търси": "search",
    "изпрати": "send", "изтрий": "delete", "приеми": "accept", "приемам": "accept", "вход": "sign in",
    "влез": "log in", "изход": "sign out", "отвори": "open", "копирай": "copy", "сподели": "share",
    "пусни": "play", "пауза": "pause", "помощ": "help", "файл": "file", "редактиране": "edit", "изглед": "view",
    "готово": "done", "продължи": "continue", "приложи": "apply", "изтегли": "download", "свали": "download",
    "качи": "upload", "нов": "new", "ново": "new", "добави": "add", "премахни": "remove", "обнови": "refresh",
    "инсталирай": "install", "история": "history", "изтегляния": "downloads", "профил": "profile",
}
# бутони, които не се натискат, преди да кажеш „да“ (части от името, без значение малки/главни букви)
RISKY = ("изтри", "delete", "remove", "премахн", "изпрат", "send", "купи", "buy", "плат", "pay", "поръч",
         "order", "purchase", "format", "форматир", "uninstall", "деинсталир", "sign out", "log out", "изход",
         "shut", "изключ", "restart", "рестарт", "reset", "нулир", "submit", "confirm", "потвърд", "post",
         "публикув", "transfer", "превод", "unsubscribe", "block", "блокир", "ban", "kick", "leave", "напусн")
PATTERNS = (("GetInvokePattern", "Invoke"), ("GetTogglePattern", "Toggle"),
            ("GetSelectionItemPattern", "Select"), ("GetExpandCollapsePattern", "Expand"))


@dataclass
class Item:
    name: str
    kind: str
    rect: tuple[int, int, int, int]      # ляво, горе, дясно, долу – в пиксели на екрана
    el: object = None


def scan(max_items: int = 600, timeout: float = 2.0, auto=None, clock=time.monotonic) -> list[Item]:
    """Нещата, които могат да се натиснат в активния прозорец (само четене; спира при много елементи/бавно)."""
    if auto is None:
        import uiautomation as auto
    try:
        root = auto.GetForegroundControl()
    except Exception:
        log.exception("няма активен прозорец")
        return []
    out: list[Item] = []
    t0, stack = clock(), [(root, 0)]
    while stack and len(out) < max_items and clock() - t0 < timeout:
        c, depth = stack.pop()
        try:
            kids = c.GetChildren()
        except Exception:
            continue
        for k in kids:
            try:
                name = (k.Name or "").split(chr(9))[0].strip()       # „Save<таб>Ctrl+S“ → „Save“
                if k.ControlTypeName in KINDS and name and len(name) <= 80 and k.IsEnabled and not k.IsOffscreen:
                    r = k.BoundingRectangle
                    if r.right - r.left > 2 and r.bottom - r.top > 2:
                        out.append(Item(name, k.ControlTypeName, (r.left, r.top, r.right, r.bottom), k))
                        if len(out) >= max_items:
                            return out
            except Exception:
                pass
            if depth < 40:
                stack.append((k, depth + 1))
    return out


def spoken_forms(spoken: str) -> list[str]:
    """Казаното, както е, и с преведени на английски познати думи („настройки“ → „settings“)."""
    s = norm(spoken)
    if not s:
        return []
    return list(dict.fromkeys([s, WORDS.get(s, s), " ".join(WORDS.get(w, w) for w in s.split())]))


def likeness(form: str, name: str) -> int:
    """0–100: колко казаното отговаря на името на елемента."""
    n = norm(name)
    if not n or not form:
        return 0
    if n == form:
        return 100
    if n.startswith(form + " ") or n.endswith(" " + form):
        return 92
    if (" " + form + " ") in (" " + n + " "):
        return 88
    return int(fuzz.ratio(form, n))


def best(spoken: str, items: list[Item]) -> tuple[Item | None, int]:
    """Елементът с най-подходящо име и колко прилича (под GOOD → None). При равенство – по-краткото име."""
    forms = spoken_forms(spoken)
    top, top_score = None, 0
    for it in items:
        score = max((likeness(f, it.name) for f in forms), default=0)
        if score > top_score or (score == top_score and top is not None and len(it.name) < len(top.name)):
            top, top_score = it, score
    return (top if top_score >= GOOD else None), top_score


def risky(name: str) -> bool:
    low = " ".join(str(name).lower().split())
    return any(part in low for part in RISKY)


def press(item: Item, mouse=None) -> str:
    """Натиска елемента: „invoke“ (без мишка), „click“ (с подадената функция за клик) или „“ (не стана)."""
    for getter, action in PATTERNS:
        try:
            pattern = getattr(item.el, getter)()
            if pattern is not None:
                getattr(pattern, action)()
                return "invoke"
        except Exception:
            continue
    if mouse is not None:
        left, top, right, bottom = item.rect
        try:
            mouse((left + right) // 2, (top + bottom) // 2)
            return "click"
        except Exception:
            log.exception("кликът не стана")
    return ""
