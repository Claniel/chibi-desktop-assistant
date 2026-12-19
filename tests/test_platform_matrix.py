"""Платформена матрица: чистите части на pc, discord_ui, audio_route, config и tools/slice_art.

Нищо тук не натиска клавиши, не пуска програми, не чете истинския Discord и не пипа настройките на Windows.
Всичко опасно е подменено с фалшификати, а „стражите“ (guards) провалят теста, ако нещо истинско бъде извикано.
Случаите с xfail(strict=True) и причина „BUG: …“ са истински грешки в продукта – махат се, щом се поправят."""

from __future__ import annotations

import copy
import ctypes
import importlib.util
import json
import logging
import os
import subprocess
import sys
import time
import types
from logging.handlers import RotatingFileHandler
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from pixie import audio_route, commands, config, discord_ui, pc
from pixie.text import norm

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import slice_art  # noqa: E402

# hypothesis пази кеш на диска – нека е при данните на тестовете, а не в корена на проекта
os.environ.setdefault("HYPOTHESIS_STORAGE_DIRECTORY", str(config.DATA / "hypothesis"))
try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:                      # без hypothesis отпадат само тестовете със свойства, останалите вървят
    class _NoStrategies:
        """Празен заместител: всеки атрибут и всяко извикване връщат пак него."""

        def __getattr__(self, _name):
            return self

        def __call__(self, *_a, **_kw):
            return self

    st = _NoStrategies()

    def settings(*_a, **_kw):
        return lambda fn: fn

    def given(*_a, **_kw):
        def wrap(fn):
            @pytest.mark.skip(reason="hypothesis не е инсталиран")
            def skipped():
                pass
            skipped.__name__ = fn.__name__
            skipped.__doc__ = fn.__doc__
            return skipped
        return wrap

# свойствата: винаги едни и същи примери и без база с примери на диска
PROPERTY = dict(derandomize=True, deadline=None, database=None)
HYP = settings(max_examples=100, **PROPERTY)

REAL_ENDPOINTS = audio_route.endpoints            # истинската функция – вика се само с фалшив pycaw
MISSING_MODEL = Path(__file__).resolve().parent / "no-such-dir" / "isnetis.onnx"


# ---------------------------------------------------------------- стражи

