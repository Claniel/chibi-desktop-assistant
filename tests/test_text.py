"""Текст: името, числата, транслитерацията, изреченията."""

import pytest

from pixie.config import DEFAULTS
from pixie.text import find_number, norm, ordinal, phonetic, sentences, similar, split_wake, split_wake_raw

WAKE = ["сора", "sora", "сорa", "сура", "сорра", "соро", "зора", "sorah", "soura"]
NAME_WORDS = DEFAULTS["wake_words"]


@pytest.mark.parametrize("text,heard,rest", [
    ("Сора, отвори ютуб", True, "отвори ютуб"),
    ("сора отвори ютуб", True, "отвори ютуб"),
    ("Сора.", True, ""),
    ("Сора?", True, ""),
    ("Ей, Сора, колко е часът?", True, "колко е часът"),
    ("Хей Сора пусни музика", True, "пусни музика"),
    ("Sora, open YouTube", True, "open youtube"),
    ("Сура, потърси времето", True, "потърси времето"),
    ("Сорa колко е часът", True, "колко е часът"),
    ("Окей Сора спри", True, "спри"),
    ("отвори ютуб", False, "отвори ютуб"),
    ("сортирай файловете", False, "сортирай файловете"),
    ("тя е от софия", False, "тя е от софия"),
    ("сорт на ябълки", False, "сорт на ябълки"),
    ("сорос пак е в новините", False, "сорос пак е в новините"),
    ("днес говорих със сора", False, "днес говорих със сора"),  # името не е в началото → не е обръщение
    ("", False, ""),
    ("ехо", False, "ехо"),
    ("Хора, елате", False, "хора елате"),
])
def test_split_wake(text, heard, rest):
    h, r = split_wake(text, WAKE)
    assert h is heard
    if heard:
        assert r == rest


def test_split_wake_raw_keeps_case():
    h, r = split_wake_raw("Сора, напиши Здравей, Мария!", WAKE)
    assert h and r == "напиши Здравей, Мария!"
    h, r = split_wake_raw("Ей Сора: Отвори YouTube", WAKE)
    assert h and r == "Отвори YouTube"


@pytest.mark.parametrize("text,n", [
    ("5", 5), ("пет", 5), ("двайсет", 20), ("двадесет и пет", 25), ("двайсет и пет", 25), ("сто", 100),
    ("сто и двайсет", 120), ("половин", 0.5), ("пет и половина", 5.5), ("2,5", 2.5), ("едно", 1),
    ("единайсет", 11), ("четиридесет и две", 42), ("шейсет", 60), ("деветдесет и девет", 99),
    ("ten", 10), ("на 30", 30), ("нищо", None), ("", None),
])
def test_numbers(text, n):
    assert find_number(text) == n


@pytest.mark.parametrize("text,n", [
    ("първия", 1), ("втория", 2), ("третата", 3), ("последния", -1), ("номер 4", 4), ("номер пет", 5),
    ("резултат 2", 2), ("десетия", 10), ("second", 2), ("нищо", None),
])
def test_ordinal(text, n):
    assert ordinal(text) == n


@pytest.mark.parametrize("a,b,ok", [
    ("стийм", "Steam", True), ("дискорд", "Discord", True), ("спотифай", "Spotify", True),
    ("ютуб", "youtube", True), ("обс", "OBS", True), ("роблокс", "Roblox", True), ("хром", "Steam", False),
    ("калкулатор", "Discord", False), ("пейнт", "Paint", True), ("едж", "Edge", True),
])
def test_similar(a, b, ok):
    assert (similar(a, b) >= 78) is ok, (phonetic(a), phonetic(b), similar(a, b))


def test_norm():
    assert norm("  Здравей,   СВЯТ!! ") == "здравей свят"
    assert norm("example.com/path") == "example.com/path"
    assert norm("Е-мейл") == "е-мейл"


def test_sentences_split_long_text():
    text = "Първо изречение. Второ изречение! " + ("дума, " * 80) + "край."
    parts = sentences(text, max_len=120)
    assert parts[0] == "Първо изречение."
    assert parts[1] == "Второ изречение!"
    assert all(len(p) <= 121 for p in parts)
    assert "".join(parts).replace(" ", "").endswith("край.")


def test_sentences_empty():
    assert sentences("") == []
    assert sentences("   \n  ") == []


@pytest.mark.parametrize("text,heard,rest", [
    ("Пикси, отвори ютуб", True, "отвори ютуб"),
    ("пикси отвори ютуб", True, "отвори ютуб"),
    ("Хей Пикси пусни музика", True, "пусни музика"),
    ("Пикси.", True, ""),
    ("Pixie, open YouTube", True, "open youtube"),
    ("попълни пиксито", False, ""),
    ("отвори ютуб", False, ""),
    ("Планета Земя", False, ""),
    ("блок с бележки", False, ""),
])
def test_default_name_wake(text, heard, rest):
    h, r = split_wake(text, NAME_WORDS)
    assert h is heard, (text, r)
    if heard:
        assert r == rest



@pytest.mark.parametrize("text,heard,rest", [
    ("Какво правиш, Пикси?", True, "какво правиш"),
    ("колко е часът пикси", True, "колко е часът"),
    ("отвори ютуб пикси моля", True, "отвори ютуб"),
    ("Пикси е готина", False, ""),          # 3 думи, но името е в началото без команда → обработва се от началото
    ("това е празен пикси", True, "това е празен"),   # рядко, но приемливо
    ("ей пикси", True, ""),
    ("ще попълня пиксито", False, ""),
])
def test_name_at_end(text, heard, rest):
    h, r = split_wake(text, NAME_WORDS)
    if text == "Пикси е готина":
        assert h and r == "е готина"
        return
    assert h is heard, (text, r)
    if heard:
        assert r == rest


def test_split_wake_raw_name_at_end_keeps_case():
    h, r = split_wake_raw("Какво правиш, Пикси?", NAME_WORDS)
    assert h and r == "Какво правиш?"