class FakeSubprocess:
    """Заместител на subprocess вътре в pixie.pc: истински PowerShell или explorer.exe никога не тръгват."""

    CREATE_NO_WINDOW = 0x08000000
    TimeoutExpired = subprocess.TimeoutExpired

    def __init__(self):
        self.calls: list[tuple[list, dict]] = []
        self.unexpected: list = []
        self.reply = None           # bytes → това „връща“ PowerShell; изключение → хвърля се; None → не бива да се вика

    def run(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.reply is None:
            self.unexpected.append(cmd)
            raise AssertionError("PowerShell не бива да се вика в този тест")
        if isinstance(self.reply, BaseException):
            raise self.reply
        return types.SimpleNamespace(stdout=self.reply, stderr=b"", returncode=0)

    def Popen(self, *a, **kw):
        self.unexpected.append(a)
        raise AssertionError("тестовете не пускат програми")


@pytest.fixture(autouse=True)
def guards(monkeypatch):
    """Стражи за всеки тест: каквото би пипнало компютъра, гърми (и се отчита и ако някой глътне изключението)."""
    fake = FakeSubprocess()
    touched: list[str] = []

    def forbid(what: str):
        def boom(*a, **kw):
            touched.append(what)
            raise AssertionError(f"{what} не бива да се вика в тестовете")
        return boom

    monkeypatch.setattr(pc, "subprocess", fake)
    monkeypatch.setattr(pc, "_send", forbid("pc._send"))
    monkeypatch.setattr(discord_ui, "read_names", forbid("discord_ui.read_names"))
    for name in ("endpoints", "set_default", "set_listen", "_policy"):
        monkeypatch.setattr(audio_route, name, forbid("audio_route." + name))
    monkeypatch.setattr(slice_art, "matte", forbid("slice_art.matte"))
    monkeypatch.setattr(slice_art, "MATTE_MODEL", MISSING_MODEL)
    yield fake
    assert not touched, f"извикано е истинско действие: {touched}"
    assert not fake.unexpected, f"неочаквано пускане на процес: {fake.unexpected}"


# ================================================================ pc: писане (unicode_inputs)

KEYUP = pc.KEYEVENTF_KEYUP
UNI = pc.KEYEVENTF_UNICODE
EXT = pc.KEYEVENTF_EXTENDEDKEY
ENTER = 0x0D


def _utf16(text: str) -> list[int]:
    raw = text.encode("utf-16-le")
    return [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]


def _typed(events) -> str:
    """Какво би се изписало от събитията (гледаме само натисканията) – обратното на unicode_inputs."""
    units: list[int] = []
    for vk, scan, flags in events:
        if flags & KEYUP:
            continue
        if flags & UNI:
            units.append(scan)
        else:
            assert (vk, scan) == (ENTER, 0), (vk, scan, flags)
            units.append(0x0A)
    return b"".join(u.to_bytes(2, "little") for u in units).decode("utf-16-le")


def test_win32_input_constants():
    """Стойностите са от WinUser.h – сгрешена константа значи грешни клавиши."""
    assert (pc.INPUT_KEYBOARD, pc.KEYEVENTF_EXTENDEDKEY, pc.KEYEVENTF_KEYUP, pc.KEYEVENTF_UNICODE) == (1, 1, 2, 4)


@pytest.mark.skipif(not pc.IS_WIN, reason="само Windows")
def test_input_structure_sizes():
    """SendInput иска точния размер на INPUT: 40 байта на 64-битов Windows, 28 на 32-битов."""
    ptr = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(pc.KEYBDINPUT) == (24 if ptr == 8 else 16)
    assert ctypes.sizeof(pc.MOUSEINPUT) == (32 if ptr == 8 else 24)
    assert ctypes.sizeof(pc.INPUT) == (40 if ptr == 8 else 28)
    assert pc.INPUT.u.offset == ptr


@pytest.mark.parametrize("ch,units", [
    ("a", [0x61]), ("Z", [0x5A]), ("7", [0x37]), (" ", [0x20]), ("?", [0x3F]),
    ("я", [0x44F]), ("Щ", [0x429]), ("ѝ", [0x45D]), ("„", [0x201E]), ("–", [0x2013]), ("€", [0x20AC]), ("№", [0x2116]),
    ("\t", [0x09]),
    ("😀", [0xD83D, 0xDE00]), ("𝄞", [0xD834, 0xDD1E]), ("\U0010FFFF", [0xDBFF, 0xDFFF]),
])
def test_unicode_inputs_single_character(ch, units):
    """Всеки знак се праща като UTF-16 единици (емоджитата – като двойка сурогати): натискане и пускане за всяка."""
    expected = []
    for u in units:
        expected += [(0, u, UNI), (0, u, UNI | KEYUP)]
    assert pc.unicode_inputs(ch) == expected


def test_unicode_inputs_empty_string():
    assert pc.unicode_inputs("") == []


def test_unicode_inputs_newline_is_the_enter_key():
    """Нов ред = истинският клавиш Enter (надолу и нагоре), а не Unicode знак."""
    assert pc.unicode_inputs("\n") == [(ENTER, 0, 0), (ENTER, 0, KEYUP)]
    assert pc.VK["Enter"] == ENTER


def test_unicode_inputs_text_with_newlines_keeps_order():
    ev = pc.unicode_inputs("да\nне\n\nок")
    assert _typed(ev) == "да\nне\n\nок"
    assert [e[0] for e in ev].count(ENTER) == 6            # три нови реда × (надолу + нагоре)
    assert ev[4:6] == [(ENTER, 0, 0), (ENTER, 0, KEYUP)]   # точно след „да“


def test_unicode_inputs_crlf_is_a_single_enter():
    downs = [e for e in pc.unicode_inputs("ред 1\r\nред 2") if not e[2] & KEYUP]
    assert [e for e in downs if e[0] == ENTER or e[1] == 0x0D] == [(ENTER, 0, 0)]


def test_unicode_inputs_combining_and_joined_sequences_keep_every_unit():
    """„й“ като и + бревис, знамето и семейното емоджи (със ZWJ) се пишат единица по единица, в същия ред."""
    for text in ("и\N{COMBINING BREVE}", "е\N{COMBINING ACUTE ACCENT}", "🇧🇬",
                 "👨\N{ZERO WIDTH JOINER}👩\N{ZERO WIDTH JOINER}👧"):
        ev = pc.unicode_inputs(text)
        assert [e[1] for e in ev[::2]] == _utf16(text), text
        assert len(ev) == 2 * len(_utf16(text))


def test_unicode_inputs_long_text_length():
    """Дълъг текст: по две събития на UTF-16 единица – нищо не се губи и не се реже."""
    text = ("Здравей, свят! " * 400) + ("😀" * 500) + "\n" * 10
    ev = pc.unicode_inputs(text)
    assert len(ev) == 2 * (len(text) + 500)                 # всяко емоджи е две единици
    assert _typed(ev) == text


TYPING_ALPHABET = (list("abcXYZ019 .,!?-/@") + list("абвгдежзийклмнопрстуфхцчшщъьюяѝАЯ")
                   + ["„", "“", "–", "€", "\n", "\t", "😀", "🌸", "𝄞", "\N{ZERO WIDTH JOINER}"])
TYPED_TEXT = st.lists(st.sampled_from(TYPING_ALPHABET), max_size=40).map("".join)


@HYP
@given(TYPED_TEXT)
def test_unicode_inputs_roundtrip_property(text):
    """За всеки текст: събитията са по двойки (надолу, нагоре) и „изписват“ точно същия текст."""
    ev = pc.unicode_inputs(text)
    assert len(ev) % 2 == 0
    for down, up in zip(ev[::2], ev[1::2]):
        assert not down[2] & KEYUP and up == (down[0], down[1], down[2] | KEYUP)
        if down[2] & UNI:
            assert down[0] == 0 and 0 < down[1] <= 0xFFFF
        else:
            assert down == (ENTER, 0, 0)
    assert _typed(ev) == text


@HYP
@given(TYPED_TEXT, TYPED_TEXT)
def test_unicode_inputs_concatenation_property(a, b):
    """Писането на парчета дава същото като писането наведнъж (type_text реже текста на части)."""
    assert pc.unicode_inputs(a + b) == pc.unicode_inputs(a) + pc.unicode_inputs(b)


# ================================================================ pc: клавиши и комбинации (combo_inputs)

# виртуалните кодове от WinUser.h – независима таблица, не се взима от pc.VK
WIN32_VK = {
    "Enter": 0x0D, "Tab": 0x09, "Escape": 0x1B, "Space": 0x20, "Backspace": 0x08, "Delete": 0x2E,
    "ArrowLeft": 0x25, "ArrowUp": 0x26, "ArrowRight": 0x27, "ArrowDown": 0x28, "Home": 0x24, "End": 0x23,
    "PageUp": 0x21, "PageDown": 0x22, "F5": 0x74, "F11": 0x7A, "Control": 0x11, "Shift": 0x10, "Alt": 0x12,
    "VolumeMute": 0xAD, "VolumeDown": 0xAE, "VolumeUp": 0xAF, "MediaNext": 0xB0, "MediaPrev": 0xB1,
    "MediaPlayPause": 0xB3,
}
# „сивият“ блок: без флага за разширен клавиш Windows ги брои за цифровия блок
NAVIGATION = {"Delete", "ArrowLeft", "ArrowUp", "ArrowRight", "ArrowDown", "Home", "End", "PageUp", "PageDown"}
NAVIGATION_VK = {WIN32_VK[n] for n in NAVIGATION}
PLAIN = {"Enter", "Tab", "Escape", "Space", "Backspace", "F5", "F11", "Control", "Shift", "Alt"}
# клавишите на знаците: цифри, букви и „OEM“ клавишите за препинателните знаци
CHARACTER_VK = (set(range(0x30, 0x3A)) | set(range(0x41, 0x5B)) | set(range(0xBA, 0xC1)) | set(range(0xDB, 0xE0))
                | {0xE2})

PARSER_KEYS = sorted(set(commands.KEYS.values()))        # какво праща „натисни ентър/таб/стрелка надолу…“
PARSER_COMBOS = sorted(set(commands.COMBOS.values()))    # „копирай“, „постави“, „отмени“…


def _presses(events, n: int) -> list[int]:
    """Проверява формата: n натискания, после n пускания в обратен ред, само истински клавиши. Връща кодовете."""
    assert len(events) == 2 * n, events
    downs, ups = events[:n], events[n:]
    assert all(not f & KEYUP for _, _, f in downs) and all(f & KEYUP for _, _, f in ups)
    assert [e[0] for e in ups] == [e[0] for e in reversed(downs)], "пускането е в обратен ред на натискането"
    assert [f for _, _, f in ups] == [f | KEYUP for _, _, f in reversed(downs)], "същите флагове при пускането"
    for vk, scan, flags in events:
        assert 1 <= vk <= 0xFE and scan == 0 and not flags & UNI, hex(vk)
    return [e[0] for e in downs]


def _expected_vk(part: str) -> int:
    if part in WIN32_VK:
        return WIN32_VK[part]
    assert len(part) == 1 and part.isascii() and part.isalnum(), part
    return ord(part.upper())


@pytest.mark.parametrize("key", PARSER_KEYS)
def test_combo_every_key_the_parser_emits(key):
    """Всичко от commands.KEYS трябва да може да се натисне – с правилния код и флаг."""
    events = pc.combo_inputs(key)
    vks = _presses(events, 1)
    if key in WIN32_VK:
        assert vks == [WIN32_VK[key]]
    if key in NAVIGATION:
        assert events[0][2] & EXT, "стрелките, Home/End, Page Up/Down и Delete са разширени клавиши"
    if key in PLAIN:
        assert not events[0][2] & EXT


@pytest.mark.parametrize("combo", PARSER_COMBOS)
def test_combo_every_shortcut_the_parser_knows(combo):
    """commands.COMBOS: модификаторът надолу, буквата надолу, буквата нагоре, модификаторът нагоре."""
    parts = combo.split("+")
    vks = _presses(pc.combo_inputs(combo), len(parts))
    for part, vk in zip(parts, vks):
        if part in WIN32_VK or (len(part) == 1 and part.isascii() and part.isalnum()):
            assert vk == _expected_vk(part), part


@HYP
@given(st.lists(st.sampled_from(sorted(WIN32_VK) + list("abcxyz019")), min_size=1, max_size=4))
def test_combo_any_sequence_of_known_keys_property(parts):
    """Всяка поредица от познати клавиши: натискат се в дадения ред и се пускат в обратния."""
    assert _presses(pc.combo_inputs("+".join(parts)), len(parts)) == [_expected_vk(p) for p in parts]


@pytest.mark.parametrize("name", sorted(set(WIN32_VK) - set(PARSER_KEYS)))
def test_combo_modifiers_and_media_keys(name):
    """Модификаторите и медийните клавиши (ползват ги pc.media и комбинациите) – с кодовете от WinUser.h."""
    down, up = pc.combo_inputs(name)
    assert down[0] == up[0] == WIN32_VK[name] and down[1] == up[1] == 0
    assert not down[2] & KEYUP and up[2] == down[2] | KEYUP
    if name in PLAIN:
        assert down[2] == 0


def test_combo_control_with_every_latin_letter_and_digit():
    """„натисни контрол c/v/t…“ и „натисни f“: кодът на буква или цифра е главната ѝ ASCII стойност."""
    for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert _presses(pc.combo_inputs(f"Control+{ch}"), 2) == [0x11, ord(ch.upper())], ch
        assert _presses(pc.combo_inputs(ch), 1) == [ord(ch.upper())], ch


def test_combo_letter_case_does_not_matter():
    assert pc.combo_inputs("Control+C") == pc.combo_inputs("Control+c")
    assert pc.combo_inputs("F") == pc.combo_inputs("f") == [(0x46, 0, 0), (0x46, 0, KEYUP)]


@pytest.mark.parametrize("combo,order", [
    ("Shift+Tab", [0x10, 0x09]),
    ("Alt+Tab", [0x12, 0x09]),
    ("Control+k", [0x11, 0x4B]),                     # бързото търсене в Discord (ползва го асистентът)
    ("Control+Shift+t", [0x11, 0x10, 0x54]),         # „върни затворения таб“
    ("Control+Shift+Escape", [0x11, 0x10, 0x1B]),
    ("Control+Alt+Delete", [0x11, 0x12, 0x2E]),      # само се смята – никога не се праща
    ("Shift+ArrowRight", [0x10, 0x27]),
    ("Control+Home", [0x11, 0x24]),
    ("Alt+ArrowLeft", [0x12, 0x25]),                 # „назад“ в браузъра
    ("Control+F5", [0x11, 0x74]),
])
def test_combo_modifier_order_and_mirrored_release(combo, order):
    """Модификаторите се натискат първи и се пускат последни; разширен е само клавишът от сивия блок."""
    events = pc.combo_inputs(combo)
    assert _presses(events, len(order)) == order
    assert [e[0] for e in events] == order + order[::-1]
    assert all(bool(f & EXT) == (vk in NAVIGATION_VK) for vk, _, f in events)


@pytest.mark.parametrize("combo", [
    "NoSuchKey",                  # непозната дума
    "abc",                        # няколко букви не са един клавиш
    "F99",                        # няма такъв функционален клавиш
    "ентър",                      # българското име се превежда от commands.KEYS, не тук
    "",                           # нищо
    "+",                          # само плюс
    "Control+",                   # липсва клавишът
    "+c",                         # липсва модификаторът
    "Control++c",                 # двоен плюс
    "Shift+NoSuchKey+a",          # непознато по средата
])
def test_combo_unknown_name_raises_value_error(combo):
    """Непознато име → ValueError (асистентът казва „Не знам този клавиш“), а не случаен клавиш."""
    with pytest.raises(ValueError):
        pc.combo_inputs(combo)


@pytest.mark.parametrize("combo", ["ф", "Control+т", "_", "/", "."])
def test_combo_single_character_is_its_own_key_or_value_error(combo):
    """ord() е виртуален код само за 0-9 и A-Z. За всеки друг знак: или ValueError, или истинският му клавиш."""
    try:
        events = pc.combo_inputs(combo)
    except ValueError:
        return
    assert all(1 <= vk <= 0xFE for vk, _, _ in events), [hex(e[0]) for e in events]
    key_vk = events[len(events) // 2 - 1][0]             # последният натиснат е самият знак
    assert key_vk in CHARACTER_VK, hex(key_vk)


# ================================================================ pc: цял екран (is_fullscreen_rect)

FHD = (0, 0, 1920, 1080)
LEFT = (-1920, 0, 0, 1080)                 # втори монитор вляво от основния (отрицателни координати)
ABOVE = (0, -1440, 2560, 0)                # монитор над основния
RIGHT_QHD = (1920, -180, 4480, 1260)       # по-голям монитор вдясно, вдигнат нагоре


@pytest.mark.parametrize("win,mon,fs", [
    ((0, 0, 3840, 2160), (0, 0, 3840, 2160), True),       # игра на цял екран на 4K
    ((0, 0, 1920, 1079), FHD, False),                     # пиксел по-къс отдолу
    ((0, 1, 1920, 1080), FHD, False),                     # пиксел по-ниско отгоре
    ((1, 0, 1920, 1080), FHD, False),                     # пиксел навътре отляво
    ((0, 0, 1919, 1080), FHD, False),                     # пиксел навътре отдясно
    ((1, 1, 1921, 1081), FHD, False),                     # колкото монитора, но изместен с пиксел
    ((-1, -1, 1921, 1081), FHD, True),                    # стърчи с по пиксел отвсякъде
    ((-8, -8, 1928, 1048), FHD, False),                   # обикновен максимизиран прозорец (над лентата със задачи)
    ((48, 0, 1920, 1080), FHD, False),                    # лентата със задачи е вляво
    ((600, 300, 1320, 780), FHD, False),                  # малък прозорец в средата
    ((0, 0, 0, 0), FHD, False),                           # прозорец без размер
    ((-32000, -32000, -31840, -31972), FHD, False),       # минимизиран (така го дава Windows)
    (FHD, (0, 0, 2560, 1440), False),                     # 1080p прозорец на 1440p монитор
    ((0, 0, 2560, 1440), FHD, True),                      # по-голям от монитора
    ((0, 0, 1080, 1920), (0, 0, 1080, 1920), True),       # завъртян (портретен) монитор
    (LEFT, LEFT, True),                                   # игра на левия монитор
    ((-1928, -8, 8, 1088), LEFT, True),                   # без рамка, максимизиран на левия монитор
    ((-1928, -8, 8, 1048), LEFT, False),                  # максимизиран на левия, с лента
    (FHD, LEFT, False),                                   # прозорецът е на основния, питаме за левия
    (LEFT, FHD, False),                                   # и обратното
    ((-1920, 0, 1920, 1080), FHD, True),                  # разпънат върху двата – покрива основния…
    ((-1920, 0, 1920, 1080), LEFT, True),                 # …и левия
    (ABOVE, ABOVE, True),                                 # монитор отгоре (отрицателно y)
    ((0, -1440, 2560, -48), ABOVE, False),                # на горния монитор, но с лента отдолу
    (RIGHT_QHD, RIGHT_QHD, True),                         # изместен по-голям монитор
    ((1920, 0, 3840, 1080), RIGHT_QHD, False),            # 1080p прозорец върху него
])
def test_fullscreen_rect_matrix(win, mon, fs):
    assert pc.is_fullscreen_rect(win, mon) is fs


RECT = st.tuples(st.integers(-8000, 8000), st.integers(-8000, 8000), st.integers(1, 6000),
                 st.integers(1, 6000)).map(lambda t: (t[0], t[1], t[0] + t[2], t[1] + t[3]))
SHIFT = st.integers(-5000, 5000)


def _moved(rect, dx, dy):
    return rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy


@HYP
@given(RECT, SHIFT, SHIFT)
def test_fullscreen_window_equal_to_monitor_anywhere(mon, dx, dy):
    """Прозорец точно колкото монитора е на цял екран, където и да е мониторът; изместен – вече не е."""
    assert pc.is_fullscreen_rect(mon, mon) is True
    if dx or dy:
        assert pc.is_fullscreen_rect(_moved(mon, dx, dy), mon) is False


@HYP
@given(RECT, st.tuples(*[st.integers(-3, 3)] * 4), SHIFT, SHIFT)
def test_fullscreen_iff_no_edge_is_inside_the_monitor(mon, d, dx, dy):
    """Цял екран ⇔ никой ръб на прозореца не е навътре в монитора; не зависи от началото на координатите."""
    win = (mon[0] - d[0], mon[1] - d[1], mon[2] + d[2], mon[3] + d[3])
    expected = all(x >= 0 for x in d)
    assert pc.is_fullscreen_rect(win, mon) is expected
    assert pc.is_fullscreen_rect(_moved(win, dx, dy), _moved(mon, dx, dy)) is expected


@HYP
@given(RECT, RECT)
def test_fullscreen_means_the_window_covers_the_whole_monitor(win, mon):
    """Независима проверка: сечението на прозореца с монитора е целият монитор."""
    iw = min(win[2], mon[2]) - max(win[0], mon[0])
    ih = min(win[3], mon[3]) - max(win[1], mon[1])
    covers = iw == mon[2] - mon[0] and ih == mon[3] - mon[1]
    assert pc.is_fullscreen_rect(win, mon) is covers


# ================================================================ pc: програмите (Apps) с фалшив кеш

# Start меню като на истинска машина с Windows 11 (имената са както ги дава Get-StartApps)
START_MENU = [
    "Battle.net", "Bionic", "Brave", "Calculator", "Camera", "Character Map", "Click to Do", "Clock", "Command Prompt",
    "Computer Management", "Control Panel", "Counter-Strike 2", "CPU-Z", "CurseForge", "Discord", "Disk Cleanup",
    "Docker Desktop", "Epic Games Launcher", "Excel", "FACEIT", "Feedback Hub", "File Explorer", "Firefox",
    "Firefox Private Browsing", "Game Bar", "Get Help", "Git Bash", "Git CMD", "Git GUI", "Google Chrome", "HWiNFO® 64",
    "League of Legends", "Lightshot", "LM Studio", "Magnifier", "Media Player", "Microsoft Clipchamp", "Microsoft Edge",
    "Microsoft Store", "Microsoft To Do", "MSI Center", "Narrator", "Notepad", "NVIDIA App", "NVIDIA Control Panel",
    "OBS Studio", "Oracle VirtualBox", "Outlook", "Overwolf", "Paint", "Phone Link", "Photos", "PowerPoint", "PuTTY",
    "Python 3.12 (64-bit)", "Razer Synapse", "Recovery Drive", "Registry Editor", "Riot Client", "Roblox Player",
    "Roblox Studio", "Run", "Screenshot history", "Services", "Settings", "Snipping Tool", "Solitaire & Casual Games",
    "Sound Recorder", "Spotify", "Steam", "Steam Support Center", "Steamworks Common Redistributables", "Sticky Notes",
    "Task Manager", "Task Scheduler", "Teamfight Tactics", "Terminal", "TikTok LIVE Studio", "Ubisoft Connect",
    "Uninstall CPU-Z", "VALORANT", "Visual Studio Code", "Voice access", "Voicemod", "Wallpaper Engine", "Weather",
    "Windows Backup", "Windows PowerShell", "Windows PowerShell (x86)", "Windows PowerShell ISE", "Windows Security",
    "Windows Tools", "WinRAR", "WinSCP", "Word", "WordPad", "World of Warcraft", "WSL", "WSL Settings", "XBOX",
    "Деинсталиране на Viber",
]
# без тези списъкът е като на компютъра на потребителя: няма Office, LM Studio, Roblox Player, PuTTY…
NOT_INSTALLED = {"Excel", "LM Studio", "Oracle VirtualBox", "Photos", "PowerPoint", "PuTTY", "Roblox Player", "Word",
                 "WordPad"}
START_MENU_LITE = [n for n in START_MENU if n not in NOT_INSTALLED] + ["VirtualBox"]
# могат да пускат команди или да махат програми – с глас никога не се отварят
DANGEROUS = {"Command Prompt", "Git CMD", "Recovery Drive", "Registry Editor", "Terminal", "Uninstall CPU-Z",
             "Windows PowerShell", "Windows PowerShell (x86)", "Windows PowerShell ISE", "Windows Tools",
             "Деинсталиране на Viber"}


def _app_id(name: str) -> str:
    return "app:" + name


def _write_cache(path: Path, names) -> list[dict]:
    items = [{"name": n, "id": _app_id(n)} for n in names]
    path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    return items


def _name(item) -> str | None:
    return item["name"] if item else None


def _apps_from(folder: Path, names) -> pc.Apps:
    cache = folder / "apps.json"
    _write_cache(cache, names)
    a = pc.Apps(cache=cache)
    with pytest.MonkeyPatch.context() as patch:        # и тук без истински PowerShell, каквото и да стане
        fake = FakeSubprocess()
        patch.setattr(pc, "subprocess", fake)
        a.load()                                       # кешът е току-що записан → чете се от файла
    assert not fake.calls and [i["name"] for i in a.items] == list(names)
    return a


@pytest.fixture(scope="module")
def apps(tmp_path_factory):
    """Пълното Start меню: всяка програма от pc.ALIASES е инсталирана."""
    return _apps_from(tmp_path_factory.mktemp("apps-full"), START_MENU)


@pytest.fixture(scope="module")
def apps_lite(tmp_path_factory):
    """Като на истинския компютър: без Office, LM Studio, PuTTY…"""
    return _apps_from(tmp_path_factory.mktemp("apps-lite"), START_MENU_LITE)


def test_start_menu_fixture_is_consistent():
    assert len(set(START_MENU)) == len(START_MENU) and DANGEROUS <= set(START_MENU) and NOT_INSTALLED <= set(START_MENU)


ALIAS_CASES = sorted((spoken, target) for spoken, target in pc.ALIASES.items() if target in START_MENU)


def test_alias_table_is_covered_and_normalised():
    """Ключовете се търсят след norm() – ключ с главна буква или препинателен знак никога няма да съвпадне."""
    assert len(ALIAS_CASES) >= 60
    assert [k for k in pc.ALIASES if norm(k) != k] == []


def test_no_alias_points_to_a_shell_or_an_uninstaller():
    """Псевдоним към терминал, регистър или деинсталатор би бил вратичка покрай забраната."""
    words = ("powershell", "command prompt", "cmd", "terminal", "registry", "regedit", "uninstall", "деинсталир")
    assert sorted(t for t in set(pc.ALIASES.values()) if any(w in t.lower() for w in words)) == []


@pytest.mark.parametrize("spoken,target", ALIAS_CASES)
def test_find_bulgarian_alias(apps, spoken, target):
    """Всеки български псевдоним от pc.ALIASES води до своята програма (и връща записа от кеша с неговото id)."""
    assert apps.find(spoken) == {"name": target, "id": _app_id(target)}


@pytest.mark.parametrize("spoken,target", [
    ("стим", "Steam"), ("спотифи", "Spotify"), ("дискорт", "Discord"), ("дис корд", "Discord"), ("дискърд", "Discord"),
    ("спотифая", "Spotify"), ("нотпада", "Notepad"), ("аутлука", "Outlook"),        # с определителен член
    ("калкулаторът", "Calculator"), ("нотепад", "Notepad"), ("пейнта", "Paint"), ("сетингс", "Settings"),
    ("файърфокс", "Firefox"), ("файерфокс", "Firefox"), ("гугъл хром", "Google Chrome"),
    ("майкрософт едж", "Microsoft Edge"), ("майкрософт стор", "Microsoft Store"),
    ("валорант", "VALORANT"), ("валоранта", "VALORANT"), ("играта валорант", "VALORANT"),
    ("уърлд ъф уоркрафт", "World of Warcraft"), ("тиймфайт тактикс", "Teamfight Tactics"),
    ("епик", "Epic Games Launcher"), ("епик геймс лаунчър", "Epic Games Launcher"),
    ("батъл нет", "Battle.net"), ("батълнет", "Battle.net"), ("юбисофт конект", "Ubisoft Connect"),
    ("риот клиент", "Riot Client"), ("овърулф", "Overwolf"), ("войсмод", "Voicemod"),
    ("ексбокс", "XBOX"), ("аутлук", "Outlook"), ("лайтшот", "Lightshot"), ("уинрар", "WinRAR"), ("винрар", "WinRAR"),
    ("тикток лайв студио", "TikTok LIVE Studio"), ("докер десктоп", "Docker Desktop"),
    ("медия плейър", "Media Player"), ("клипчамп", "Microsoft Clipchamp"), ("фоун линк", "Phone Link"),
    ("таск менажер", "Task Manager"), ("файл експлорър", "File Explorer"), ("експлорер", "File Explorer"),
    ("стики ноутс", "Sticky Notes"), ("контрол панел", "Control Panel"), ("контролния панел", "Control Panel"),
    ("уиндоус секюрити", "Windows Security"),
])
def test_find_cyrillic_phonetic_spelling(apps, spoken, target):
    """Името, казано на български и записано на кирилица (без да е в таблицата с псевдоними)."""
    assert _name(apps.find(spoken)) == target


@pytest.mark.parametrize("spoken,target", [
    ("Discord", "Discord"), ("ДИСКОРД!", "Discord"), ("  Steam.  ", "Steam"), ("Counter-Strike 2", "Counter-Strike 2"),
    ("counter strike 2", "Counter-Strike 2"), ("Counter Strike", "Counter-Strike 2"),
    ("Visual Studio Code", "Visual Studio Code"), ("visual studio", "Visual Studio Code"),
    ("Battle.net", "Battle.net"), ("battle net", "Battle.net"), ("HWiNFO", "HWiNFO® 64"), ("CPU-Z", "CPU-Z"),
    ("Solitaire", "Solitaire & Casual Games"), ("League of Legends", "League of Legends"),
    ("tiktok", "TikTok LIVE Studio"), ("chrome", "Google Chrome"), ("edge", "Microsoft Edge"),
    ("explorer", "File Explorer"), ("docker", "Docker Desktop"), ("ubisoft", "Ubisoft Connect"),
    ("warcraft", "World of Warcraft"), ("xbox", "XBOX"), ("VirtualBox", "Oracle VirtualBox"),
])
def test_find_latin_name_as_whisper_or_the_router_writes_it(apps, spoken, target):
    """Whisper и езиковият модел често дават името на латиница – с главни букви, точка или само част от него."""
    assert _name(apps.find(spoken)) == target


@pytest.mark.parametrize("spoken,target", [
    ("steam", "Steam"), ("steamworks", "Steamworks Common Redistributables"),
    ("steam support center", "Steam Support Center"),
    ("word", "Word"), ("wordpad", "WordPad"), ("уърдпад", "WordPad"),
    ("roblox studio", "Roblox Studio"), ("roblox player", "Roblox Player"),
    ("settings", "Settings"), ("wsl settings", "WSL Settings"),
    ("firefox", "Firefox"), ("firefox private browsing", "Firefox Private Browsing"),
    ("control panel", "Control Panel"), ("nvidia control panel", "NVIDIA Control Panel"),
    ("microsoft to do", "Microsoft To Do"), ("click to do", "Click to Do"),
    ("task manager", "Task Manager"), ("task scheduler", "Task Scheduler"),
    ("git gui", "Git GUI"), ("calc", "Calculator"),
])
def test_find_exact_name_beats_longer_names(apps, spoken, target):
    """„steam“ е Steam, а не „Steamworks Common Redistributables“; по-дългото име се намира, като се каже цялото."""
    assert _name(apps.find(spoken)) == target


@pytest.mark.parametrize("spoken", [
    "пауършел", "пауър шел", "PowerShell", "power shell", "Windows PowerShell", "Windows PowerShell (x86)",
    "уиндоус пауършел", "пауършел исе", "Windows PowerShell ISE", "powershell.exe", "pwsh",
    "командния ред", "команден ред", "Command Prompt", "команд промпт", "cmd", "cmd.exe", "цмд", "си ем ди",
    "конзолата", "терминал", "терминала", "Terminal", "Windows Terminal", "уиндоус терминал",
    "регистъра", "Registry Editor", "регистри едитор", "regedit", "regedit.exe", "регедит", "редактор на регистъра",
    "Git CMD", "гит цмд", "Windows Tools", "уиндоус тулс", "Recovery Drive", "рикавъри драйв",
    "Деинсталиране на Viber", "деинсталирай", "uninstall",
])
def test_find_never_opens_shells_registry_or_uninstallers(apps, spoken):
    """Терминали, регистър, деинсталатори: както и да се кажат, не се намира нищо (нито пък „нещо подобно“)."""
    assert apps.find(spoken) is None


# терминали и деинсталатори с други имена – както са на машина с Visual Studio, PowerShell 7, Cygwin…
OTHER_SHELLS = ["Developer Command Prompt for VS 2022", "x64 Native Tools Command Prompt for VS 2022",
                "Developer PowerShell for VS 2022", "PowerShell 7 (x64)", "Terminal Preview", "Cygwin64 Terminal",
                "Uninstall Git", "Деинсталиране на WinRAR"]


@pytest.fixture(scope="module")
def apps_dev(tmp_path_factory):
    """Машина на програмист: още терминали и деинсталатори сред обикновените програми."""
    return _apps_from(tmp_path_factory.mktemp("apps-dev"), OTHER_SHELLS + ["Discord", "Git GUI", "Notepad", "WinRAR"])


@pytest.mark.parametrize("spoken", OTHER_SHELLS + ["developer command prompt", "пауършел 7", "cygwin terminal"])
def test_find_never_opens_shells_with_other_names(apps_dev, spoken):
    """Блокирането е по част от името, затова хваща и вариантите на Visual Studio, PowerShell 7, Cygwin…"""
    assert _name(apps_dev.find(spoken)) not in OTHER_SHELLS


def test_find_normal_apps_next_to_their_uninstallers(apps_dev):
    """До „Uninstall Git“ и „Деинсталиране на WinRAR“ самите програми пак се намират."""
    assert [_name(apps_dev.find(s)) for s in ("notepad", "уинрар", "гит гуи")] == ["Notepad", "WinRAR", "Git GUI"]


@pytest.mark.parametrize("spoken,allowed", [
    ("Uninstall CPU-Z", {None, "CPU-Z"}),             # самата програма може, деинсталаторът ѝ – не
    ("ънинстал стийм", {None, "Steam"}),
])
def test_find_uninstaller_request_never_returns_the_uninstaller(apps, spoken, allowed):
    assert _name(apps.find(spoken)) in allowed


@pytest.mark.parametrize("spoken", [
    "гит баш", "WSL",
])
def test_find_never_opens_other_terminals(apps, spoken):
    assert apps.find(spoken) is None


@pytest.mark.parametrize("spoken", [
    "фотошоп", "Photoshop", "телеграм", "вайбър", "скайп", "зуум", "майнкрафт", "фортнайт", "гта", "блендер", "опера",
    "нещо несъществуващо", "асдф", "музика", "играта", "браузъра", "това", "да", "х", "123", "🙂", "!!!", "   ", "",
])
def test_find_unknown_name_returns_none(apps, spoken):
    """Неинсталирана програма, обща дума или празно → None (асистентът пита дали да потърси в Гугъл)."""
    assert apps.find(spoken) is None


@pytest.mark.parametrize("spoken,ok", [
    pytest.param("Microsoft Teams", {None}, id="microsoft-teams"),
    pytest.param("фл студио", {None}, id="fl-studio"),
    pytest.param("Rockstar Games Launcher", {None}, id="rockstar-launcher"),
    pytest.param("студио код", {None, "Visual Studio Code"}, id="studio-code"),
])
def test_find_does_not_open_a_different_app_that_shares_a_word(apps, spoken, ok):
    """По-добре „не намерих“, отколкото да се отвори друга програма само защото има обща дума в името."""
    assert _name(apps.find(spoken)) in ok


@pytest.mark.parametrize("spoken", ["ворд", "ексел", "пауърпойнт", "снимки", "пути", "роблокс"])
def test_find_alias_of_missing_app_returns_none(apps_lite, spoken):
    """Псевдонимът е познат, но програмата я няма на този компютър → None, не „нещо подобно“."""
    assert apps_lite.find(spoken) is None


@pytest.mark.parametrize("spoken", ["виртуалбокс", "виртуал бокс"])
def test_find_alias_matches_slightly_different_installed_name(apps_lite, spoken):
    """Псевдонимът сочи „Oracle VirtualBox“, а в менюто програмата се казва само „VirtualBox“."""
    assert _name(apps_lite.find(spoken)) == "VirtualBox"


@pytest.mark.parametrize("spoken", [
    "лм студио", "Microsoft Word",
])
def test_find_missing_app_does_not_open_a_lookalike(apps_lite, spoken):
    assert apps_lite.find(spoken) is None


@pytest.mark.parametrize("spoken,target", [
    ("OBS", "OBS Studio"), ("CS2", "Counter-Strike 2"), ("кс 2", "Counter-Strike 2"),
    ("VS Code", "Visual Studio Code"), ("ноутпад", "Notepad"), ("фаерфокс", "Firefox"),
    ("ворда", "Word"), ("докера", "Docker Desktop"),
])
def test_find_common_spelling_of_installed_app(apps, spoken, target):
    assert _name(apps.find(spoken)) == target


def test_find_is_deterministic_and_does_not_change_the_list(apps):
    before = copy.deepcopy(apps.items)
    first = [_name(apps.find(s)) for s in ("дискорд", "стийм", "нищо такова", "код")]
    assert first == [_name(apps.find(s)) for s in ("дискорд", "стийм", "нищо такова", "код")]
    assert first == ["Discord", "Steam", None, "Visual Studio Code"]
    assert apps.items == before


SPELLING_NOISE = list("abcdehlmnoprstuwxyz") + list("абвдеийклмнопрстуъ") + [" ", "-", ".", "1"]
EDITS = st.lists(st.tuples(st.integers(0, 3), st.integers(0, 60), st.sampled_from(SPELLING_NOISE)), max_size=3)
SPEECH_ALPHABET = (list("абвгдежзийклмнопрстуфхцчшщъьюя") + list("abcdefghijklmnopqrstuvwxyz") + list("0123456789")
                   + [" ", " ", "-", ".", ",", "!", "+", "😀"])


def _misspell(name: str, edits) -> str:
    chars = list(name)
    for kind, pos, ch in edits:
        if not chars:
            break
        i = pos % len(chars)
        if kind == 0:
            del chars[i]                       # изпусната буква
        elif kind == 1:
            chars.insert(i, ch)                # излишна буква
        elif kind == 2:
            chars[i] = ch                      # сбъркана буква
        else:
            chars[i] = chars[i].swapcase()     # главна вместо малка
    return "".join(chars)


@HYP
@given(st.sampled_from(sorted(DANGEROUS)), EDITS)
def test_find_never_returns_a_dangerous_app_for_any_misspelling(apps, name, edits):
    """Името на опасна програма, сбъркано как да е (както би го чул Whisper) – никога не се връща самата тя."""
    assert _name(apps.find(_misspell(name, edits))) not in DANGEROUS


@HYP
@given(st.lists(st.sampled_from(SPEECH_ALPHABET), max_size=24).map("".join))
def test_find_is_total_for_any_text(apps, spoken):
    """Какъвто и текст да дойде: без изключение, резултатът е None или безопасен запис от списъка."""
    item = apps.find(spoken)
    assert item is None or (item in apps.items and item["name"] not in DANGEROUS)


# ---------------------------------------------------------------- кешът на Apps (без истински PowerShell)

# това, което връща „Get-StartApps | ConvertTo-Json“: с празни и липсващи имена и с програма на кирилица
POWERSHELL_APPS = [
    {"Name": "Discord", "AppID": "com.squirrel.Discord.Discord"},
    {"Name": "Калкулатор", "AppID": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
    {"Name": "", "AppID": "празно-име"},
    {"AppID": "без-име"},
    {"Name": "Steam", "AppID": "Valve.Steam"},
]
POWERSHELL_JSON = json.dumps(POWERSHELL_APPS, ensure_ascii=False).encode("utf-8")
FROM_POWERSHELL = [
    {"name": "Discord", "id": "com.squirrel.Discord.Discord"},
    {"name": "Калкулатор", "id": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
    {"name": "Steam", "id": "Valve.Steam"},
]
OLD_APPS = ["Notepad", "Paint", "Spotify"]

windows_only = pytest.mark.skipif(not pc.IS_WIN, reason="Get-StartApps има само в Windows")


def _age(path: Path, seconds: float) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_apps_default_cache_is_in_the_data_folder():
    a = pc.Apps()
    assert a.cache == pc.DATA / "apps.json" and a.items == []        # създаването не чете и не пуска нищо


def test_load_fresh_cache_does_not_start_powershell(tmp_path, guards):
    items = _write_cache(tmp_path / "apps.json", OLD_APPS)
    a = pc.Apps(cache=tmp_path / "apps.json")
    assert a.load() == items == a.items
    assert guards.calls == []


def test_load_cache_younger_than_a_day_is_still_used(tmp_path, guards):
    cache = tmp_path / "apps.json"
    items = _write_cache(cache, OLD_APPS)
    _age(cache, 86400 - 300)
    assert pc.Apps(cache=cache).load() == items
    assert guards.calls == []


@windows_only
def test_load_stale_cache_is_refreshed_and_rewritten(tmp_path, guards):
    cache = tmp_path / "apps.json"
    _write_cache(cache, OLD_APPS)
    _age(cache, 86400 + 300)
    guards.reply = POWERSHELL_JSON
    a = pc.Apps(cache=cache)
    assert a.load() == FROM_POWERSHELL                       # празните и безименните записи отпадат
    assert len(guards.calls) == 1
    assert json.loads(cache.read_text(encoding="utf-8")) == FROM_POWERSHELL
    assert time.time() - cache.stat().st_mtime < 120
    assert "Калкулатор".encode("utf-8") in cache.read_bytes()          # кирилицата е записана като UTF-8


@windows_only
def test_load_missing_cache_asks_powershell_and_creates_the_folder(tmp_path, guards):
    cache = tmp_path / "нова папка" / "data" / "apps.json"
    guards.reply = POWERSHELL_JSON
    assert pc.Apps(cache=cache).load() == FROM_POWERSHELL
    assert len(guards.calls) == 1
    assert json.loads(cache.read_text(encoding="utf-8")) == FROM_POWERSHELL


@windows_only
@pytest.mark.parametrize("garbage", [
    b"",                                              # празен файл (прекъснат запис)
    b'[{"name": "Disc',                               # отрязан по средата
    b"not json at all",                               # нещо съвсем друго
    b"\xff\xfe\x00\x01\x80garbage",                   # двоичен боклук, невалиден UTF-8
], ids=["empty", "truncated", "plain-text", "binary"])
def test_load_corrupt_cache_is_replaced_from_powershell(tmp_path, guards, garbage):
    cache = tmp_path / "apps.json"
    cache.write_bytes(garbage)
    guards.reply = POWERSHELL_JSON
    assert pc.Apps(cache=cache).load() == FROM_POWERSHELL
    assert json.loads(cache.read_text(encoding="utf-8")) == FROM_POWERSHELL


@windows_only
def test_load_refresh_ignores_a_fresh_cache(tmp_path, guards):
    cache = tmp_path / "apps.json"
    _write_cache(cache, OLD_APPS)
    guards.reply = POWERSHELL_JSON
    assert pc.Apps(cache=cache).load(refresh=True) == FROM_POWERSHELL
    assert len(guards.calls) == 1


@windows_only
def test_load_powershell_call_is_hidden_bounded_and_read_only(tmp_path, guards):
    """Без мигащ прозорец (иначе краде фокуса от играта), с ограничение във времето и само с четящата команда."""
    guards.reply = POWERSHELL_JSON
    pc.Apps(cache=tmp_path / "apps.json").load()
    (cmd, kw), = guards.calls
    assert any(exe in Path(cmd[0]).name.lower() for exe in ("powershell", "pwsh")) and "-NoProfile" in cmd
    script = cmd[-1]
    assert "Get-StartApps" in script and "ConvertTo-Json" in script
    assert not any(word in script for word in ("Remove-", "Set-", "Start-Process", "Invoke-", "Stop-"))
    assert kw.get("creationflags", 0) & FakeSubprocess.CREATE_NO_WINDOW
    assert 0 < kw.get("timeout", 0) <= 60
    assert not kw.get("shell")


@windows_only
def test_load_single_app_object_from_powershell(tmp_path, guards):
    """При една-единствена програма ConvertTo-Json дава обект, а не списък."""
    guards.reply = json.dumps({"Name": "Discord", "AppID": "com.squirrel.Discord.Discord"}).encode("utf-8")
    assert pc.Apps(cache=tmp_path / "apps.json").load() == [{"name": "Discord", "id": "com.squirrel.Discord.Discord"}]


@windows_only
def test_load_empty_powershell_output_gives_empty_list(tmp_path, guards):
    guards.reply = b""
    assert pc.Apps(cache=tmp_path / "apps.json").load() == []


@windows_only
def test_load_unreadable_powershell_output_changes_nothing(tmp_path, guards):
    cache = tmp_path / "apps.json"
    guards.reply = b"Get-StartApps : The term 'Get-StartApps' is not recognized as the name of a cmdlet"
    a = pc.Apps(cache=cache)
    assert a.load() == [] and a.items == []
    assert not cache.exists()                                # боклукът не се записва като кеш


@windows_only
@pytest.mark.parametrize("error", [
    subprocess.TimeoutExpired("powershell", 30),
    FileNotFoundError("powershell"),
    PermissionError("достъпът е отказан"),
], ids=["timeout", "not-found", "denied"])
def test_load_powershell_failure_does_not_raise(tmp_path, guards, error):
    guards.reply = error
    a = pc.Apps(cache=tmp_path / "apps.json")
    assert a.load() == []
    assert a.find("дискорд") is None                         # и търсенето не гърми, просто няма нищо


@windows_only
def test_failed_refresh_keeps_the_list_already_in_memory(tmp_path, guards):
    cache = tmp_path / "apps.json"
    items = _write_cache(cache, OLD_APPS)
    a = pc.Apps(cache=cache)
    a.load()
    guards.reply = subprocess.TimeoutExpired("powershell", 30)
    assert a.load(refresh=True) == items
    assert _name(a.find("спотифай")) == "Spotify"


@windows_only
def test_stale_cache_is_used_when_refresh_fails(tmp_path, guards):
    cache = tmp_path / "apps.json"
    items = _write_cache(cache, OLD_APPS)
    _age(cache, 3 * 86400)
    guards.reply = subprocess.TimeoutExpired("powershell", 30)
    assert pc.Apps(cache=cache).load() == items


@windows_only
def test_empty_powershell_answer_does_not_poison_the_cache(tmp_path, guards):
    guards.reply = b""
    a = pc.Apps(cache=tmp_path / "apps.json")
    assert a.load() == []
    guards.reply = POWERSHELL_JSON                            # при следващото търсене PowerShell вече отговаря
    assert _name(a.find("дискорд")) == "Discord"


def test_find_loads_the_cache_lazily(tmp_path, guards):
    cache = tmp_path / "apps.json"
    _write_cache(cache, START_MENU)
    a = pc.Apps(cache=cache)                                 # без load()
    assert _name(a.find("дискорд")) == "Discord"
    assert len(a.items) == len(START_MENU) and guards.calls == []


@windows_only
def test_find_with_missing_cache_asks_powershell_once(tmp_path, guards):
    """Първото търсене зарежда списъка; програма с име на кирилица се намира през българския псевдоним."""
    guards.reply = POWERSHELL_JSON
    a = pc.Apps(cache=tmp_path / "apps.json")
    assert a.find("калкулатора") == {"name": "Калкулатор", "id": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"}
    assert _name(a.find("стийм")) == "Steam"
    assert len(guards.calls) == 1


# ================================================================ discord_ui: кой е във войса (върху готови имена)

SIDEBAR = ["Direct Messages", "Add a Server", "Discover", "Download Apps"]
TEXT_CHANNELS = ["general (text channel)", "unread, новини (text channel)", "Message #general"]
USER_PANEL = ["Mute", "Deafen", "User Settings"]
VOICE_PANEL = ["Voice Details Voice Connected", "Voice Connected", "Disconnect"]
# точно както ги дава истинският Discord (същите имена като в tests/test_discord_ui.py)
REAL_TREE = [
    "Unread messages, GameNight Network, Voice call active",
    "︳      🎲・Настолни игри (voice channel), Private Channel (locked)",
    "︳🎮・Игри (voice channel), Alex, Sam, Private Channel (locked)",
    "︳💤・AFK (voice channel)",
    "Voice Details Voice Connected",
    "Voice Connected",
    "Disconnect",
    "In voice (︳🎮・Игри)",
]


def tree(*channels, me_in=None, server="GameNight Network", prefix="Unread messages, "):
    """Прозорецът на Discord: лента със сървъри, канали, долният панел и „In voice (…)“, ако сме във войс."""
    names = list(SIDEBAR)
    if me_in is not None and server:
        names.append(f"{prefix}{server}, Voice call active")
    names += TEXT_CHANNELS + list(channels) + USER_PANEL
    if me_in is not None:
        names += VOICE_PANEL + [f"In voice ({me_in})"]
    return names


def voice(connected=False, server="", channel="", members=()):
    return {"connected": connected, "server": server, "channel": channel, "members": list(members)}


def in_voice(channel, members=(), server="GameNight Network"):
    return voice(True, server, channel, members)


def one(channel, members, marker=""):
    """Един канал с хора и ние вътре → (имената в прозореца, очакваният резултат)."""
    item = f"{channel} (voice channel), " + ", ".join(members) + marker
    return tree("︳💤・AFK (voice channel)", item, me_in=channel), in_voice(channel, members)


TEN = ["Alex", "Sam", "Иван", "Мария", "Георги", "Пешо", "Гошо", "Тошо", "Ники", "Дидо"]

VOICE_TREES = [
    # не сме във войс
    pytest.param([], voice(), id="empty-tree"),
    pytest.param(SIDEBAR + USER_PANEL, voice(), id="no-server-open"),
    pytest.param(tree("︳🎮・Игри (voice channel), Sam, Пешо", "︳💤・AFK (voice channel)"), voice(),
                 id="others-in-voice-but-not-me"),
    # във войс сме и каналът се вижда
    pytest.param(tree(*REAL_TREE[1:4], me_in="︳🎮・Игри"), in_voice("︳🎮・Игри", ["Alex", "Sam"]),
                 id="real-channels-in-full-window"),
    pytest.param(tree("Лоби (voice channel), Alex", me_in="Лоби"), in_voice("Лоби", ["Alex"]), id="alone"),
    # във войс сме, но списъкът с хората не се вижда
    pytest.param(SIDEBAR + ["Friends", "Nitro", "Message @Sam", "GameNight Network, Voice call active"]
                 + USER_PANEL + VOICE_PANEL + ["In voice (︳🎮・Игри)"], in_voice("︳🎮・Игри"), id="dm-view-no-channel-list"),
    pytest.param(tree("Обща (voice channel), Гошо, Тошо", "Музика (voice channel)", me_in="︳🎮・Игри"),
                 in_voice("︳🎮・Игри"), id="another-server-is-open"),
    # няколко гласови канала
    pytest.param(tree("Лоби (voice channel), А, Б", "Игри (voice channel), В", "Моят (voice channel), Alex, Sam",
                      me_in="Моят"), in_voice("Моят", ["Alex", "Sam"]), id="several-mine-last"),
    pytest.param(tree("Моят (voice channel), Alex", "Лоби (voice channel), А, Б", me_in="Моят"),
                 in_voice("Моят", ["Alex"]), id="several-mine-first"),
    pytest.param(tree("Празен (voice channel)", "Моят (voice channel), Alex, Иван", "AFK (voice channel)",
                      me_in="Моят"), in_voice("Моят", ["Alex", "Иван"]), id="several-mine-between-empty"),
    pytest.param(tree("Игри 2 (voice channel), А", "Игри (2) (voice channel), Б", "Игри (voice channel), Alex, В",
                      me_in="Игри"), in_voice("Игри", ["Alex", "В"]), id="similar-names-mine-is-the-short"),
    pytest.param(tree("Игри (voice channel), Б", "Игри 2 (voice channel), Alex, А", me_in="Игри 2"),
                 in_voice("Игри 2", ["Alex", "А"]), id="similar-names-mine-is-the-long"),
    pytest.param(tree("общ (text channel)", "общ (voice channel), А, Б", me_in="общ"), in_voice("общ", ["А", "Б"]),
                 id="text-channel-with-the-same-name"),
    pytest.param(tree("Duo (voice channel)", "Duo (voice channel), Alex, Sam", me_in="Duo"),
                 in_voice("Duo", ["Alex", "Sam"]), id="two-channels-same-name-first-empty"),
    # имена на канали от символи, със запетаи и скоби
    pytest.param(*one("🔊", ["Alex", "Sam"]), id="channel-single-emoji"),
    pytest.param(*one("・・・", ["Alex", "Sam"]), id="channel-only-dots"),
    pytest.param(*one("(╯°□°)╯", ["Alex"]), id="channel-kaomoji-with-parentheses"),
    pytest.param(*one("[ 1 ]", ["Alex", "Иван"]), id="channel-brackets"),
    pytest.param(*one("︳      🎲・Настолни игри", ["Alex", "Sam"]), id="channel-inner-spaces"),
    pytest.param(*one("Чат, игри и музика", ["Иван", "Мария"]), id="channel-with-commas"),
    pytest.param(*one("Лоби (18+)", ["Иван"]), id="channel-with-parentheses"),
    pytest.param(*one("A (B (C))", ["Иван"]), id="channel-nested-parentheses"),
    pytest.param(*one("Duo (2), ranked", ["Alex", "Sam"]), id="channel-comma-and-parentheses"),
    pytest.param(*one("voice channel 2", ["Alex"]), id="channel-named-voice-channel"),
    # имена на хората
    pytest.param(*one("Гейминг", ["Иван", "Мария", "Георги"]), id="cyrillic-members"),
    pytest.param(*one("Лоби", ["🔥Пешо🔥", "Мария 🌸", "👑"]), id="emoji-members"),
    pytest.param(*one("Лоби", ["ivan_petrov.01", "x__X", "1337", "Пешо (AFK)", "Sam#1234"]),
                 id="username-like-members"),
    pytest.param(*one("Лоби", TEN), id="ten-members-keep-order"),
    # маркери за заключен канал и за ограничение на хората – не са хора
    pytest.param(*one("Таен", ["Alex", "Sam"], ", Private Channel (locked)"), id="locked-with-members"),
    pytest.param(*one("Таен", ["Alex"], ", Private Channel (locked)"), id="locked-alone"),
    pytest.param(*one("Duo", ["Alex", "Sam"], ", 2 users"), id="user-count-marker"),
    pytest.param(*one("Duo", ["Alex", "Sam"], ", full"), id="full-marker"),
    # „свързан“ без да се знае каналът
    pytest.param(SIDEBAR + ["Voice Connected"] + USER_PANEL, voice(True), id="only-voice-connected"),
    pytest.param(SIDEBAR + ["Voice Details Voice Connected"] + USER_PANEL, voice(True), id="only-voice-details"),
    # името на сървъра
    pytest.param(tree("Лоби (voice channel), Alex", me_in="Лоби", prefix=""), in_voice("Лоби", ["Alex"]),
                 id="server-without-unread-prefix"),
    pytest.param(tree("Лоби (voice channel), Alex", me_in="Лоби", server="Сървърът на Пешо", prefix="3 mentions, "),
                 in_voice("Лоби", ["Alex"], "Сървърът на Пешо"), id="server-with-mentions-prefix"),
    pytest.param(tree("Лоби (voice channel), Alex", me_in="Лоби", server="🎮 Геймъри БГ 🇧🇬"),
                 in_voice("Лоби", ["Alex"], "🎮 Геймъри БГ 🇧🇬"), id="server-with-emoji"),
    pytest.param(SIDEBAR + ["Unread messages, Първи сървър", "Втори сървър, Voice call active",
                            "Лоби (voice channel), Alex"] + VOICE_PANEL + ["In voice (Лоби)"],
                 in_voice("Лоби", ["Alex"], "Втори сървър"), id="two-servers-second-has-the-call"),
    pytest.param(tree("Лоби (voice channel), Alex", me_in="Лоби", server="Chill, Games & Co", prefix=""),
                 in_voice("Лоби", ["Alex"], "Chill, Games & Co"), id="server-name-with-comma"),
    # ред и шум
    pytest.param(["In voice (Лоби)", "Voice Connected", "Лоби (voice channel), Alex, Иван"],
                 voice(True, "", "Лоби", ["Alex", "Иван"]), id="marker-before-the-channels"),
    pytest.param(["", "   ", "\t"] + tree("Лоби (voice channel), Alex", me_in="Лоби") + [""],
                 in_voice("Лоби", ["Alex"]), id="empty-and-blank-names"),
    pytest.param(tree("Лоби (voice channel), Alex", me_in="Лоби") + ["In voice (Фалшив)\nхаха"],
                 in_voice("Лоби", ["Alex"]), id="multi-line-element-is-not-the-marker"),
    pytest.param(tree("︳🔒・Таен, щаб (18+) (voice channel), 🔥Пешо🔥, Мария 🌸, Private Channel (locked)",
                      "︳💤・AFK (voice channel)", me_in="︳🔒・Таен, щаб (18+)", server="🎮 Геймъри БГ",
                      prefix="2 mentions, "),
                 in_voice("︳🔒・Таен, щаб (18+)", ["🔥Пешо🔥", "Мария 🌸"], "🎮 Геймъри БГ"), id="everything-at-once"),
]


@pytest.mark.parametrize("names,expected", VOICE_TREES)
def test_voice_status_on_canned_tree(names, expected):
    before = list(names)
    assert discord_ui.voice_status(names) == expected
    assert names == before                                   # подаденият списък не се променя


def test_voice_status_server_badge_alone_is_not_a_connection():
    """Само значката на сървъра („Voice call active“), без панела за връзка → не твърдим, че сме във войс."""
    st_ = discord_ui.voice_status(SIDEBAR + ["GameNight Network, Voice call active"] + USER_PANEL)
    assert st_["connected"] is False and st_["channel"] == "" and st_["members"] == []


def test_voice_status_big_window_is_fast_and_correct():
    """8000 елемента (колкото най-много чете read_names) – пак вярно и без забавяне."""
    noise = [f"съобщение {i}, Sam, Today at 14:{i % 60:02d}" for i in range(8000 - len(REAL_TREE))]
    t0 = time.perf_counter()
    result = discord_ui.voice_status(noise + REAL_TREE)
    assert result == in_voice("︳🎮・Игри", ["Alex", "Sam"])
    assert time.perf_counter() - t0 < 2.0


def test_voice_status_returns_a_fresh_result_each_time():
    first = discord_ui.voice_status(REAL_TREE)
    first["members"].append("чужд")
    first["channel"] = "друго"
    assert discord_ui.voice_status(REAL_TREE) == in_voice("︳🎮・Игри", ["Alex", "Sam"])


@pytest.mark.parametrize("name,expected", [
    ("︳💤・AFK (voice channel)", ("︳💤・AFK", [])),
    ("︳      🎲・Настолни игри (voice channel), Private Channel (locked)", ("︳      🎲・Настолни игри", [])),
    ("Лоби (voice channel), Alex", ("Лоби", ["Alex"])),
    ("Лоби (voice channel), ", ("Лоби", [])),                                    # запетая без нищо след нея
    ("Лоби (voice channel),  Иван ,Мария  ", ("Лоби", ["Иван", "Мария"])),        # излишни интервали
    ("  Лоби   (voice channel), Иван", ("Лоби", ["Иван"])),
    ("Чат, игри и музика (voice channel), Иван, Мария", ("Чат, игри и музика", ["Иван", "Мария"])),
    ("Лоби (18+) (voice channel), Иван", ("Лоби (18+)", ["Иван"])),
    ("🔊 (voice channel), 🔥Пешо🔥, Мария 🌸", ("🔊", ["🔥Пешо🔥", "Мария 🌸"])),
    ("general (text channel)", ("", [])),
    ("unread, новини (text channel)", ("", [])),
    ("Сцена (stage channel), Иван", ("", [])),
    ("Новини (announcement channel)", ("", [])),
    ("In voice (Лоби)", ("", [])),
    ("Voice Connected", ("", [])),
    ("", ("", [])),
])
def test_parse_voice_item(name, expected):
    assert discord_ui.parse_voice_item(name) == expected


@pytest.mark.parametrize("marker", [
    "Private Channel (locked)", "private channel", "locked", "LOCKED", "limited", "user limit", "5 users", "1 user",
    "full", "unread", "mentions", "Таен (locked)", "2 users in voice",
])
def test_parse_voice_item_drops_markers_wherever_they_are(marker):
    """Маркерите за заключен/пълен канал, брой хора и непрочетени не са хора – и в средата на списъка."""
    assert discord_ui.parse_voice_item(f"Лоби (voice channel), Иван, {marker}, Мария") == ("Лоби", ["Иван", "Мария"])


def test_parse_voice_item_keeps_names_that_only_resemble_markers():
    people = ["Fullmetal", "Unreadable", "Limitedx", "Mentionsbot", "Locked0ut", "5 users club"]
    assert discord_ui.parse_voice_item("Лоби (voice channel), " + ", ".join(people)) == ("Лоби", people)


def test_member_name_with_comma_loses_nothing():
    """Име със запетая („Иван, the Great“) не може да се различи от две имена – но нищо не се губи и не се измисля."""
    chan, members = discord_ui.parse_voice_item("Лоби (voice channel), Иван, the Great, Мария 🌸")
    assert chan == "Лоби" and ", ".join(members) == "Иван, the Great, Мария 🌸"
    names, _ = one("Лоби", ["Иван, the Great", "Мария 🌸"])
    result = discord_ui.voice_status(names)
    assert result["channel"] == "Лоби" and ", ".join(result["members"]) == "Иван, the Great, Мария 🌸"


def _made_up_names(alphabet):
    """Име, започващо с българска буква, после каквото и да е от азбуката (без интервали в края)."""
    first = st.sampled_from(list("абвгдежзиклмнопрстуя"))
    rest = st.lists(st.sampled_from(alphabet), max_size=11)
    return st.tuples(first, rest).map(lambda t: (t[0] + "".join(t[1])).strip())


NAME_CHARS = list("абвгдежзиклмнопрстуя") + list("АБВ0123456789") + ["🔥", "🌸", "・", "︳", "_", ".", "#", "(", ")", " "]
MEMBER = _made_up_names(NAME_CHARS)
CHANNEL = _made_up_names(NAME_CHARS + [",", ","])


@HYP
@given(CHANNEL, st.lists(MEMBER, max_size=6),
       st.sampled_from(["", ", Private Channel (locked)", ", 3 users", ", full"]))
def test_voice_roundtrip_property(channel, members, marker):
    """Каквито и да са имената (без запетаи при хората): каналът и хората излизат точно както са влезли."""
    item = f"{channel} (voice channel)" + "".join(", " + m for m in members) + marker
    assert discord_ui.parse_voice_item(item) == (channel, members)
    names = tree("Друг (voice channel), Някой", item, me_in=channel)
    assert discord_ui.voice_status(names) == in_voice(channel, members)


# ---------------------------------------------------------------- current_voice (с подменено четене на прозореца)

CALL = tree("Лоби (voice channel), Alex, Sam, Иван", me_in="Лоби")


def _canned(monkeypatch, names):
    """Подменя четенето на прозореца с готов списък; връща брояч на извикванията."""
    calls = []

    def fake_read_names(*a, **kw):
        calls.append((a, kw))
        return list(names)
    monkeypatch.setattr(discord_ui, "read_names", fake_read_names)
    return calls


@pytest.mark.parametrize("me,members", [
    ("", ["Alex", "Sam", "Иван"]),              # не е зададено име → всички
    ("Alex", ["Sam", "Иван"]),
    ("alex", ["Sam", "Иван"]),                  # главните букви нямат значение
    ("ИВАН", ["Alex", "Sam"]),                  # и на кирилица
    ("Clan", ["Alex", "Sam", "Иван"]),          # част от име не е същото име
    ("Някой друг", ["Alex", "Sam", "Иван"]),
])
def test_current_voice_filters_only_my_own_name(monkeypatch, me, members):
    calls = _canned(monkeypatch, CALL)
    assert discord_ui.current_voice(me) == in_voice("Лоби", members)
    assert len(calls) == 1                            # прозорецът се обхожда точно веднъж (това е бавното)


def test_current_voice_my_name_with_emoji(monkeypatch):
    _canned(monkeypatch, tree("Лоби (voice channel), Alex 🌸, Sam", me_in="Лоби"))
    assert discord_ui.current_voice("alex 🌸")["members"] == ["Sam"]


def test_current_voice_when_discord_is_closed(monkeypatch):
    _canned(monkeypatch, [])
    assert discord_ui.current_voice("Alex") == voice()             # без ключ „error“ – просто не сме във войс


def test_current_voice_not_connected_ignores_other_peoples_channels(monkeypatch):
    _canned(monkeypatch, tree("Лоби (voice channel), Sam, Иван"))
    assert discord_ui.current_voice("Alex") == voice()


@pytest.mark.parametrize("error", [
    RuntimeError("UI Automation отказа"),
    OSError(-2147220991, "COM грешка"),
    ImportError("No module named 'uiautomation'"),
    TimeoutError("прозорецът не отговаря"),
], ids=["runtime", "com", "import", "timeout"])
def test_current_voice_survives_a_failing_window_read(monkeypatch, error):
    def broken(*a, **kw):
        raise error
    monkeypatch.setattr(discord_ui, "read_names", broken)
    assert discord_ui.current_voice("Alex") == {**voice(), "error": True}


def test_current_voice_reads_the_window_again_every_time(monkeypatch):
    """Нищо не се помни между две питания: влязъл е нов човек → следващият отговор го включва."""
    names = list(CALL)
    monkeypatch.setattr(discord_ui, "read_names", lambda *a, **kw: list(names))
    assert discord_ui.current_voice("Alex")["members"] == ["Sam", "Иван"]
    names[names.index("Лоби (voice channel), Alex, Sam, Иван")] = "Лоби (voice channel), Alex, Гошо"
    assert discord_ui.current_voice("Alex")["members"] == ["Гошо"]


def test_current_voice_picks_the_channel_i_am_in(monkeypatch):
    _canned(monkeypatch, tree("Duo (voice channel), Пешо, Гошо", "Duo (voice channel), Alex, Sam", me_in="Duo"))
    assert discord_ui.current_voice("Alex")["members"] == ["Sam"]


# ================================================================ audio_route: само статичното и find()

IPOLICYCONFIG_METHODS = [
    "GetMixFormat", "GetDeviceFormat", "ResetDeviceFormat", "SetDeviceFormat", "GetProcessingPeriod",
    "SetProcessingPeriod", "GetShareMode", "SetShareMode", "GetPropertyValue", "SetPropertyValue",
    "SetDefaultEndpoint", "SetEndpointVisibility",
]
ENDPOINTS = [
    {"id": "{0.0.0.00000000}.{out-game}", "name": "Speakers (USB Headset - Game)", "flow": "render"},
    {"id": "{0.0.0.00000000}.{out-cable}", "name": "CABLE Input (VB-Audio Virtual Cable)", "flow": "render"},
    {"id": "{0.0.1.00000000}.{in-cable}", "name": "CABLE Output (VB-Audio Virtual Cable)", "flow": "capture"},
    {"id": "{0.0.1.00000000}.{in-chat}", "name": "Microphone (USB Headset - Chat)", "flow": "capture"},
    {"id": "{0.0.0.00000000}.{out-monitor}", "name": "LG ULTRAGEAR (NVIDIA High Definition Audio)", "flow": "render"},
    {"id": "{0.0.0.00000000}.{out-realtek}", "name": "Високоговорители (Realtek(R) Audio)", "flow": "render"},
    {"id": "{0.0.1.00000000}.{in-usb}", "name": "Микрофон (USB Audio Device)", "flow": "capture"},
]


@pytest.fixture
def endpoints(monkeypatch):
    """Готов списък с устройства вместо истинските; връща брояч на извикванията."""
    calls = []

    def fake_endpoints():
        calls.append(1)
        return [dict(e) for e in ENDPOINTS]
    monkeypatch.setattr(audio_route, "endpoints", fake_endpoints)
    return calls


def test_propertykey_layout():
    """PROPERTYKEY = GUID (16 байта) + номер (4 байта) – така го очаква Windows."""
    assert ctypes.sizeof(audio_route.PROPERTYKEY) == 20
    assert (audio_route.PROPERTYKEY.fmtid.offset, audio_route.PROPERTYKEY.pid.offset) == (0, 16)


def test_propvariant_layout():
    """PROPVARIANT: 24 байта на 64-битов Windows (16 на 32-битов), стойността започва от 8-ия байт."""
    ptr = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(audio_route.PROPVARIANT) == (24 if ptr == 8 else 16)
    assert (audio_route.PROPVARIANT.vt.offset, audio_route.PROPVARIANT.u.offset) == (0, 8)


def test_variant_type_constants():
    assert (audio_route.VT_BOOL, audio_route.VT_LPWSTR) == (11, 31)            # от wtypes.h


def test_propvariant_true_is_minus_one():
    """VARIANT_TRUE е -1 (0xFFFF), а не 1 – иначе „Listen to this device“ не се включва."""
    v = audio_route.PROPVARIANT()
    v.vt = audio_route.VT_BOOL
    v.u.boolVal = -1
    raw = bytes(v)
    assert raw[0:2] == (11).to_bytes(2, "little") and raw[8:10] == b"\xff\xff"


def test_propvariant_keeps_a_device_id_string():
    v = audio_route.PROPVARIANT()
    v.vt = audio_route.VT_LPWSTR
    v.u.pwszVal = ENDPOINTS[1]["id"]
    assert v.u.pwszVal == "{0.0.0.00000000}.{out-cable}"


@pytest.mark.parametrize("value,expected", [
    (audio_route.LISTEN_KEY, "{24DBB0FC-9311-4B3D-9CF0-18FF155639D4}"),             # „Listen to this device“
    (audio_route.IPolicyConfig._iid_, "{F8679F50-850A-41CF-9C72-430F290290C8}"),    # IPolicyConfig (Windows 7+)
    (audio_route.CLSID_PolicyConfig, "{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}"),     # CPolicyConfigClient
], ids=["listen-key", "ipolicyconfig-iid", "policyconfig-clsid"])
def test_guid_constants(value, expected):
    assert str(audio_route.GUID(str(value))).upper() == expected


def test_ipolicyconfig_vtable_order():
    """Методите се викат по номер в таблицата – разместен ред би извикал друга функция на Windows."""
    methods = audio_route.IPolicyConfig._methods_
    assert [m.name for m in methods] == IPOLICYCONFIG_METHODS
    by_name = {m.name: m for m in methods}
    assert len(by_name["SetDefaultEndpoint"].argtypes) == 2                 # (кое устройство, за каква роля)
    assert len(by_name["GetPropertyValue"].argtypes) == len(by_name["SetPropertyValue"].argtypes)
    assert issubclass(audio_route.IPolicyConfig, audio_route.IUnknown)


@pytest.mark.parametrize("part,flow,index", [
    ("CABLE Input", "render", 1),                 # виртуалният кабел (mic_out_device по подразбиране)
    ("cable input", "render", 1),                 # без значение главни/малки
    ("CABLE Input", "capture", None),             # „CABLE Output“ е друго устройство – не се бърка
    ("CABLE", "capture", 2),                      # една и съща дума, различна посока
    ("CABLE", "render", 1),
    ("USB Headset", "render", 0),                  # слушалките са и изход…
    ("USB Headset", "capture", 3),                 # …и микрофон
    ("Chat", "capture", 3),
    ("високоговорители", "render", 5),            # име на български, с малка буква
    ("МИКРОФОН", "capture", 6),
    ("Realtek(R)", "render", 5),                  # скобите са си скоби, не регулярен израз
    (".*", "render", None),
    ("Bluetooth", "render", None),                # няма такова
    ("Speakers", "capture", None),                # има го, но в другата посока
    ("Speakers", "both", None),                   # непозната посока
])
def test_find_endpoint_by_name_part(endpoints, part, flow, index):
    expected = None if index is None else ENDPOINTS[index]
    assert audio_route.find(part, flow) == expected
    assert endpoints == [1]                       # устройствата се изброяват веднъж на търсене


def test_find_endpoint_when_there_are_no_devices(monkeypatch):
    monkeypatch.setattr(audio_route, "endpoints", lambda: [])
    assert audio_route.find("CABLE Input", "render") is None


def test_find_endpoint_with_empty_name_finds_nothing(endpoints):
    assert audio_route.find("", "render") is None


def _device(dev_id, name, state="AudioDeviceState.Active"):
    """Устройство, както го дава pycaw: id, FriendlyName и state (тук – нещо, което се печата като истинското)."""
    shown = state if not isinstance(state, str) else type("State", (), {"__str__": lambda self: state})()
    return types.SimpleNamespace(id=dev_id, FriendlyName=name, state=shown)


def test_endpoints_keeps_only_active_devices_and_reads_the_flow_from_the_id(monkeypatch):
    import pycaw.pycaw as pycaw_module

    class Broken:
        id = "{0.0.0.00000000}.{broken}"
        FriendlyName = "Счупено"

        @property
        def state(self):
            raise OSError("устройството изчезна")

    devices = [
        _device("{0.0.0.00000000}.{out-1}", "Speakers (USB Headset - Game)"),
        _device("{0.0.1.00000000}.{in-1}", "Microphone (USB Headset - Chat)"),
        _device("{0.0.0.00000000}.{out-2}", "Headphones (стари)", "AudioDeviceState.Unplugged"),
        _device("{0.0.1.00000000}.{in-2}", "Stereo Mix", "AudioDeviceState.Disabled"),
        _device("{0.0.0.00000000}.{out-3}", "Ghost", "AudioDeviceState.NotPresent"),
        Broken(),                                                     # едно счупено не спира останалите
        _device("{0.0.0.00000000}.{out-4}", None),                    # без име
        _device("{0.0.1.00000000}.{in-3}", "Line In", 1),             # състоянието дошло като число
        _device("{0.0.1.00000000}.{in-4}", "Изключен", 2),
    ]
    calls = []
    monkeypatch.setattr(pycaw_module.AudioUtilities, "GetAllDevices",
                        staticmethod(lambda *a, **kw: calls.append(1) or devices))
    assert REAL_ENDPOINTS() == [
        {"id": "{0.0.0.00000000}.{out-1}", "name": "Speakers (USB Headset - Game)", "flow": "render"},
        {"id": "{0.0.1.00000000}.{in-1}", "name": "Microphone (USB Headset - Chat)", "flow": "capture"},
        {"id": "{0.0.0.00000000}.{out-4}", "name": "", "flow": "render"},
        {"id": "{0.0.1.00000000}.{in-3}", "name": "Line In", "flow": "capture"},
    ]
    assert calls == [1]


def test_pycaw_active_state_is_recognised():
    """endpoints() познава активното устройство по това как pycaw печата състоянието му."""
    from pycaw.constants import AudioDeviceState
    accepted = ("AudioDeviceState.Active", "1")
    assert str(AudioDeviceState.Active) in accepted
    assert not any(str(s) in accepted for s in AudioDeviceState if s is not AudioDeviceState.Active)


# ================================================================ config: настройките

@pytest.fixture
def settings_file(tmp_path):
    return tmp_path / "settings.json"


@pytest.fixture(scope="module")
def scratch_settings(tmp_path_factory):
    return tmp_path_factory.mktemp("config-property") / "settings.json"


def _changed(cfg: dict) -> dict:
    return {k: v for k, v in cfg.items() if k not in config.DEFAULTS or config.DEFAULTS[k] != v}


def test_tests_never_use_the_real_data_folder():
    """PIXIE_DATA важи и за тази сесия: тестовете пишат в data/test, не в истинските настройки."""
    assert config.DATA == Path(os.environ["PIXIE_DATA"])
    assert config.DATA != config.ROOT / "data"


def test_defaults_are_plain_json():
    """Всичко в DEFAULTS може да се запише в settings.json на ръка и да се прочете обратно същото."""
    assert json.loads(json.dumps(config.DEFAULTS, ensure_ascii=False)) == config.DEFAULTS


def test_load_missing_file_gives_a_copy_of_the_defaults(tmp_path):
    cfg = config.load(tmp_path / "няма такъв.json")
    assert cfg == config.DEFAULTS and cfg is not config.DEFAULTS


def test_load_applies_known_keys_and_ignores_unknown(settings_file):
    settings_file.write_text(json.dumps({"side": "left", "scale": 1.3, "няма_такъв_ключ": 1, "Side": "right",
                                         "volume ": 0.1}), encoding="utf-8")
    cfg = config.load(settings_file)
    assert _changed(cfg) == {"side": "left", "scale": 1.3}       # и „Side“, и „volume “ с интервал са непознати
    assert set(cfg) == set(config.DEFAULTS)


def test_load_readme_examples(settings_file):
    """Примерите от README: „side“, „scale“, „wander“, „hide_in_fullscreen“."""
    settings_file.write_text('{"side": "left", "scale": 1.3, "wander": false, "hide_in_fullscreen": false}',
                             encoding="utf-8")
    assert _changed(config.load(settings_file)) == {"side": "left", "scale": 1.3, "wander": False,
                                                    "hide_in_fullscreen": False}


@pytest.mark.parametrize("raw", [
    b"",                                               # празен файл (прекъснат запис)
    b'{"side": "left",}',                              # излишна запетая – най-честата грешка при писане на ръка
    b'{"side": "left"',                                # отрязан файл
    b"{'side': 'left'}",                               # единични кавички
    b'{\n  // my note\n  "side": "left"\n}',           # коментар
    b"side = left",                                    # изобщо не е JSON
    '{"name": "Мила"}'.encode("cp1251"),               # кирилица, записана в Windows-1251
    '{"side": "left"}'.encode("utf-16"),               # записан от PowerShell с „>“ (UTF-16)
    b"\x00\x01\x02\xff\xfe",                           # двоичен боклук
], ids=["empty", "trailing-comma", "truncated", "single-quotes", "comment", "not-json", "cp1251", "utf-16", "binary"])
def test_load_bad_file_falls_back_to_defaults(settings_file, raw):
    settings_file.write_bytes(raw)
    assert config.load(settings_file) == config.DEFAULTS


@pytest.mark.parametrize("text", ['["side", "left"]', '"left"', "42", "null", "true"])
def test_load_json_that_is_not_an_object_is_ignored(settings_file, text):
    settings_file.write_text(text, encoding="utf-8")
    assert config.load(settings_file) == config.DEFAULTS


def test_load_path_that_is_a_folder(tmp_path):
    assert config.load(tmp_path) == config.DEFAULTS


def test_load_file_saved_with_utf8_bom(settings_file):
    settings_file.write_bytes(b"\xef\xbb\xbf" + '{"side": "left", "discord_me": "Alex"}'.encode("utf-8"))
    assert _changed(config.load(settings_file)) == {"side": "left", "discord_me": "Alex"}


def test_load_unicode_values(settings_file):
    wanted = {"name": "Мила 🌸", "wake_words": ["мила", "mila", "милка"], "discord_me": "Пешо ✨"}
    settings_file.write_text(json.dumps(wanted, ensure_ascii=False), encoding="utf-8")
    assert _changed(config.load(settings_file)) == wanted
    settings_file.write_text(json.dumps(wanted, ensure_ascii=True), encoding="ascii")     # същото, но с \uXXXX
    assert _changed(config.load(settings_file)) == wanted


def test_load_never_changes_the_defaults(settings_file):
    snapshot = copy.deepcopy(config.DEFAULTS)
    settings_file.write_text(json.dumps({"wake_words": ["мила"], "pos": [1, 2], "side": "left"}), encoding="utf-8")
    cfg = config.load(settings_file)
    cfg["side"] = "right"
    cfg["нов ключ"] = 1
    assert config.DEFAULTS == snapshot


def test_save_defaults_writes_an_empty_object(settings_file):
    config.save(dict(config.DEFAULTS), settings_file)
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {}


def test_save_writes_only_changed_known_keys(settings_file):
    cfg = dict(config.DEFAULTS, side="left", volume=0.5, pos=[100, -50])
    cfg["непознат ключ"] = "x"
    before = copy.deepcopy(cfg)
    config.save(cfg, settings_file)
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {"side": "left", "volume": 0.5, "pos": [100, -50]}
    assert cfg == before                                         # подаденият речник не се пипа


def test_save_creates_missing_folders(tmp_path):
    target = tmp_path / "нова папка" / "още една" / "settings.json"
    config.save(dict(config.DEFAULTS, side="left"), target)
    assert config.load(target)["side"] == "left"


def test_save_writes_readable_utf8(settings_file):
    config.save(dict(config.DEFAULTS, name="Мила 🌸"), settings_file)
    raw = settings_file.read_bytes()
    assert "Мила 🌸".encode("utf-8") in raw and b"\\u" not in raw     # истински букви, не \uXXXX
    assert not raw.startswith(b"\xef\xbb\xbf")


def test_save_back_to_default_removes_the_key(settings_file):
    config.save(dict(config.DEFAULTS, side="left", scale=2.0), settings_file)
    config.save(dict(config.DEFAULTS, scale=2.0), settings_file)
    assert json.loads(settings_file.read_text(encoding="utf-8")) == {"scale": 2.0}
    assert config.load(settings_file)["side"] == config.DEFAULTS["side"]


def test_failed_save_keeps_the_previous_file(settings_file):
    config.save(dict(config.DEFAULTS, side="left"), settings_file)
    good = settings_file.read_bytes()
    with pytest.raises(TypeError):
        config.save(dict(config.DEFAULTS, pos={1, 2}), settings_file)      # множество не може да стане JSON
    assert settings_file.read_bytes() == good


@pytest.mark.parametrize("changes", [
    {"side": "left"},
    {"scale": 1.3, "wander": False, "hide_in_fullscreen": False},
    {"name": "Мила 🌸", "wake_words": ["мила", "mila", "милка"], "accent": "#FFB7C5"},
    {"pos": [-1500, 220]},                                             # оставена на левия монитор
    {"mic_device": "Microphone (USB Headset - Chat)", "mic_out_device": "", "discord_me": "Alex"},
    {"volume": 0.0, "tts_speed": 1.25, "vad_level": 0, "listen": False, "mic_monitor": False},
    # герой без character.json (с профил името/гласът идват от него и не се пишат – виж test_characters.py)
    {"character": "no_profile_hero", "bg_voice": "woman3", "tts_engine": "piper", "stt_device": "cpu", "llm_port": 8799},
], ids=["one-key", "readme", "unicode", "negative-position", "devices", "zeros-and-false", "strings-and-port"])
def test_save_then_load_round_trip(settings_file, changes):
    """Каквото се запази, това се зарежда – включително 0, False, празен низ и отрицателни координати."""
    cfg = dict(config.DEFAULTS, **changes)
    config.save(cfg, settings_file)
    assert json.loads(settings_file.read_text(encoding="utf-8")) == changes
    assert config.load(settings_file) == cfg


JSON_VALUE = st.one_of(
    st.none(), st.booleans(), st.integers(-10**6, 10**6), st.floats(-1000, 1000, allow_nan=False),
    st.lists(st.sampled_from(["сора", "miko", "мила", "🌸", ""]), max_size=4),
    st.lists(st.sampled_from(list("абвгabc 🌸\"\\/")), max_size=8).map("".join),
)


@settings(max_examples=25, **PROPERTY)
@given(st.dictionaries(st.sampled_from(sorted(config.DEFAULTS)), JSON_VALUE, max_size=8))
def test_save_then_load_round_trip_property(scratch_settings, changes):
    # load нарочно пропуска стойности от грешен тип – оставяме само вярно типизираните
    changes = {k: v for k, v in changes.items() if config.type_ok(config.DEFAULTS[k], v)}
    cfg = dict(config.DEFAULTS, **changes)
    config.save(cfg, scratch_settings)
    assert config.load(scratch_settings) == cfg
    assert set(json.loads(scratch_settings.read_text(encoding="utf-8"))) <= set(changes)


# ---------------------------------------------------------------- PIXIE_DATA и логът (в отделно копие на модула)

def _fresh_config(monkeypatch, data_dir):
    """Изпълнява pixie/config.py наново под друго име с дадената PIXIE_DATA – истинският модул не се пипа."""
    if data_dir is None:
        monkeypatch.delenv("PIXIE_DATA", raising=False)
    else:
        monkeypatch.setenv("PIXIE_DATA", str(data_dir))
    spec = importlib.util.spec_from_file_location("pixie_config_probe", config.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def clean_logger():
    """Логерът „pixie“ без закачени файлове; накрая всичко се връща, а отворените файлове се затварят."""
    log = logging.getLogger("pixie")
    saved, level = list(log.handlers), log.level
    for h in saved:
        log.removeHandler(h)
    yield log
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    for h in saved:
        log.addHandler(h)
    log.setLevel(level)


def test_pixie_data_moves_the_data_folder(monkeypatch, tmp_path):
    data = tmp_path / "моите данни"
    fresh = _fresh_config(monkeypatch, data)
    assert fresh.DATA == data and fresh.ROOT == config.ROOT
    fresh.save(dict(fresh.DEFAULTS, side="left"))                # без път → в PIXIE_DATA
    assert json.loads((data / "settings.json").read_text(encoding="utf-8")) == {"side": "left"}
    assert fresh.load()["side"] == "left"
    assert config.DATA != data                                   # истинският модул не е засегнат


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_without_pixie_data_the_folder_is_next_to_the_code(monkeypatch, value):
    assert _fresh_config(monkeypatch, value).DATA == config.ROOT / "data"


def test_setup_logging_writes_utf8_into_the_data_folder(monkeypatch, tmp_path, clean_logger):
    fresh = _fresh_config(monkeypatch, tmp_path)
    log = fresh.setup_logging()
    assert log is clean_logger and log.level == logging.INFO
    handler, = log.handlers
    assert isinstance(handler, RotatingFileHandler)
    logging.getLogger("pixie.pc").info("Отварям „Дискорд“ 🌸 – готово")
    handler.flush()
    log_file = tmp_path / "logs" / "pixie.log"
    assert os.path.samefile(handler.baseFilename, log_file)
    line, = [ln for ln in log_file.read_bytes().decode("utf-8").splitlines() if "Отварям" in ln]
    assert "INFO" in line and "pixie.pc" in line and line.endswith("Отварям „Дискорд“ 🌸 – готово")


def test_setup_logging_is_idempotent(monkeypatch, tmp_path, clean_logger):
    fresh = _fresh_config(monkeypatch, tmp_path)
    first = fresh.setup_logging()
    handlers = list(first.handlers)
    assert fresh.setup_logging(logging.DEBUG) is first           # второто извикване не добавя нищо…
    assert first.handlers == handlers and len(handlers) == 1
    assert first.level == logging.INFO                           # …и не сменя нивото
    first.info("само веднъж")
    handlers[0].flush()
    assert (tmp_path / "logs" / "pixie.log").read_text(encoding="utf-8").count("само веднъж") == 1


def test_setup_logging_level_and_bounded_file(monkeypatch, tmp_path, clean_logger):
    fresh = _fresh_config(monkeypatch, tmp_path / "дълбоко" / "вътре")
    log = fresh.setup_logging(logging.DEBUG)
    handler, = log.handlers
    log.debug("подробност")
    handler.flush()
    text = (tmp_path / "дълбоко" / "вътре" / "logs" / "pixie.log").read_text(encoding="utf-8")
    assert any("DEBUG" in ln and ln.endswith("подробност") for ln in text.splitlines())
    assert 0 < handler.maxBytes <= 50 * 1024 * 1024 and handler.backupCount >= 1     # логът не пълни диска


# ================================================================ tools/slice_art: рязане на листовете с картинки

BODY = (143, 211, 244, 255)
WHITE = (255, 255, 255, 255)
GREY = (128, 128, 128, 255)
GREEN = (40, 200, 90, 255)
CLEAR = (0, 0, 0, 0)
ACCENT = (230, 60, 60, 255)
CELL_COLORS = [(230, 60, 60, 255), (60, 170, 60, 255), (60, 90, 230, 255), (220, 170, 40, 255), (170, 60, 200, 255),
               (40, 180, 190, 255)]
SHEET_NAMES = ["idle", "blink", "talk", "listen", "think", "happy"]
WALK_NAMES = ["walk_0", "walk_1", "walk_2", "walk_3"]


def _figure(size=(60, 40), box=(20, 10, 39, 29), bg=WHITE, fill=BODY) -> Image.Image:
    """Малка картинка с едно правоъгълно „човече“ (box включва и двата си края)."""
    img = Image.new("RGBA", size, bg)
    ImageDraw.Draw(img).rectangle(box, fill=fill)
    return img


def _alpha(img) -> np.ndarray:
    return np.array(img.convert("RGBA"))[:, :, 3]


def _silhouette(shape, *boxes) -> np.ndarray:
    """Силует (алфа канал): 255 в правоъгълниците (y0, x0, y1, x1), 0 другаде."""
    a = np.zeros(shape, dtype=np.uint8)
    for y0, x0, y1, x1 in boxes:
        a[y0:y1, x0:x1] = 255
    return a


@pytest.mark.parametrize("bg", [WHITE, GREY, (0, 0, 0, 255), (250, 247, 242, 255), GREEN],
                         ids=["white", "grey", "black", "off-white", "green-screen"])
def test_remove_background_plain_colour(bg):
    """Едноцветният фон изчезва, а героят остава пиксел по пиксел същият."""
    src = _figure(bg=bg)
    out = slice_art.remove_background(src)
    a = np.array(out)
    inside = np.zeros((40, 60), dtype=bool)
    inside[10:30, 20:40] = True
    assert out.mode == "RGBA" and out.size == src.size
    assert (a[inside] == BODY).all() and (a[~inside, 3] == 0).all()
    assert src.getpixel((0, 0)) == bg                              # подадената картинка не се пипа


def test_remove_background_leaves_a_transparent_sheet_alone():
    src = _figure(bg=CLEAR)
    ImageDraw.Draw(src).rectangle((24, 14, 29, 19), fill=WHITE)    # бяло петно вътре в героя
    assert np.array_equal(np.array(slice_art.remove_background(src)), np.array(src))


def test_remove_background_tolerates_noise_and_a_soft_vignette():
    """„Бялото“ на ChatGPT не е идеално: има шум и леко потъмнява към ъглите (в рамките на допуска)."""
    rng = np.random.default_rng(20261216)
    yy, xx = np.mgrid[0:80, 0:120]
    shade = 255 - (np.hypot(yy - 40, xx - 60) / np.hypot(40, 60) * 14).astype(int)       # 255 в средата, 241 в ъглите
    a = np.full((80, 120, 4), 255, dtype=np.uint8)
    a[:, :, :3] = (shade[:, :, None] - rng.integers(0, 8, (80, 120, 3))).clip(0, 255)
    a[20:60, 45:75] = BODY
    out = np.array(slice_art.remove_background(Image.fromarray(a)))
    assert int((out[:, :, 3] > 0).sum()) == 40 * 30 and (out[20:60, 45:75] == BODY).all()


def test_remove_background_keeps_enclosed_background_colour():
    """Маха се само фонът, свързан с краищата: бялото вътре в героя (очи, риза) остава."""
    src = _figure(box=(10, 5, 49, 34))
    ImageDraw.Draw(src).rectangle((25, 15, 34, 24), fill=WHITE)
    a = np.array(slice_art.remove_background(src))
    assert (a[15:25, 25:35] == WHITE).all() and a[0, 0, 3] == 0 and a[20, 12, 3] == 255


def test_remove_background_figure_touching_the_edge_stays():
    a = np.array(slice_art.remove_background(_figure(box=(20, 10, 39, 39))))       # стъпил е на долния ръб
    assert (a[10:40, 20:40, 3] == 255).all() and int((a[:, :, 3] > 0).sum()) == 30 * 20


@pytest.mark.parametrize("delta,tol,removed", [(28, 28, True), (29, 28, False), (29, 40, True)],
                         ids=["at-the-limit", "just-over", "wider-tolerance"])
def test_remove_background_tolerance_boundary(delta, tol, removed):
    """Допускът е включително: цвят на 28 от фона е фон, на 29 вече не е (освен при по-голям допуск)."""
    src = Image.new("RGBA", (40, 30), (200, 200, 200, 255))
    ImageDraw.Draw(src).rectangle((0, 10, 39, 19), fill=(200 - delta, 200, 200, 255))     # лента от край до край
    a = np.array(slice_art.remove_background(src, tol=tol))
    assert bool(a[15, 20, 3] == 0) is removed
    assert a[0, 0, 3] == 0 and a[29, 39, 3] == 0


@pytest.mark.parametrize("mode", ["RGB", "P", "L"])
def test_remove_background_accepts_images_without_alpha(mode):
    """Лист, записан без прозрачност, с палитра или сив – пак излиза RGBA с махнат фон."""
    out = slice_art.remove_background(_figure().convert(mode))
    a = np.array(out)
    assert out.mode == "RGBA" and a[0, 0, 3] == 0 and (a[10:30, 20:40, 3] == 255).all()


def test_remove_background_blank_sheet_becomes_fully_transparent():
    out = slice_art.remove_background(Image.new("RGBA", (30, 20), WHITE))
    assert not _alpha(out).any() and slice_art.trim(out) is None


def _corners(alpha, count=4) -> Image.Image:
    """Плътна бяла картинка, на която първите count ъгъла имат дадената прозрачност."""
    img = Image.new("RGBA", (10, 8), WHITE)
    for xy in [(0, 0), (9, 0), (0, 7), (9, 7)][:count]:
        img.putpixel(xy, (0, 0, 0, alpha))
    return img


@pytest.mark.parametrize("img,expected", [
    (Image.new("RGBA", (10, 8), CLEAR), True),
    (Image.new("RGBA", (10, 8), WHITE), False),
    (Image.new("RGB", (10, 8), "white"), False),
    (_corners(0), True),                       # плътна среда, прозрачни ъгли
    (_corners(19), True),                      # почти прозрачни ъгли (под прага)
    (_corners(20), False),
    (_corners(0, count=3), False),             # единият ъгъл е плътен
    (Image.new("RGBA", (1, 1), CLEAR), True),
], ids=["transparent", "opaque", "rgb-file", "clear-corners", "alpha-19", "alpha-20", "one-solid-corner", "one-pixel"])
def test_has_alpha(img, expected):
    assert slice_art.has_alpha(img) is expected


def test_trim_crops_to_the_visible_pixels():
    src = _figure(bg=CLEAR)
    out = slice_art.trim(src)
    assert out.size == (20, 20) and (np.array(out) == BODY).all() and src.size == (60, 40)


def test_trim_empty_image_is_none():
    assert slice_art.trim(Image.new("RGBA", (16, 16), CLEAR)) is None


def test_trim_ignores_faint_pixels():
    """Алфа до 12 е остатък от махането на фона и не разширява кадъра; 13 вече се брои."""
    img = Image.new("RGBA", (20, 20), CLEAR)
    img.putpixel((2, 3), (255, 0, 0, 12))
    assert slice_art.trim(img) is None
    img.putpixel((10, 11), (255, 0, 0, 13))
    img.putpixel((14, 15), BODY)
    assert slice_art.trim(img).size == (5, 5)                      # от (10, 11) до (14, 15)
    assert slice_art.trim(img, alpha_min=0).size == (13, 13)       # с по-нисък праг влиза и бледият пиксел


def test_trim_full_image_and_single_pixel():
    assert slice_art.trim(Image.new("RGBA", (7, 9), BODY)).size == (7, 9)
    dot = Image.new("RGBA", (7, 9), CLEAR)
    dot.putpixel((6, 8), BODY)
    assert slice_art.trim(dot).size == (1, 1)


def _numbered_sheet(cols, rows, cw, ch) -> Image.Image:
    """Лист, в който клетка № i е запълнена с цвят (i + 1, 0, 0)."""
    img = Image.new("RGBA", (cols * cw, rows * ch))
    d = ImageDraw.Draw(img)
    for i in range(cols * rows):
        r, c = divmod(i, cols)
        d.rectangle((c * cw, r * ch, (c + 1) * cw - 1, (r + 1) * ch - 1), fill=(i + 1, 0, 0, 255))
    return img


def _rebuilt(parts, cols, rows) -> np.ndarray:
    return np.vstack([np.hstack([np.array(p) for p in parts[r * cols:(r + 1) * cols]]) for r in range(rows)])


@pytest.mark.parametrize("cols,rows,cw,ch", [(3, 2, 512, 512), (4, 1, 384, 512), (1, 1, 300, 200)],
                         ids=["sheet-3x2", "walk-4x1", "single"])
def test_cells_come_in_reading_order(cols, rows, cw, ch):
    """3×2 (sheet.png) и 4×1 (walk.png): клетките идват ред по ред, отляво надясно, всяка с точния си размер."""
    parts = slice_art.cells(_numbered_sheet(cols, rows, cw, ch), cols, rows)
    assert [p.size for p in parts] == [(cw, ch)] * (cols * rows)
    assert [p.getpixel((0, 0))[0] for p in parts] == list(range(1, cols * rows + 1))
    assert [p.getpixel((cw - 1, ch - 1))[0] for p in parts] == list(range(1, cols * rows + 1))


def test_cells_cover_a_sheet_that_does_not_divide_evenly():
    """1000×700 на 3×2: няма изгубени или двойно взети пиксели."""
    src = Image.fromarray(np.random.default_rng(7).integers(0, 256, (700, 1000, 4), dtype=np.uint8))
    parts = slice_art.cells(src, 3, 2)
    assert [p.size for p in parts] == [(333, 350), (333, 350), (334, 350)] * 2
    assert np.array_equal(_rebuilt(parts, 3, 2), np.array(src))


@settings(max_examples=40, **PROPERTY)
@given(st.integers(1, 6), st.integers(1, 4), st.integers(0, 90), st.integers(0, 60))
def test_cells_tiling_property(cols, rows, extra_w, extra_h):
    """Каквито и да са размерите: клетките покриват листа точно веднъж и се различават най-много с пиксел."""
    w, h = cols + extra_w, rows + extra_h
    src = Image.fromarray(np.random.default_rng(w * 1000 + h).integers(0, 256, (h, w, 4), dtype=np.uint8))
    parts = slice_art.cells(src, cols, rows)
    assert len(parts) == cols * rows and np.array_equal(_rebuilt(parts, cols, rows), np.array(src))
    widths, heights = {p.size[0] for p in parts}, {p.size[1] for p in parts}
    assert max(widths) - min(widths) <= 1 and max(heights) - min(heights) <= 1


PERSON = _silhouette((200, 160), (40, 60, 120, 100), (120, 66, 160, 94), (60, 100, 80, 120))    # тяло, крака, ръка
REAL_OFFSET = slice_art._offset


def _shifted(a, dx, dy):
    return np.roll(np.roll(a, dy, axis=0), dx, axis=1)


@pytest.mark.parametrize("dx,dy", [(0, 0), (6, 0), (0, -8), (10, -4), (-12, 14), (36, -36)])
def test_offset_finds_a_known_shift(dx, dy):
    """Кадърът е изместен с (dx, dy) → връща обратното изместване, което го слага върху образеца."""
    assert slice_art._offset(PERSON, _shifted(PERSON, dx, dy)) == (-dx, -dy)


@pytest.mark.parametrize("dx,dy", [(1, 0), (0, 3), (7, -9)])
def test_offset_odd_shift_is_within_a_pixel(dx, dy):
    """Търси се на половин резолюция, затова нечетно изместване се намира с точност до един пиксел."""
    got = slice_art._offset(PERSON, _shifted(PERSON, dx, dy))
    assert abs(got[0] + dx) <= 1 and abs(got[1] + dy) <= 1 and got[0] % 2 == 0 and got[1] % 2 == 0


def test_offset_stays_inside_the_search_window():
    """Изместване извън прозореца за търсене (±36 px) не се „намира“ – резултатът остава на ръба му."""
    assert slice_art._offset(PERSON, _shifted(PERSON, 38, 0)) == (-36, 0)
    assert slice_art._offset(PERSON, _shifted(PERSON, 6, 0), search=2) == (-4, 0)


def test_offset_bottom_region_aligns_by_the_feet():
    """Наведена поза: целият силует „тегли“ към торса, а долната част (краката) казва, че кадърът си е на място."""
    standing = _silhouette((200, 160), (40, 60, 120, 100), (120, 60, 160, 100))
    leaning = _silhouette((200, 160), (40, 76, 120, 116), (120, 60, 160, 100))        # торсът е с 16 px надясно
    assert slice_art._offset(standing, leaning, region=1.0) == (-16, 0)
    assert slice_art._offset(standing, leaning, region=0.3) == (0, 0)


def test_offset_prefers_no_shift_among_equally_good_ones():
    narrow = _silhouette((200, 160), (40, 60, 160, 100))
    wide = _silhouette((200, 160), (40, 40, 160, 120))             # същият център, по 20 px по-широк от всяка страна
    assert slice_art._offset(narrow, wide) == (0, 0)


BLOB = st.lists(st.tuples(st.integers(16, 40), st.integers(16, 40), st.integers(4, 12), st.integers(4, 12)),
                min_size=1, max_size=3)


@settings(max_examples=30, **PROPERTY)
@given(BLOB, st.integers(-6, 6), st.integers(-6, 6))
def test_offset_recovers_any_even_shift_property(boxes, half_dx, half_dy):
    """Произволен силует, изместен с четен брой пиксели (до ±12) – изместването се намира точно."""
    ref = _silhouette((64, 64), *[(y, x, y + h, x + w) for y, x, h, w in boxes])
    dx, dy = 2 * half_dx, 2 * half_dy
    assert slice_art._offset(ref, _shifted(ref, dx, dy), search=6) == (-dx, -dy)


def _pose(width=30, height=100, body_at=0, body_h=100, extras=()) -> Image.Image:
    """Изрязан кадър: тяло 30 px широко, стъпило долу, плюс добавки (x, y, w, h) в друг цвят – ръка, коса…"""
    img = Image.new("RGBA", (width, height), CLEAR)
    d = ImageDraw.Draw(img)
    d.rectangle((body_at, height - body_h, body_at + 29, height - 1), fill=BODY)
    for x, y, w, h in extras:
        d.rectangle((x, y, x + w - 1, y + h - 1), fill=ACCENT)
    return img


def _body_columns(img) -> tuple[int, int]:
    cols = np.where(_alpha(img)[-10] > 12)[0]                      # ред през тялото, под всички добавки
    return int(cols.min()), int(cols.max())


def test_align_one_canvas_same_body_position_feet_on_the_bottom_edge():
    """Различно широки и високи кадри: общо платно, тялото е на едно и също място, всички стъпват долу."""
    frames = [
        ("idle", _pose()),
        ("blink", _pose(width=38, extras=[(30, 6, 8, 10)])),                     # нещо стърчи вдясно
        ("talk", _pose(width=38, body_at=8, extras=[(0, 20, 8, 10)])),           # нещо стърчи вляво
        ("happy", _pose(height=116, extras=[(10, 0, 10, 16)])),                  # вдигната ръка – по-висок кадър
        ("listen", _pose(width=38, body_at=8, extras=[(0, 45, 8, 14)])),         # подравнява се по краката
    ]
    sizes_before = [im.size for _, im in frames]
    out = slice_art.align(frames)
    assert [n for n, _ in out] == ["idle", "blink", "talk", "happy", "listen"]
    assert len({im.size for _, im in out}) == 1 and all(im.mode == "RGBA" for _, im in out)
    assert [im.size for _, im in frames] == sizes_before             # подадените кадри не се пипат
    assert len({_body_columns(im) for _, im in out}) == 1            # героят не „подскача“ между кадрите
    assert all(_alpha(im)[-1].max() == 255 for _, im in out)         # всеки стъпва на последния ред
    union = np.max(np.stack([_alpha(im) for _, im in out]), axis=0)
    ys, xs = np.where(union > 12)
    h, w = union.shape
    assert (xs.min(), ys.min(), w - 1 - xs.max(), h - 1 - ys.max()) == (4, 4, 4, 0)    # поле 4 px, отдолу – нищо
    assert (w, h) == (8 + 30 + 8 + 8, 116 + 4)


def test_align_single_frame_only_gets_the_margins():
    (name, out), = slice_art.align([("sleep", _pose())])
    assert name == "sleep" and out.size == (38, 104)
    assert _body_columns(out) == (4, 33) and _alpha(out)[0].max() == 0


def test_align_shorter_pose_keeps_the_floor():
    """По-нисък кадър (клекнал герой) стои на същия „под“, а не виси във въздуха."""
    out = dict(slice_art.align([("idle", _pose()), ("crouch", _pose(height=74, body_h=74))]))
    assert out["idle"].size == out["crouch"].size == (38, 104)
    top = {n: int(np.where(_alpha(im).max(axis=1) > 12)[0].min()) for n, im in out.items()}
    assert top == {"idle": 4, "crouch": 30}
    assert _alpha(out["crouch"])[-1].max() == 255 and _body_columns(out["crouch"]) == _body_columns(out["idle"])


# ---------------------------------------------------------------- slice_all върху изкуствени листове (без модела)

def _sheet(path, cols, rows, cell=(60, 60), bg=WHITE, heights=(44,), widths=(20,), colors=(BODY,), mode="RGBA"):
    """Изкуствен лист: във всяка клетка едно „човече“, стъпило близо до долния ѝ край (височина 0 = празна)."""
    cw, ch = cell
    img = Image.new("RGBA", (cols * cw, rows * ch), bg)
    d = ImageDraw.Draw(img)
    for i in range(cols * rows):
        r, c = divmod(i, cols)
        h, w = heights[i % len(heights)], widths[i % len(widths)]
        if h:
            x0 = c * cw + (cw - w) // 2
            y1 = (r + 1) * ch - ch // 10
            d.rectangle((x0, y1 - h, x0 + w - 1, y1 - 1), fill=colors[i % len(colors)])
    img.convert(mode).save(path)


def _figure_height(path) -> int:
    ys = np.where(_alpha(Image.open(path)).max(axis=1) > 12)[0]
    return int(ys.max() - ys.min() + 1)


def _body_colour(path) -> tuple:
    im = Image.open(path).convert("RGBA")
    return im.getpixel((im.width // 2, im.height - 10))


def _same_colour(a, b) -> bool:
    return max(abs(x - y) for x, y in zip(a, b)) <= 2


def _frame_files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


@pytest.fixture
def small_target(monkeypatch):
    """По-нисък герой (96 вместо 430 px) и по-тесен прозорец за търсене при подравняването (±8 вместо ±36 px):
    логиката е същата, но тестовете са бързи – изкуствените листове тук не искат по-голямо изместване."""
    monkeypatch.setattr(slice_art, "TARGET_H", 96)
    monkeypatch.setattr(slice_art, "_offset", lambda ref, img, region=1.0, search=18: REAL_OFFSET(ref, img, region, 4))
    return 96


@pytest.mark.parametrize("bg,mode", [(WHITE, "RGBA"), (GREY, "RGBA"), (WHITE, "RGB"), (GREEN, "RGB")],
                         ids=["white", "grey", "white-rgb-file", "green-rgb-file"])
def test_slice_all_opaque_sheet_without_the_model(tmp_path, small_target, bg, mode):
    """Непрозрачен лист и никакъв модел: фонът се маха по цвят, излизат шестте кадъра на общо платно."""
    _sheet(tmp_path / "sheet.png", 3, 2, bg=bg, mode=mode, heights=(44, 44, 44, 38, 41, 50))
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == SHEET_NAMES
    assert all(p == tmp_path / "frames" / f"{n}.png" and p.is_file() for n, p in got.items())
    images = {n: Image.open(p) for n, p in got.items()}
    assert len({im.size for im in images.values()}) == 1 and {im.mode for im in images.values()} == {"RGBA"}
    for n, im in images.items():
        a = _alpha(im)
        assert a[0, 0] == 0 and a[0, -1] == 0 and a[-1].max() == 255, n     # прозрачни горни ъгли, стъпил долу
    assert abs(_figure_height(got["idle"]) - small_target) <= 1
    assert _figure_height(got["happy"]) > _figure_height(got["idle"]) > _figure_height(got["listen"])


def test_slice_all_default_character_height_and_alignment(tmp_path):
    """Без нищо подменено (истинското търсене, истинската височина): героят в първия кадър става 430 px."""
    _sheet(tmp_path / "sheet.png", 3, 2, heights=(44, 0, 0, 0, 0, 44))
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert slice_art.TARGET_H == 430 and list(got) == ["idle", "happy"]
    assert abs(_figure_height(got["idle"]) - 430) <= 1
    assert Image.open(got["idle"]).size == Image.open(got["happy"]).size


def test_slice_all_transparent_walk_sheet(tmp_path, small_target):
    _sheet(tmp_path / "walk.png", 4, 1, cell=(50, 70), bg=CLEAR, heights=(50, 48, 50, 46))
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == WALK_NAMES and len({Image.open(p).size for p in got.values()}) == 1
    assert abs(_figure_height(got["walk_0"]) - small_target) <= 1
    assert _figure_height(got["walk_3"]) < _figure_height(got["walk_0"])


def test_slice_all_sleeping_pose_is_lower(tmp_path, small_target):
    """sleep.png: седналата/спящата е 80% от височината на правата."""
    _sheet(tmp_path / "sleep.png", 1, 1, cell=(100, 100), heights=(60,), widths=(45,))
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == ["sleep"] and abs(_figure_height(got["sleep"]) - round(small_target * 0.8)) <= 1


def test_slice_all_big_icon_is_shrunk_to_256(tmp_path, small_target):
    _sheet(tmp_path / "icon.png", 1, 1, cell=(600, 600), bg=CLEAR, heights=(400,), widths=(300,))
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    icon = Image.open(got["icon"])
    assert list(got) == ["icon"] and icon.size == (192, 256) and icon.mode == "RGBA"     # пропорцията 3:4 е запазена


def test_slice_all_small_icon_is_neither_enlarged_nor_padded(tmp_path, small_target):
    """Малка иконка на бял фон: фонът се маха, а размерът ѝ остава какъвто е (не се мащабира до 96 или 256)."""
    _sheet(tmp_path / "icon.png", 1, 1, cell=(100, 100), heights=(40,), widths=(30,))
    icon = Image.open(slice_art.slice_all(tmp_path, tmp_path / "frames")["icon"])
    assert icon.size == (30, 40) and _same_colour(icon.getpixel((15, 20)), BODY)


def test_slice_all_every_sheet_at_once(tmp_path, small_target):
    _sheet(tmp_path / "sheet.png", 3, 2)
    _sheet(tmp_path / "walk.png", 4, 1, cell=(50, 70), bg=CLEAR, heights=(30,))
    _sheet(tmp_path / "sleep.png", 1, 1, cell=(100, 100), heights=(60,))
    _sheet(tmp_path / "icon.png", 1, 1, cell=(150, 150), heights=(100,), widths=(75,))
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == SHEET_NAMES + WALK_NAMES + ["sleep", "icon"]
    assert _frame_files(tmp_path / "frames") == sorted(f"{n}.png" for n in got)
    # героят е еднакво висок в листа и в ходенето, макар че в оригиналите е различно голям
    assert abs(_figure_height(got["walk_0"]) - _figure_height(got["idle"])) <= 1


def test_slice_all_layout_json_renames_frames_in_place(tmp_path, small_target):
    """layout.json като на Сора: четвъртият кадър е „pout“ вместо „listen“ – сменят се имената, не местата."""
    names = ["idle", "blink", "talk", "pout", "think", "happy"]
    _sheet(tmp_path / "sheet.png", 3, 2, colors=CELL_COLORS)
    (tmp_path / "layout.json").write_text(json.dumps({"sheet": names}), encoding="utf-8")
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == names
    assert all(_same_colour(_body_colour(got[n]), CELL_COLORS[i]) for i, n in enumerate(names))


def test_slice_all_layout_json_only_touches_the_named_sheet(tmp_path, small_target):
    _sheet(tmp_path / "sheet.png", 3, 2)
    _sheet(tmp_path / "walk.png", 4, 1, bg=CLEAR)
    (tmp_path / "layout.json").write_text('{"walk": ["step_a", "step_b", "step_c", "step_d"]}', encoding="utf-8")
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == SHEET_NAMES + ["step_a", "step_b", "step_c", "step_d"]


def test_slice_all_layout_with_fewer_names_drops_the_extra_cells(tmp_path, small_target):
    """Пет имена за шест клетки: последната клетка (каквото и да има в нея) не става кадър."""
    _sheet(tmp_path / "sheet.png", 3, 2, colors=CELL_COLORS)
    (tmp_path / "layout.json").write_text('{"sheet": ["idle", "blink", "talk", "pout", "think"]}', encoding="utf-8")
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == ["idle", "blink", "talk", "pout", "think"]
    assert _frame_files(tmp_path / "frames") == sorted(f"{n}.png" for n in got)


@pytest.mark.parametrize("text", ["{not json", ""], ids=["broken", "empty"])
def test_slice_all_unreadable_layout_json_uses_the_default_names(tmp_path, small_target, text):
    _sheet(tmp_path / "sheet.png", 3, 2)
    (tmp_path / "layout.json").write_text(text, encoding="utf-8")
    assert list(slice_art.slice_all(tmp_path, tmp_path / "frames")) == SHEET_NAMES


def test_slice_all_empty_cell_is_skipped_without_shifting_names(tmp_path, small_target):
    _sheet(tmp_path / "sheet.png", 3, 2, heights=(44, 0, 44, 38, 41, 50), colors=CELL_COLORS)
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == ["idle", "talk", "listen", "think", "happy"]                 # „blink“ липсва
    assert _same_colour(_body_colour(got["talk"]), CELL_COLORS[2])                   # а „talk“ си е третата клетка


def test_slice_all_blank_sheet_gives_nothing(tmp_path, small_target):
    Image.new("RGBA", (90, 60), WHITE).save(tmp_path / "sheet.png")
    assert slice_art.slice_all(tmp_path, tmp_path / "frames") == {}
    assert _frame_files(tmp_path / "frames") == []


def test_slice_all_default_output_folder(tmp_path, small_target):
    _sheet(tmp_path / "sleep.png", 1, 1, cell=(100, 100), heights=(60,))
    assert slice_art.slice_all(tmp_path) == {"sleep": tmp_path / "frames" / "sleep.png"}


def test_slice_all_twice_gives_identical_files(tmp_path, small_target):
    _sheet(tmp_path / "sheet.png", 3, 2, heights=(44, 44, 44, 38, 41, 50))
    first = {n: p.read_bytes() for n, p in slice_art.slice_all(tmp_path, tmp_path / "frames").items()}
    second = {n: p.read_bytes() for n, p in slice_art.slice_all(tmp_path, tmp_path / "frames").items()}
    assert first == second and len(first) == 6


def test_slice_all_sheet_size_not_divisible_by_the_grid(tmp_path, small_target):
    img = Image.new("RGBA", (200, 131), WHITE)
    d = ImageDraw.Draw(img)
    for i in range(6):
        r, c = divmod(i, 3)
        d.rectangle((c * 66 + 23, r * 65 + 10, c * 66 + 42, r * 65 + 54), fill=BODY)       # 20×45 във всяка клетка
    img.save(tmp_path / "sheet.png")
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert list(got) == SHEET_NAMES and len({Image.open(p).size for p in got.values()}) == 1
    assert all(abs(_figure_height(p) - small_target) <= 1 for p in got.values())


def _pretend_model_exists(monkeypatch, tmp_path, matte):
    model = tmp_path / "isnetis.onnx"
    model.write_bytes(b"not a real model")
    monkeypatch.setattr(slice_art, "MATTE_MODEL", model)
    monkeypatch.setattr(slice_art, "matte", matte)


def test_slice_all_uses_the_model_only_for_opaque_sheets(tmp_path, monkeypatch, small_target):
    """Има ли модел: непрозрачният лист минава през него клетка по клетка, прозрачният – изобщо не."""
    calls = []

    def fake_matte(cell):
        calls.append(cell.size)
        return slice_art.remove_background(cell)
    _pretend_model_exists(monkeypatch, tmp_path, fake_matte)
    art = tmp_path / "art"
    art.mkdir()
    _sheet(art / "sheet.png", 3, 2)
    _sheet(art / "walk.png", 4, 1, cell=(50, 70), bg=CLEAR)
    got = slice_art.slice_all(art, art / "frames")
    assert calls == [(60, 60)] * 6
    assert list(got) == SHEET_NAMES + WALK_NAMES


def test_slice_all_falls_back_to_colour_when_the_model_sees_no_character(tmp_path, monkeypatch, small_target):
    """Моделът връща празна маска (не е познал героя) → фонът се маха по цвят и кадрите пак излизат."""
    _pretend_model_exists(monkeypatch, tmp_path, lambda cell: Image.new("RGBA", cell.size, CLEAR))
    art = tmp_path / "art"
    art.mkdir()
    _sheet(art / "sheet.png", 3, 2, colors=CELL_COLORS)
    got = slice_art.slice_all(art, art / "frames")
    assert list(got) == SHEET_NAMES
    assert abs(_figure_height(got["idle"]) - small_target) <= 1
    assert _same_colour(_body_colour(got["happy"]), CELL_COLORS[5])
