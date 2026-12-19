"""Договорът между документацията, настройките и кода.

Каквото README.md и помощният текст обещават – командният двигател го разбира. Каквото двигателят и езиковият
модел могат да поискат – асистентът има с какво да го изпълни. Каквото кодът чете от настройките – го има в
config.DEFAULTS. Каквото тя казва и показва – е на чист български. И в кода няма „невидими“ изненади.

Всичко тук е статично (четем кода с ast) или с чисти функции: без микрофон, звук, клавиши, прозорци и интернет.
Модулите, които в момента се пренаписват (assistant, llm, speak, listen, stt), само се ЧЕТАТ – не се зареждат
в този процес и нищо от тях не се пуска. Проверката „зарежда се без странични ефекти“ става в отделен процес."""

from __future__ import annotations

import ast
import codecs
import functools
import importlib.metadata as metadata
import json
import os
import re
import string
import subprocess
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from pixie import commands, config, pc
from pixie.commands import parse
from pixie.config import DEFAULTS
from pixie.text import norm, phonetic, split_wake, split_wake_raw, translit

# hypothesis пази кеш на диска – нека е при данните на тестовете, а не в корена на проекта
os.environ.setdefault("HYPOTHESIS_STORAGE_DIRECTORY", str(config.DATA / "hypothesis"))
try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:                      # без hypothesis се пропускат само няколкото теста със свойства
    class _NoStrategies:
        def __getattr__(self, _name):
            return lambda *a, **k: self

        def __or__(self, _other):
            return self

    st = _NoStrategies()

    def settings(*_a, **_k):
        return lambda fn: fn

    def given(*_a, **_k):
        def wrap(fn):
            @pytest.mark.skip(reason="няма hypothesis")
            def skipped():
                pass
            skipped.__name__ = fn.__name__
            skipped.__doc__ = fn.__doc__
            return skipped
        return wrap

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "pixie"
NAME = DEFAULTS["name"]
WAKE = DEFAULTS["wake_words"]
OLD_NAME = re.compile(r"(?!)")                  # няма предишно име (нищо не съвпада)
BACKSLASH = chr(92)                             # така в този файл няма нито една двойна наклонена черта
HOLE = "•"                                      # на това място в изречението идва нещо променливо
PROPERTY = dict(derandomize=True, deadline=None, database=None)     # hypothesis: еднакви примери при всяко пускане


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


README = _read(ROOT / "README.bg.md")      # ръководството на български
DEV_NOTES = _read(ROOT / "DEV_NOTES.md")
BG_JS = _read(ROOT / "brave_ext" / "bg.js")
MODULES = sorted(p.name for p in PKG.glob("*.py"))


@functools.lru_cache(maxsize=None)
def _tree(name: str) -> ast.Module | None:
    """Синтактичното дърво на pixie/<name>. None, ако файлът липсва или точно сега не се чете (някой го пише)."""
    try:
        return ast.parse((PKG / name).read_text(encoding="utf-8"), filename=name)
    except (OSError, SyntaxError, ValueError):
        return None


def _trees() -> list[tuple[str, ast.Module]]:
    return [(name, _tree(name)) for name in MODULES if _tree(name) is not None]


def _collect(fn, default):
    """Списъците за parametrize се правят при събирането на тестовете: грешка там не бива да събори целия файл.
    Ако нещо не се прочете, test_static_reading_works го казва на висок глас."""
    try:
        return fn()
    except Exception:
        return default


def _ascii(text: str, limit: int = 40) -> str:
    """Име на тест на латиница („отвори Ютуб“ → otvori_iutub) – чете се и в конзола без кирилица."""
    return re.sub(r"[^A-Za-z0-9.]+", "_", translit(str(text))).strip("_")[:limit] or "x"


def _ids(values, limit: int = 40) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for v in values:
        base = _ascii(v, limit)
        seen[base] = seen.get(base, 0) + 1
        out.append(base if seen[base] == 1 else f"{base}-{seen[base]}")
    return out


def _bug(reason: str):
    return pytest.mark.xfail(strict=True, reason=reason)


def _str(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def _const_texts(node) -> list[str]:
    """Низовете в израз като "а" или ("а" if x else "б")."""
    if isinstance(node, ast.IfExp):
        return _const_texts(node.body) + _const_texts(node.orelse)
    return [node.value] if _str(node) is not None else []


def _hear(said: str):
    """Пътят на една фраза в асистента: маха името, после пита командния двигател. Връща (чу ли името, команда)."""
    heard, rest = split_wake_raw(said, WAKE)
    return heard, (parse(rest, raw=rest) if heard else None)


@pytest.fixture(autouse=True)
def _hands_off(monkeypatch):
    """Предпазител: ако тест оттук по грешка стигне до истински клавиши или до пускане на програма – гърми."""
    def forbidden(*_a, **_k):
        raise AssertionError("тест от test_docs_contract.py посегна към истинския компютър")
    monkeypatch.setattr(pc, "_send", forbidden)
    monkeypatch.setattr(pc.Apps, "launch", staticmethod(forbidden))


@pytest.fixture(scope="module")
def scratch(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("docs_contract")


# ====================================================================== README.md ↔ командният двигател

# Примерите от таблицата „Какво | Пример“ в README.md. Нарочно са преписани тук на ръка: ако README се промени,
# test_readme_command_table_is_unchanged пада и някой трябва да реши какво значи новият пример.
README_EXAMPLES = [
    # (ред от таблицата, пример, намерение, аргументи)
    ("Сайтове", "отвори Ютуб", "open_site", {"url": "https://www.youtube.com"}),
    ("Сайтове", "влез в пощата", "open_site", {"url": "https://mail.google.com"}),
    ("Сайтове", "отвори github.com", "open_site", {"url": "https://github.com"}),
    ("Гугъл", "потърси рецепта за палачинки", "search", {"query": "рецепта за палачинки"}),
    ("Гугъл", "отвори втория резултат", "open_result", {"n": 2}),
    ("Ютуб", "пусни лофи музика в Ютуб", "youtube", {"query": "лофи музика"}),
    ("Четене", "прочети статията", "read", {}),
    ("Четене", "прочети първия резултат", "read_result", {"n": 1}),
    ("Четене", "обобщи страницата", "summarize", {}),
    ("Четене", "стоп", "stop", {}),
    ("Браузър", "надолу", "scroll", {"dir": "down"}),
    ("Браузър", "нагоре", "scroll", {"dir": "up"}),
    ("Браузър", "назад", "back", {}),
    ("Браузър", "презареди", "reload", {}),
    ("Браузър", "нов таб", "tab_new", {}),
    ("Браузър", "затвори браузъра", "browser_close", {}),
    ("Писане", "напиши Здравей, как си?", "type", {"text": "Здравей, как си?"}),
    ("Писане", "натисни ентър", "press", {"key": "Enter"}),
    ("Писане", "копирай", "press", {"key": "Control+c"}),
    ("Програми", "отвори Дискорд", "open_app", {"name": "дискорд"}),
    ("Програми", "пусни Стийм", "open_app", {"name": "стийм"}),
    ("Програми", "отвори калкулатора", "open_app", {"name": "калкулатора"}),
    ("Програми", "затвори Дискорд", "close_app", {"name": "дискорд"}),
    ("Звук", "усили звука", "volume_up", {"step": 10}),
    ("Звук", "намали звука с 20", "volume_down", {"step": 20}),
    ("Звук", "звука на 30", "volume_set", {"level": 30}),
    ("Звук", "спри звука", "mute", {}),
    ("Музика и видео", "пауза", "media_pause", {}),
    ("Музика и видео", "следваща песен", "media_next", {}),
    ("Таймери", "таймер за 5 минути", "timer", {"seconds": 300}),
    ("Таймери", "напомни ми след 10 минути да изключа фурната", "remind", {"seconds": 600, "what": "изключа фурната"}),
    ("Час и дата", "колко е часът", "time", {}),
    ("Час и дата", "коя дата сме", "date", {}),
    ("Самата …", "иди вляво", "pixie_side", {"side": "left"}),
    ("Самата …", "скрий се", "pixie_hide", {}),
    ("Самата …", "заспивай", "pixie_sleep", {}),
    ("Самата …", "събуди се", "pixie_wake", {}),
    ("Самата …", "говори по-бавно", "voice_slower", {}),
    ("Самата …", "изключи се", "pixie_quit", {}),
]
# README обещава „копирай“, а двигателят не го разбира (таблицата commands.COMBOS не се ползва никъде)
COPY_BUG = ("BUG: README (ред „Писане“) обещава „копирай“, но commands.parse(\"копирай\") връща None – "
            "таблицата commands.COMBOS не е вързана към никое правило")
# README_EXAMPLES без известната грешка – за проверките, които градят върху работещите примери
WORKING_EXAMPLES = [(p, i, a) for _row, p, i, a in README_EXAMPLES if p != "копирай"]


def _quoted(text: str) -> list[str]:
    return re.findall(r"„([^“]+)“", text)


def _readme_table(first_header: str) -> list[list[str]]:
    """Редовете (без заглавието) на таблицата от README, чиято първа колона се казва first_header."""
    rows: list[list[str]] = []
    inside = False
    for line in README.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if inside:
                break
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not inside:
            inside = cells[0] == first_header
        elif not set(cells[0]) <= set("-: "):
            rows.append(cells)
    return rows


def _row_label(label: str) -> str:
    """„Самата Пикси“ / „Самата Pixie“ → „Самата …“: името на героя не е част от договора за командите."""
    names = "|".join(re.escape(n) for n in {NAME, *WAKE[:2]})
    return re.sub(rf"(?i)\b(?:{names})\b", "…", label)


def test_readme_command_table_is_unchanged():
    """Ако таблицата с команди в README се промени, списъкът README_EXAMPLES тук трябва да я последва."""
    table = _readme_table("Какво")
    assert table, "в README.md няма таблица „Какво | Пример“"
    promised = [(_row_label(row[0]), phrase) for row in table for phrase in _quoted(row[1])]
    assert promised == [(row, phrase) for row, phrase, _i, _a in README_EXAMPLES]


@pytest.mark.parametrize("phrase,intent,args", [
    pytest.param(p, i, a, id=f"{i}-{_ascii(p, 28)}")
    for _row, p, i, a in README_EXAMPLES])
def test_readme_example_is_understood(phrase, intent, args):
    """Всеки пример от README, казан както README учи („Име, команда“), стига до намерението от своя ред."""
    heard, rest = split_wake_raw(f"{NAME}, {phrase}", WAKE)
    assert heard, f"името {NAME!r} не е чуто"
    assert rest == phrase, "след махането на името командата трябва да остане непокътната"
    cmd = parse(rest, raw=rest)
    assert cmd is not None, f"{phrase!r} не е разбрано"
    assert cmd.intent == intent, f"{phrase!r} → {cmd.intent} {cmd.args}"
    for key, value in args.items():
        assert cmd.args.get(key) == value, f"{phrase!r}: {key}={cmd.args.get(key)!r}, очаквах {value!r}"


@pytest.mark.parametrize("said", ["защо небето е синьо", "знаеш ли някой виц", "дай ми съвет как да уча по-лесно"],
                         ids=["vapros", "vits", "savet"])
def test_readme_everything_else_is_conversation(said):
    """Ред „Разговор“: въпросите, вицовете и съветите не са команди – parse връща None и отговаря моделът."""
    talk = [row for row in _readme_table("Какво") if not _quoted(row[1])]
    assert len(talk) == 1 and all(word in talk[0][1] for word in ("въпроси", "вицове", "съвети")), talk
    heard, cmd = _hear(f"{NAME}, {said}")
    assert heard
    assert cmd is None, f"{said!r} е взето за команда: {cmd}"


@settings(max_examples=150, **PROPERTY)
@given(example=st.sampled_from(WORKING_EXAMPLES), wake=st.sampled_from(WAKE),
       shape=st.sampled_from([str.lower, str.capitalize, str.upper]),
       hello=st.sampled_from(["", "Ей ", "Хей, ", "Окей "]),
       pause=st.sampled_from([", ", " ", "! ", ". ", "? "]),
       polite=st.sampled_from(["", "моля те ", "хайде ", "я ", "сега ", "бързо "]),
       tail=st.sampled_from(["", " моля", " ако обичаш"]), end=st.sampled_from(["", ".", "!", "?"]))
def test_readme_examples_survive_natural_speech(example, wake, shape, hello, pause, polite, tail, end):
    """Примерите от README работят с всяко изписване на името, с „ей“, „моля те“, „ако обичаш“ и с всякаква
    пунктуация от Whisper – човек не говори като таблица."""
    phrase, intent, args = example
    if intent == "type":
        tail = end = ""                 # при „напиши“ всичко след глагола е текст за писане, не учтивост
    said = f"{hello}{shape(wake)}{pause}{polite}{phrase}{tail}{end}"
    heard, cmd = _hear(said)
    assert heard, f"{said!r}: името не е чуто"
    assert cmd is not None and cmd.intent == intent, f"{said!r} → {cmd}"
    for key, value in args.items():
        assert cmd.args.get(key) == value, f"{said!r}: {key}={cmd.args.get(key)!r}, очаквах {value!r}"


# ---------------------------------------------------------------------- README: името, с което я викаш

README_NAME_BUG = ("BUG: README.md още учи потребителя да казва старото име „Сора“ (заглавието, „Сора, отвори Ютуб“, "
                   "„Самата Сора“…), а името по подразбиране и думите за събуждане вече са „Сора“")


def test_readme_addressed_examples_are_heard():
    """Примерите от вида „Име, команда“ в README трябва да работят с името и думите за събуждане от config."""
    examples = re.findall(r"„([А-ЯA-Z][\w]+, [^“]+)“", README)
    if not examples:
        pytest.skip("в README вече няма пример от вида „Име, команда“")
    for said in examples:
        heard, cmd = _hear(said)
        assert heard, f"README учи „{said}“, но това име не събужда асистента (wake_words={WAKE})"
        assert cmd is not None, f"README учи „{said}“, но командата не се разбира"


def test_readme_calls_her_by_the_configured_name():
    """README нарича героя с името от настройките, а не със старото."""
    old = OLD_NAME.findall(README)
    assert not old, f"README.md споменава старото име {len(old)} пъти"
    assert NAME in README, f"README.md никъде не казва, че тя се казва {NAME}"


# ---------------------------------------------------------------------- README: настройките

README_SETTINGS = [("side", "left"), ("scale", 1.3), ("wander", False), ("hide_in_fullscreen", False)]


def test_readme_settings_examples_are_unchanged():
    """Примерите от „Настройки“ в README са тези, които се проверяват тук."""
    found = [(key, json.loads(value)) for key, value in re.findall(r'^- `"(\w+)": ([^`]+)`', README, re.M)]
    assert found == README_SETTINGS


@pytest.mark.parametrize("key,value", README_SETTINGS, ids=[k for k, _ in README_SETTINGS])
def test_readme_settings_example_works(key, value, tmp_path):
    """Примерите от „Настройки“ са истински ключове с допустими стойности и config.load ги прилага."""
    assert key in DEFAULTS, f"README препоръчва ключ {key!r}, какъвто няма в config.DEFAULTS"
    assert type(value) is type(DEFAULTS[key]), \
        f"{key}: в README е {type(value).__name__}, а по подразбиране е {type(DEFAULTS[key]).__name__}"
    assert value != DEFAULTS[key], "примерът трябва да показва промяна, а не стойността по подразбиране"
    assert SPEC[key][1](value), f"{key}={value!r} не е {SPEC[key][0]}"
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({key: value}), encoding="utf-8")
    cfg = config.load(path)
    assert cfg[key] == value
    assert {k: v for k, v in cfg.items() if k != key} == {k: v for k, v in DEFAULTS.items() if k != key}


# ---------------------------------------------------------------------- README: таблицата „Как работи“

def _how(part: str) -> str:
    """Текстът от реда на таблицата „Част | С какво | Товар“ за дадена част; пропуска теста, ако редът го няма."""
    for row in _readme_table("Част"):
        if row[0] == part:
            return " | ".join(row[1:])
    pytest.skip(f"README вече няма ред „{part}“ в таблицата „Как работи“")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9а-я]", "", text.lower())


def test_readme_names_the_configured_whisper_model():
    """Ред „Говор → текст“ казва кой модел наистина се зарежда (stt_model)."""
    assert DEFAULTS["stt_model"] in _how("Говор → текст")


def test_readme_names_the_configured_llm():
    """Ред „Разговор“ казва кой езиков модел наистина се пуска (llm_model)."""
    family = "-".join(DEFAULTS["llm_model"].split("-")[:3])          # gemma-4-E4B-it-Q4_K_M.gguf → gemma-4-E4B
    assert _squash(family) in _squash(_how("Разговор")), f"README не споменава модела {family}"


def test_readme_describes_the_configured_voice():
    """Ред „Глас“ описва двигателя, който наистина говори (tts_engine)."""
    engine = DEFAULTS["tts_engine"]
    known_as = {"bgmtts": ("bgmtts", "глас бг"), "bgmtts2": ("bgmtts", "глас бг"),
                "piper": ("piper",)}.get(engine, (engine,))
    row = _how("Глас").lower()
    assert any(word in row for word in known_as), f"tts_engine={engine!r}, а README казва: {row}"


def test_readme_browser_row_matches_the_code():
    """Ред „Браузър“: каналът от настройките и папката на профила от кода."""
    row = _how("Браузър")
    assert DEFAULTS["browser_channel"] in row.lower()
    assert "`data/browser`" in row and 'DATA / "browser"' in _read(PKG / "browser.py")




def test_readme_llm_idle_minutes_match_config():
    """„спира се сама след N минути тишина“ = llm_idle_unload_s."""
    m = re.search(r"спира се сама след (\d+) минут", README)
    if not m:
        pytest.skip("README вече не казва след колко минути се спира моделът")
    assert int(m.group(1)) * 60 == DEFAULTS["llm_idle_unload_s"]


def test_readme_follow_up_seconds_match_config():
    """„слуша още около N секунди“ – „около“ значи до 3 секунди разлика от follow_up_s."""
    m = re.search(r"слуша още около (\d+) секунди", README)
    if not m:
        pytest.skip("README вече не казва колко секунди слуша след отговор")
    assert abs(int(m.group(1)) - DEFAULTS["follow_up_s"]) <= 3


# ---------------------------------------------------------------------- README: файлове и пускане

def _readme_paths() -> list[str]:
    """Файловете и папките от проекта, които README сочи с `обратни кавички` (data/ се създава при работа)."""
    out = []
    for token in re.findall(r"`([^`\n]+)`", README):
        if re.fullmatch(r"[\w.\-]+(?:[/\x5c][\w.\-]+)*[/\x5c]?", token) \
                and ("/" in token or BACKSLASH in token or "." in token) \
                and not token.startswith("data") and token not in out:
            out.append(token)
    out += [p for p in re.findall(r"python\s+([\w\x5c/.\-]+\.py)", README) if p not in out]
    return out


@pytest.mark.parametrize("path", [
    pytest.param(p, id=_ascii(p), marks=[_bug(
        "BUG: README казва, че кадрите се нарязват в `art/frames/`, но tools/slice_art.py пише в art/<герой>/frames/ "
        "и такава папка няма (същият стар път стои и в ui.tray_icon)")] if p == "art/frames/" else [])
    for p in _readme_paths()])
def test_readme_path_exists(path):
    """Всеки файл или папка от проекта, които README сочи, наистина ги има (моделите – след инсталиране)."""
    if path.replace(BACKSLASH, "/").startswith("models/") and not (ROOT / path.replace(BACKSLASH, "/")).exists():
        pytest.skip("моделите още не са свалени")
    assert (ROOT / path.replace(BACKSLASH, "/")).exists(), f"README сочи {path}, а такова нещо в проекта няма"


def test_readme_run_command_has_an_entry_point():
    """„python -m pixie“ от README: има pixie/__main__.py, който вика main() от pixie/app.py."""
    assert re.search(r"python -m pixie\b", README)
    main_tree, app_tree = _tree("__main__.py"), _tree("app.py")
    assert main_tree is not None and app_tree is not None
    imported = {a.name for n in ast.walk(main_tree)
                if isinstance(n, ast.ImportFrom) and n.module == "app" for a in n.names}
    assert "main" in imported
    assert any(isinstance(n, ast.FunctionDef) and n.name == "main" for n in app_tree.body)


def test_readme_double_click_launcher_starts_the_package():
    """„Двоен клик на Pixie.pyw“: файлът пуска `-m pixie` с pythonw от .venv (без черен прозорец)."""
    assert "`Pixie.pyw`" in README
    tree = ast.parse(_read(ROOT / "Pixie.pyw"))
    words = {n.value for n in ast.walk(tree) if _str(n) is not None}
    assert {"-m", "pixie", "pythonw.exe", ".venv"} <= words


def test_readme_log_path_is_where_logging_writes():
    """„Логът е в data/logs/pixie.log“ – там го пише config.setup_logging."""
    assert "`data/logs/pixie.log`" in README
    setup = next(n for n in _tree("config.py").body if isinstance(n, ast.FunctionDef) and n.name == "setup_logging")
    words = {n.value for n in ast.walk(setup) if _str(n) is not None}
    assert {"logs", "pixie.log"} <= words


# ---------------------------------------------------------------------- README: „Не отваря терминали“

TERMINAL_BUG = ("BUG: README обещава „Не отваря терминали“ (и pc.py: „не пуска команди в терминал“), но pc.BLOCKED "
                "не покрива {0} – Apps.find го намира и „отвори {1}“ би пуснало обвивка с команден ред")


@pytest.mark.parametrize("start_name,spoken", [
    ("Terminal", "терминала"),
    ("Windows PowerShell", "пауършел"),
    ("Command Prompt", "командния ред"),
    ("Git CMD", "гит cmd"),
    ("Registry Editor", "регистъра"),
    ("Git Bash", "гит баш"),
    ("WSL", "wsl"),
], ids=lambda v: _ascii(v))
def test_readme_promise_no_terminals(start_name, spoken, tmp_path):
    """Програма от Start менюто, която дава команден ред, не се намира нито по точното си име, нито както се
    казва на български. (Само Apps.find с измислен списък – нищо не се пуска.)"""
    assert "Не отваря терминали" in README or "терминал" in (pc.__doc__ or "")
    cache = tmp_path / "apps.json"
    cache.write_text(json.dumps([{"name": start_name, "id": "shell"}, {"name": "Calculator", "id": "calc"}]),
                     encoding="utf-8")
    apps = pc.Apps(cache=cache)
    apps.load()
    assert apps.find("калкулатора")["name"] == "Calculator"        # списъкът работи, значи отказът е нарочен
    for said in (start_name, spoken):
        found = apps.find(said)
        assert found is None, f"„{said}“ намира {found['name']!r}"


# ====================================================================== помощният текст (commands.HELP_TEXT)

HELP = commands.HELP_TEXT.format(name=NAME)

# (дума от помощния текст, как би го казал човек, намерение, аргументи)
HELP_CLAIMS = [
    ("сайтове", "отвори нетфликс", "open_site", {"url": "https://www.netflix.com"}),
    ("програми", "пусни пейнт", "open_app", {"name": "пейнт"}),
    ("Гугъл", "потърси в гугъл най-близката аптека", "search", {"query": "най-близката аптека"}),
    ("Ютуб", "пусни ми джаз в ютуб", "youtube", {"query": "джаз"}),
    ("чета", "прочети ми страницата", "read", {}),
    ("обобщавам", "обобщи ми статията", "summarize", {}),
    ("табовете", "превключи на втория таб", "tab_go", {"n": 2}),
    ("звука на Ютуб", "усили видеото до 80", "yt_volume", {"level": 80}),
    ("пиша", "пиши Утре ще вали", "type", {"text": "Утре ще вали"}),
    ("усилвам", "увеличи звука с 15", "volume_up", {"step": 15}),
    ("намалявам", "снижи звука с десет", "volume_down", {"step": 10}),
    ("таймери", "навий таймер за 3 минути", "timer", {"seconds": 180}),
    ("напомняния", "напомни ми след 2 часа да пия вода", "remind", {"seconds": 7200, "what": "пия вода"}),
    ("колко е часът", "колко часа е", "time", {}),
    ("какво има на екрана", "какво има на екрана ми", "screen_look", {}),
    ("бутони", "цъкни на настройки", "ui_click", {"name": "настройки"}),
    ("твоя глас", "слушай само мен", "voice_id", {"do": "on"}),
    ("говорим", "как мина денят ти", None, {}),
]


def test_help_text_has_exactly_the_name_placeholder():
    """В помощния текст се попълва само името – и то от настройките."""
    fields = [field for _lit, field, _spec, _conv in string.Formatter().parse(commands.HELP_TEXT) if field is not None]
    assert fields == ["name"], f"в HELP_TEXT трябва да има само {{name}}, има: {fields}"
    assert "{" not in HELP and "}" not in HELP and NAME in HELP


@pytest.mark.parametrize("claim,said,intent,args", HELP_CLAIMS, ids=_ids(c[1] for c in HELP_CLAIMS))
def test_help_promise_is_kept(claim, said, intent, args):
    """Всяко умение, с което тя се хвали в „какво можеш“, наистина се разбира (и има кой да го изпълни)."""
    assert claim in commands.HELP_TEXT, f"помощният текст вече не споменава „{claim}“ – обнови HELP_CLAIMS"
    cmd = parse(said, raw=said)
    if intent is None:
        assert cmd is None, f"{said!r} е разговор, а е взето за команда: {cmd}"
        return
    assert cmd is not None and cmd.intent == intent, f"{said!r} → {cmd}"
    for key, value in args.items():
        assert cmd.args.get(key) == value, f"{said!r}: {key}={cmd.args.get(key)!r}, очаквах {value!r}"
    assert intent in HANDLERS, f"помощта обещава „{claim}“, но няма Assistant.do_{intent}"


def test_every_help_sentence_part_is_covered_by_a_claim():
    """Ако в помощния текст се появи ново умение, за него трябва да има ред в HELP_CLAIMS."""
    first = commands.HELP_TEXT.split(". ")[0]
    parts = [p for p in re.split(r",\s*да\s+|\s+и\s+просто\s+да\s+", first) if p.strip()]
    assert len(parts) >= 5, parts
    uncovered = [p for p in parts if not any(claim in p for claim, *_ in HELP_CLAIMS)]
    assert not uncovered, f"умения без проверка: {uncovered}"


def test_help_example_is_a_working_command():
    """„…например: Сора, потърси рецепта за палачинки.“ – примерът от помощта, казан дословно, работи."""
    m = re.search(r"\{name\},\s*([^.!?]+)", commands.HELP_TEXT)
    assert m, "в HELP_TEXT няма пример от вида „{name}, команда“"
    heard, cmd = _hear(f"{NAME}, {m.group(1)}")
    assert heard and cmd is not None, f"„{NAME}, {m.group(1)}“ → {cmd}"
    assert cmd.intent in HANDLERS


# ====================================================================== намерения ↔ изпълнители (статично)
#
# Асистентът не се създава: assistant.py и llm.py се четат с ast. Двигателят (commands.py) е чист и замразен,
# затова неговите таблици (_RULES, FUZZY, KEYS, COMBOS) се взимат и направо от модула.

def _child_env(data_dir: Path | str | None = None) -> dict:
    """Средата за помощен Python процес: без звук, без прозорци, без интернет, с отделна папка за данни."""
    env = dict(os.environ)
    env.update(QT_QPA_PLATFORM="offscreen", PIXIE_SILENT="1", HF_HUB_OFFLINE="1", PYTHONIOENCODING="utf-8",
               PYTHONPATH=str(ROOT) + os.pathsep + env.get("PYTHONPATH", ""))
    if data_dir is not None:
        env["PIXIE_DATA"] = str(data_dir)
    return env


def _module_literal(module: str, name: str):
    """Стойността на константа от pixie/<module>, ако е записана буквално (без да зареждаме модула)."""
    tree = _tree(module)
    for node in (tree.body if tree else []):
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(t, ast.Name) and t.id == name for t in targets) and getattr(node, "value", None) is not None:
            try:
                return ast.literal_eval(node.value)
            except ValueError:
                return None
    return None


def _command_literals(tree: ast.Module) -> set[str]:
    """Намеренията, изписани направо в Command("…") – и двата клона на Command("а" if x else "б")."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) == "Command" and node.args:
            out.update(_const_texts(node.args[0]))
    return out


def _intent_tests(test) -> set[str]:
    """Условие „intent == "x"“ или „intent in ("x", "y")“ → {"x", "y"}"""
    if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "intent"
            and len(test.ops) == 1):
        right = test.comparators[0]
        if isinstance(test.ops[0], ast.Eq) and _str(right) is not None:
            return {right.value}
        if isinstance(test.ops[0], ast.In) and isinstance(right, (ast.Tuple, ast.List, ast.Set)):
            return {e.value for e in right.elts if _str(e) is not None}
    return set()


def _rule_names() -> set[str]:
    return {node.args[0].value for node in ast.walk(_tree("commands.py"))
            if isinstance(node, ast.Call) and _call_name(node) == "rule"
            and node.args and _str(node.args[0]) is not None}


def _parser_intents() -> frozenset[str]:
    """Всичко, което commands.parse може да върне като намерение.

    = имената от rule("…") – без онези, които _build ВИНАГИ превръща в друго (блок „if intent == "open":“,
      в който никъде няма Command(intent, …)) – плюс изписаните Command("…") – плюс ключовете на FUZZY."""
    tree = _tree("commands.py")
    build = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_build")
    rewritten: set[str] = set()
    for node in build.body:
        if not isinstance(node, ast.If):
            continue
        names = _intent_tests(node.test)            # условията с „and“ не се броят: при тях блокът може да се подмине
        keeps = any(isinstance(c, ast.Call) and _call_name(c) == "Command" and c.args
                    and isinstance(c.args[0], ast.Name) and c.args[0].id == "intent" for c in ast.walk(node))
        if names and not keeps and isinstance(node.body[-1], ast.Return):
            rewritten |= names
    return frozenset((_rule_names() - rewritten) | _command_literals(tree) | set(commands.FUZZY))


def _find_class(name: str, module: str | None = None) -> ast.ClassDef | None:
    for mod, tree in _trees():
        if module in (None, mod):
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name == name:
                    return node
    return None


def _class_members(name: str, module: str | None = None) -> set[str]:
    """Методите и полетата на клас – и на родителите му от pixie/ – без да го създаваме."""
    out: set[str] = set()
    seen: set[str] = set()
    todo = [(name, module)]
    while todo:
        cls_name, mod = todo.pop()
        cls = _find_class(cls_name, mod)
        if cls is None or cls_name in seen:
            continue
        seen.add(cls_name)
        todo += [(base.id if isinstance(base, ast.Name) else getattr(base, "attr", ""), None) for base in cls.bases]
        for node in cls.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.add(node.name)
            elif isinstance(node, ast.Assign):
                out |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                out.add(node.target.id)
        for node in ast.walk(cls):                  # self.x = … където и да е в методите
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) \
                    and isinstance(node.value, ast.Name) and node.value.id == "self":
                out.add(node.attr)
    return out


def _module_names(module: str) -> set[str]:
    """Имената, които един модул дава навън: функции, класове, константи и внесени имена."""
    out: set[str] = set()
    tree = _tree(module)
    for node in (tree.body if tree else []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            out |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            out |= {(a.asname or a.name).split(".")[0] for a in node.names}
    return out


def _actions() -> list[str]:
    """llm.ACTIONS – действията, които езиковият модел може да поиска."""
    literal = _module_literal("llm.py", "ACTIONS")
    if isinstance(literal, (list, tuple)):
        return list(literal)
    # вече не е буквален списък → питаме модула в отделен процес (тук не го зареждаме)
    out = subprocess.run([sys.executable, "-X", "utf8", "-c",
                          "import json, pixie.llm as m; print(json.dumps(sorted(m.ACTIONS)))"],
                         cwd=str(ROOT), env=_child_env(), capture_output=True, text=True, encoding="utf-8", timeout=120)
    return list(json.loads(out.stdout.strip().splitlines()[-1]))


def _compared_texts(tree) -> set[str]:
    """Низовете, с които нещо се сравнява в дадено парче код: x == "а", x in ("а", "б"), case "а"."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for side in [node.left, *node.comparators]:
                out.update(_const_texts(side))
                if isinstance(side, (ast.Tuple, ast.List, ast.Set)):
                    out.update(e.value for e in side.elts if _str(e) is not None)
        elif isinstance(node, ast.MatchValue) and _str(node.value) is not None:
            out.add(node.value.value)
    return out


def _router_actions() -> frozenset[str]:
    """Действията на модела, които асистентът познава: ключовете на речник „действие → Command(…)“ и низовете,
    с които се сравнява във функциите, разпределящи отговора на модела (тези с такъв речник или с llm.route/respond)."""
    out: set[str] = set()
    tree = _tree("assistant.py")

    def is_table(node) -> bool:
        if not isinstance(node, ast.Dict):
            return False
        return any(isinstance(c, ast.Call) and _call_name(c) == "Command"
                   for value in node.values if value is not None for c in ast.walk(value))

    for node in ast.walk(tree):
        if is_table(node):
            out.update(key.value for key in node.keys if key is not None and _str(key) is not None)
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                is_table(node) or (isinstance(node, ast.Call) and _call_name(node) in ("route", "respond"))
                for node in ast.walk(fn)):
            out |= _compared_texts(fn)
    return frozenset(out)


PARSER_INTENTS = _collect(_parser_intents, frozenset())
ROUTER_INTENTS = _collect(lambda: frozenset(_command_literals(_tree("assistant.py"))), frozenset())
HANDLERS = _collect(lambda: frozenset(name[3:] for name in _class_members("Assistant", "assistant.py")
                                      if name.startswith("do_")), frozenset())
ACTIONS = _collect(_actions, [])
ROUTER_ACTIONS = _collect(_router_actions, frozenset())


def test_static_reading_works():
    """Ако някой от статичните списъци е празен, проверките по-долу биха минали „на празно“."""
    unreadable = [name for name in MODULES if _tree(name) is None]
    assert not unreadable, f"не се четат като Python (изчакай, ако някой ги пише в момента): {unreadable}"
    assert _rule_names() == {intent for intent, _rx in commands._RULES}, "ast и commands._RULES виждат различни правила"
    assert len(PARSER_INTENTS) >= 40, PARSER_INTENTS
    assert len(HANDLERS) >= 40, "не намирам методите do_… на класа Assistant"
    assert len(ACTIONS) >= 5, "не намирам llm.ACTIONS"
    assert ROUTER_INTENTS, "в assistant.py няма нито един Command(\"…\")"
    assert len(MESSAGES) >= 30, "не намирам репликите ѝ (say/bubble) – променен ли е начинът, по който говори?"
    assert len(CFG_READS) >= 30, "не намирам четения на настройки (cfg.get / cfg[…])"


def test_static_intent_list_covers_what_parse_really_returns():
    """Проверка на самия анализ: каквото parse връща за примерите и за фразите от FUZZY, го има в списъка."""
    understood = [parse(phrase, raw=phrase) for phrase, _i, _a in WORKING_EXAMPLES]
    understood += [parse(phrase) for phrases in commands.FUZZY.values() for phrase in phrases]
    seen = {cmd.intent for cmd in understood if cmd is not None}
    assert seen and seen <= PARSER_INTENTS, seen - PARSER_INTENTS


@pytest.mark.parametrize("intent", sorted(PARSER_INTENTS | ROUTER_INTENTS))
def test_every_intent_has_a_handler(intent):
    """Каквото командният двигател или моделът могат да поискат, асистентът има do_<намерение> за него –
    иначе потребителят чува „Това още не го мога“ за нещо, което README обещава."""
    source = "commands.py" if intent in PARSER_INTENTS else "assistant.py (отговор на модела)"
    assert intent in HANDLERS, f"{source} може да върне {intent!r}, но в Assistant няма do_{intent}"


@pytest.mark.parametrize("intent", sorted(HANDLERS))
def test_every_handler_is_reachable(intent):
    """Няма „мъртви“ изпълнители: всяко do_<намерение> се стига от правило, от FUZZY или от действие на модела."""
    assert intent in PARSER_INTENTS | ROUTER_INTENTS, f"Assistant.do_{intent} не може да бъде извикано от нищо"


@pytest.mark.parametrize("action", ACTIONS)
def test_every_model_action_is_routed(action):
    """Всяко действие от llm.ACTIONS (моделът е ограничен да избира само от тях) се превръща в команда."""
    direct = not (ROUTER_ACTIONS & set(ACTIONS))         # без таблица: действието отива направо в do_<действие>
    known = (HANDLERS | {"none"}) if direct else ROUTER_ACTIONS
    assert action in known, f"моделът може да отговори с {action!r}, но асистентът не знае какво да прави с него"


def _intent_tables() -> dict[str, set[str]]:
    """Константите в assistant.py, които изброяват намерения (EARLY, NEVER_EARLY, ключовете на _OPEN_ENDED…):
    множество, списък или речник от низове, повечето от които са познати намерения."""
    known = PARSER_INTENTS | ROUTER_INTENTS
    out: dict[str, set[str]] = {}
    for node in _tree("assistant.py").body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)):
            continue
        if isinstance(node.value, (ast.Set, ast.List, ast.Tuple)):
            items = node.value.elts
        elif isinstance(node.value, ast.Dict):
            items = node.value.keys
        else:
            continue
        names = [item.value for item in items if item is not None and _str(item) is not None]
        if len(names) >= 3 and len(names) == len(items) and 2 * sum(name in known for name in names) > len(names):
            out[node.targets[0].id] = set(names)
    return out


def test_intent_tables_name_only_real_intents():
    """Списъците с намерения в assistant.py (кои команди може да се изпълнят още при паузата и кои никога)
    съдържат само съществуващи намерения – печатна грешка там тихо изключва или включва команда."""
    tables = _intent_tables()
    if not tables:
        pytest.skip("в assistant.py няма изписани списъци с намерения")
    known = PARSER_INTENTS | ROUTER_INTENTS
    wrong = {name: sorted(items - known) for name, items in tables.items() if items - known}
    assert not wrong, f"непознати намерения: {wrong}"


# ---------------------------------------------------------------------- клавиши: таблиците ↔ pc.combo_inputs

def _pressable_keys() -> dict[str, str]:
    """Всяко име на клавиш, което кодът може да подаде на pc.press → откъде идва."""
    out: dict[str, str] = {}
    for spoken, key in commands.KEYS.items():
        out.setdefault(key, f"commands.KEYS[{spoken!r}]")
    for spoken, key in commands.COMBOS.items():
        out.setdefault(key, f"commands.COMBOS[{spoken!r}]")
    media = next((n for n in ast.walk(_tree("pc.py")) if isinstance(n, ast.FunctionDef) and n.name == "media"), None)
    for node in (ast.walk(media) if media else []):
        if isinstance(node, ast.Dict):
            for value in node.values:
                if _str(value) is not None:
                    out.setdefault(value.value, "pc.media")
    for name, tree in _trees():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and _call_name(node) == "press" and node.args
                    and _str(node.args[0]) is not None):
                out.setdefault(node.args[0].value, f"{name}:{node.lineno}")
    return out


KEY_NAMES = _collect(_pressable_keys, {})


@pytest.mark.parametrize("key", sorted(KEY_NAMES))
def test_key_name_is_pressable(key):
    """Всяко име от KEYS/COMBOS, от pc.media и от press("…") в кода се превръща в истински виртуални клавиши.
    pc.combo_inputs е чиста функция – само смята какво БИ се натиснало."""
    try:
        events = pc.combo_inputs(key)
    except ValueError:
        pytest.fail(f"pc.combo_inputs не познава {key!r} ({KEY_NAMES[key]})")
    parts = key.split("+")
    downs = [e for e in events if not e[2] & pc.KEYEVENTF_KEYUP]
    ups = [e for e in events if e[2] & pc.KEYEVENTF_KEYUP]
    assert len(downs) == len(ups) == len(parts), events
    assert events == downs + ups, "първо всички се натискат, после се пускат"
    assert [vk for vk, _s, _f in ups] == [vk for vk, _s, _f in reversed(downs)], "пускат се в обратен ред"
    assert all(1 <= vk <= 254 and scan == 0 for vk, scan, _f in events), f"невалиден виртуален клавиш: {events}"
    if len(parts) > 1:
        assert downs[0][0] == pc.VK[parts[0]], "модификаторът (Control…) се натиска пръв"


LETTER_BUG = ("BUG: „{0}“ → press {1!r} → pc.combo_inputs връща виртуален клавиш {2} (ord на кирилска буква, извън "
              "1..254) вместо ValueError или истински клавиш – SendInput го пренебрегва и тя мълчи, без да каже "
              "„Не знам този клавиш“")


@pytest.mark.parametrize("said", [
    "натисни f",
    "натисни 5",
    "натисни ф",
    "натисни контрол ф",
], ids=["latin_f", "digit_5", "cyrillic_f", "control_cyrillic_f"])
def test_spoken_single_key_is_a_real_key(said):
    """„натисни <буква>“: или истински клавиш, или честен отказ (ValueError → „Не знам този клавиш.“)."""
    cmd = parse(said, raw=said)
    assert cmd is not None and cmd.intent == "press", cmd
    try:
        events = pc.combo_inputs(cmd.args["key"])
    except ValueError:
        return
    assert all(1 <= vk <= 254 for vk, _s, _f in events), f"{said!r} → {cmd.args['key']!r} → {events}"


def test_combos_table_is_wired_into_the_parser():
    """COMBOS е таблица точно за това: всяка фраза от нея трябва да стига до press със своята комбинация."""
    wrong = {}
    for said, combo in commands.COMBOS.items():
        cmd = parse(said, raw=said)
        if cmd is None or cmd.intent != "press" or cmd.args.get("key") != combo:
            wrong[said] = None if cmd is None else (cmd.intent, cmd.args)
    assert not wrong, f"не стигат до press: {wrong}"


# ---------------------------------------------------------------------- менюто (десен бутон) ↔ гласа

def _menu_labels() -> list[str]:
    """Надписите от менюто: първите елементи на (надпис, действие) или (надпис, действие, иконка) във
    функциите с „menu“ в името. Действието никога не е текст – така отпадат наборите от имена на иконки."""
    out: list[str] = []
    for _name, tree in _trees():
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and "menu" in fn.name:
                for node in ast.walk(fn):
                    if isinstance(node, ast.Tuple) and len(node.elts) in (2, 3, 4, 5) and not (
                            isinstance(node.elts[1], ast.Constant) and isinstance(node.elts[1].value, str)):
                        out += [t for t in _const_texts(node.elts[0]) if t.strip("- ") and t not in out]
    return out


MENU_LABELS = _collect(_menu_labels, [])
MENU_AS_COMMAND = {
    "Иди вляво": ("pixie_side", {"side": "left"}),
    "Иди вдясно": ("pixie_side", {"side": "right"}),
    "Скрий се": ("pixie_hide", {}),
    "Покажи се": ("pixie_show", {}),
    "Изход": ("pixie_quit", {}),
}
MENU_BUG = ("BUG: надписът от менюто „{0}“, казан на глас, се разбира като {1}(name=\"микрофона\") – асистентът тръгва "
            "да {2} програма „микрофона“, вместо да спре/пусне слушането (или поне да не прави нищо)")
MENU_BUGS: dict[str, str] = {}      # поправено в commands.py (микрофонът се разбира като команда за слушане)
NEEDS_AN_OBJECT = {"open_app", "close_app", "open_site", "search", "youtube", "type", "press", "tab_go", "tab_close",
                   "discord_msg", "mic_say", "site_search"}


@pytest.mark.parametrize("label", [
    pytest.param(label, id=_ascii(label), marks=[_bug(MENU_BUGS[label])] if label in MENU_BUGS else [])
    for label in MENU_LABELS])
def test_menu_label_said_aloud(label):
    """Менюто учи потребителя на думи. Казан на глас, надписът прави същото като клика – или поне не се взима
    за нещо друго (име на програма, търсене, текст за писане)."""
    cmd = parse(label, raw=label)
    if label in MENU_AS_COMMAND:
        intent, args = MENU_AS_COMMAND[label]
        assert cmd is not None and cmd.intent == intent, f"{label!r} → {cmd}"
        assert all(cmd.args.get(k) == v for k, v in args.items()), cmd.args
    else:
        assert cmd is None or cmd.intent not in NEEDS_AN_OBJECT, f"{label!r} → {cmd.intent} {cmd.args}"


# ====================================================================== двигател ↔ браузър ↔ разширението за Brave

def _dict_keys_in(module: str, function: str) -> set[str]:
    """Низовите ключове на речниците във функция от pixie/<module> (напр. посоките в Browser.scroll)."""
    out: set[str] = set()
    for fn in ast.walk(_tree(module)):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name == function:
            for node in ast.walk(fn):
                if isinstance(node, ast.Dict):
                    out |= {k.value for k in node.keys if k is not None and _str(k) is not None}
    return out


def _js_command(name: str) -> str:
    """Тялото на една команда от таблицата COMMANDS в brave_ext/bg.js."""
    m = re.search(r'^  async "' + re.escape(name) + r'"\(.*?^  \},?$', BG_JS, re.M | re.S)
    return m.group(0) if m else ""


JS_COMMANDS = re.findall(r'^\s*async\s+"([\w.]+)"\s*\(', BG_JS, re.M)


def _python_rpc_calls() -> dict[str, str]:
    """Командите, които Python праща на разширението: link.call("tabs.open", …) → къде."""
    out: dict[str, str] = {}
    for name, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node) == "call" \
                    and node.args and _str(node.args[0]) is not None \
                    and re.fullmatch(r"[a-z_]+\.[a-z_]+", node.args[0].value):
                out.setdefault(node.args[0].value, f"{name}:{node.lineno}")
    return out


RPC_CALLS = _collect(_python_rpc_calls, {})


@pytest.mark.parametrize("said,direction", [("слез надолу", "down"), ("превърти нагоре", "up"),
                                            ("скролни в края", "bottom"), ("върни се в началото", "top")],
                         ids=["down", "up", "bottom", "top"])
def test_scroll_direction_is_known_to_both_browsers(said, direction):
    """Посоката, която двигателят издава, я разбират и нейният Chrome (browser.py), и разширението за Brave."""
    cmd = parse(said, raw=said)
    assert cmd is not None and cmd.intent == "scroll" and cmd.args == {"dir": direction}, cmd
    assert direction in _dict_keys_in("browser.py", "scroll"), "Browser.scroll не знае тази посока (KeyError)"
    assert re.search(rf"^\s*{direction}:\s*\(\)\s*=>", _js_command("page.scroll"), re.M), "bg.js не знае тази посока"


@pytest.mark.parametrize("command", sorted(RPC_CALLS))
def test_extension_implements_every_command_python_sends(command):
    """Всяка команда, която Python праща (BraveLink.call), я има в таблицата COMMANDS на brave_ext/bg.js –
    иначе потребителят чува грешка „unknown command“ чак когато я поиска."""
    assert command in JS_COMMANDS, f"{RPC_CALLS[command]} праща {command!r}, а bg.js знае само {JS_COMMANDS}"


def test_extension_handles_every_video_action_the_assistant_uses():
    """Действията за видео (пауза, следваща, превъртане…), изписани в кода, са познати на video.control."""
    used: set[str] = set()
    for _name, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node) in ("video", "_video_or_key") and node.args \
                    and _str(node.args[0]) is not None:
                used.add(node.args[0].value)
    if not used:
        pytest.skip("в кода няма изписани действия за видео")
    known = set(re.findall(r'action === "(\w+)"', _js_command("video.control")))
    assert used <= known, f"bg.js не знае {sorted(used - known)}"
    assert used & {"pause", "play", "next", "prev"} <= _dict_keys_in("pc.py", "media"), "pc.media няма такъв клавиш"


def test_extension_reads_the_config_python_writes():
    """brave.ensure_token пише „self.<ИМЕ> = {port, token}“ в config.js, а bg.js чете същото име; резервният порт
    в bg.js и портът по подразбиране на BraveLink са brave_port от настройките."""
    written = [n.values[0].value for n in ast.walk(_tree("brave.py"))
               if isinstance(n, ast.JoinedStr) and n.values and _str(n.values[0]) is not None
               and n.values[0].value.startswith("self.")]
    assert len(written) == 1, written
    name = re.fullmatch(r"self\.(\w+) = ", written[0]).group(1)
    fallback = re.search(r"self\.(\w+)\s*\|\|\s*\{\s*port:\s*(\d+)", BG_JS)
    assert fallback and fallback.group(1) == name, \
        f"Python пише self.{name}, а bg.js чете self.{fallback and fallback.group(1)}"
    assert 'importScripts("config.js")' in BG_JS
    assert int(fallback.group(2)) == DEFAULTS["brave_port"]
    init = next(n for n in _find_class("BraveLink", "brave.py").body
                if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    defaults = dict(zip([a.arg for a in init.args.args][-len(init.args.defaults):], init.args.defaults))
    assert ast.literal_eval(defaults["port"]) == DEFAULTS["brave_port"]


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def test_extension_talks_only_to_this_computer():
    """bg.js и manifest обещават: „Свързва се САМО до 127.0.0.1“. В разширението няма друг адрес."""
    hosts = set(re.findall(r"""\b(?:wss?|https?)://([^/"'`\s:$]+)""", BG_JS))
    assert hosts and hosts <= LOOPBACK, hosts


def test_brave_link_listens_only_on_this_computer():
    """brave.py: „WebSocket сървър САМО на 127.0.0.1“."""
    binds = [n.args[1] for n in ast.walk(_tree("brave.py"))
             if isinstance(n, ast.Call) and _call_name(n) == "serve" and len(n.args) > 1]
    assert binds and all(_str(b) in LOOPBACK for b in binds), [ast.dump(b) for b in binds]


def test_llm_server_listens_only_on_this_computer():
    """Ако llama-server се пуска с --host, адресът е на този компютър (без --host той и без това е 127.0.0.1)."""
    hosts = []
    for node in ast.walk(_tree("llm.py")):
        if isinstance(node, (ast.List, ast.Tuple)):
            words = [_str(e) for e in node.elts]
            hosts += [words[i + 1] for i, w in enumerate(words[:-1]) if w == "--host" and words[i + 1] is not None]
    assert all(h in LOOPBACK for h in hosts), hosts


def test_code_has_no_addresses_outside_this_computer_and_the_known_sites():
    """README: „Всичко работи на твоя компютър, безплатно и без облак“. Единствените адреси в кода са
    127.0.0.1 и сайтовете от commands.SITES (те се отварят в браузъра по твоя команда)."""
    allowed = LOOPBACK | {urlsplit(url).hostname for url in commands.SITES}
    foreign = []
    for name, tree in _trees():
        docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body
                      and isinstance(n.body[0], ast.Expr) and _str(n.body[0].value) is not None}
        for node in ast.walk(tree):
            if _str(node) is not None and id(node) not in docstrings:
                for host in re.findall(r"\b(?:https?|wss?)://([^/\s\"'{}:?#]*)", node.value):
                    if host and host not in allowed:
                        foreign.append(f"{name}:{node.lineno} {host}")
    assert not foreign, f"адреси извън компютъра: {foreign}"


def test_extension_manifest_matches_the_extension():
    """manifest.json: MV3, сочи съществуващи файлове, иска разрешенията за API-тата, които bg.js ползва,
    и се казва както героят (тя казва на глас: „Включи разширението <име>“)."""
    ext = ROOT / "brave_ext"
    manifest = json.loads(_read(ext / "manifest.json"))
    assert manifest["manifest_version"] == 3
    assert (ext / manifest["background"]["service_worker"]).is_file()
    assert all((ext / icon).is_file() for icon in manifest["icons"].values())
    needs_permission = {"tabs", "scripting", "alarms", "storage", "cookies", "history", "bookmarks", "downloads"}
    used = set(re.findall(r"\bchrome\.(\w+)", BG_JS)) & needs_permission
    assert used <= set(manifest["permissions"]), f"липсват разрешения: {sorted(used - set(manifest['permissions']))}"
    assert manifest["short_name"] == NAME
    assert not OLD_NAME.search(json.dumps(manifest, ensure_ascii=False))


# ====================================================================== DEV_NOTES.md ↔ кода (договорът между потоците)

needs_dev_notes = pytest.mark.skipif(not DEV_NOTES, reason="няма DEV_NOTES.md")

# „Existing (must keep)“ от DEV_NOTES.md: (модул, клас или None за самия модул, имена)
MUST_KEEP = [
    ("llm.py", "LLM", ["ensure", "prewarm", "stop", "shutdown", "running", "url", "starts", "route", "chat_stream",
                       "chat", "summarize"]),
    ("llm.py", None, ["LLM", "speakable", "now_text", "persona", "ACTIONS"]),
    ("speak.py", "Speaker", ["say", "stop", "wait", "speaking", "chime", "spoken", "spoken_mic", "mic_available",
                             "mic_index", "volume", "mic_volume", "engine"]),
    ("speak.py", None, ["Speaker", "make_engine", "BgmttsEngine", "PiperEngine", "envelope"]),
    ("speak.py", "BgmttsEngine", ["synth", "speed"]),
    ("speak.py", "PiperEngine", ["synth", "speed"]),
    ("assistant.py", "Assistant", ["on_phrase", "on_early", "on_text", "listen_now", "speech_ended", "q"]),
    ("ui.py", "Bridge", ["state", "bubble", "side", "visible", "quit"]),
    ("commands.py", None, ["parse", "match_site", "FUZZY", "Command"]),
]
# (модул, клас, функция, параметрите по реда от DEV_NOTES, колко от тях се подават по място)
SIGNATURES = [
    ("llm.py", "LLM", "__init__", ["model", "port", "ctx", "gpu_layers", "idle_unload_s", "server", "character"], 5),
    ("llm.py", "LLM", "route", ["said", "context", "history", "reply"], 1),
    ("llm.py", "LLM", "chat_stream", ["history", "max_tokens"], 1),
    ("speak.py", "Speaker", "__init__", ["engine", "volume", "on_mouth", "on_start", "on_end", "play", "mic_device",
                                         "mic_monitor"], 1),
    ("speak.py", "Speaker", "say", ["text", "to_mic"], 1),
    ("assistant.py", "Assistant", "__init__", ["cfg", "speaker", "stt_fast", "stt_full", "llm", "browser", "apps", "pc",
                                               "ui", "brave"], 9),
    ("commands.py", None, "parse", ["text", "raw"], 1),
]


@needs_dev_notes
@pytest.mark.parametrize("module,cls,names", MUST_KEEP, ids=[f"{m[:-3]}.{c or '*'}" for m, c, _n in MUST_KEEP])
def test_documented_public_names_still_exist(module, cls, names):
    """Другите потоци и старите тестове разчитат на тези имена („Keep every existing public name working“)."""
    assert _tree(module) is not None, f"pixie/{module} не се чете"
    have = _class_members(cls, module) if cls else _module_names(module)
    assert have, f"не намирам {cls or module}"
    missing = [n for n in names if n not in have]
    assert not missing, f"pixie/{module}: {cls or 'модулът'} вече няма {missing}"
    undocumented = [n for n in names if n not in DEV_NOTES]
    assert not undocumented, f"DEV_NOTES.md вече не споменава {undocumented} – обнови MUST_KEEP"


@needs_dev_notes
@pytest.mark.parametrize("module,cls,func,params,positional", SIGNATURES,
                         ids=[f"{m[:-3]}.{c + '.' if c else ''}{f}" for m, c, f, _p, _n in SIGNATURES])
def test_documented_signature_is_kept(module, cls, func, params, positional):
    """Параметрите от DEV_NOTES ги има; тези, които се подават по място (app.py, тестовете), са първи и по ред."""
    body = _find_class(cls, module).body if cls else _tree(module).body
    fn = next((n for n in body if isinstance(n, ast.FunctionDef) and n.name == func), None)
    assert fn is not None, f"няма {cls or module}.{func}"
    by_place = [a.arg for a in fn.args.posonlyargs + fn.args.args if a.arg != "self"]
    by_name = by_place + [a.arg for a in fn.args.kwonlyargs]
    assert by_place[:positional] == params[:positional], f"{func}({', '.join(by_place)})"
    assert set(params) <= set(by_name) or fn.args.kwarg is not None, f"липсват {sorted(set(params) - set(by_name))}"


def _documented_paths() -> list[str]:
    """Пътищата от таблицата „Architecture“ на DEV_NOTES.md."""
    rows = re.findall(r"^\|\s*((?:`[^`|]+`(?:\s*\+\s*)?)+)\s*\|", DEV_NOTES, re.M)
    return [path for row in rows for path in re.findall(r"`([^`]+)`", row)]


@needs_dev_notes
def test_architecture_table_points_to_real_files():
    """Таблицата „Architecture“ не описва файлове, които вече ги няма."""
    paths = _documented_paths()
    assert len(paths) >= 10, paths
    missing = [p for p in paths if not (ROOT / p).exists()]
    assert not missing, f"DEV_NOTES.md описва файлове, които ги няма: {missing}"


@needs_dev_notes
def test_every_module_is_in_the_architecture_table():
    """Всеки модул в pixie/ има ред в таблицата „Architecture“."""
    documented = set(_documented_paths())
    missing = [f"pixie/{name}" for name in MODULES if not name.startswith("__") and f"pixie/{name}" not in documented]
    assert not missing, f"добави ред в таблицата „Architecture“ на DEV_NOTES.md за: {missing}"


@needs_dev_notes
@pytest.mark.parametrize("flag", ["--no-mic", "--quiet", "--exit-after", "--no-llm"])
def test_documented_cli_flag_exists(flag):
    """Флаговете за безопасно пробно пускане (HARD RULE 3) – ако някой изчезне, пробата би тръгнала с микрофон."""
    assert f"`{flag}" in DEV_NOTES or f" {flag}" in DEV_NOTES
    defined = {_str(a) for n in ast.walk(_tree("app.py")) if isinstance(n, ast.Call) and _call_name(n) == "add_argument"
               for a in n.args}
    assert flag in defined, f"app.py вече няма {flag}: {sorted(x for x in defined if x)}"


@needs_dev_notes
@pytest.mark.parametrize("variable", ["PIXIE_DATA", "PIXIE_SILENT"])
def test_documented_environment_variable_is_read(variable):
    """PIXIE_SILENT=1 пази от звук в разговора на потребителя, PIXIE_DATA пази истинските му настройки."""
    assert variable in DEV_NOTES
    readers = [name for name, tree in _trees() if any(_str(n) == variable for n in ast.walk(tree))]
    assert readers, f"никой модул в pixie/ вече не чете {variable}"


def test_documented_ports_are_the_configured_ones():
    """Където документацията споменава 127.0.0.1:<порт>, това е порт от настройките."""
    ports = set(re.findall(r"127\.0\.0\.1:(\d+)", DEV_NOTES + README))
    if not ports:
        pytest.skip("документацията не споменава портове")
    assert ports <= {str(DEFAULTS["brave_port"]), str(DEFAULTS["llm_port"])}, ports


def test_ui_states_and_sides_are_the_documented_ones():
    """UI протоколът от DEV_NOTES: state(idle|listening|thinking|talking|sleeping) + изражението „pout“;
    side(left|right|other). Печатна грешка в състояние не гърми никъде – героят просто стои в грешна поза.
    (Ново състояние е наред, щом ui.py го познава – взимат се и низовете, с които ui.py сравнява.)"""
    known_states = {"idle", "listening", "thinking", "talking", "sleeping", "pout"} | _compared_texts(_tree("ui.py"))
    states, sides = {}, {}
    for name, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and len(node.args) == 1:
                texts = _const_texts(node.args[0])
                if node.func.attr == "state":
                    states.update({t: f"{name}:{node.lineno}" for t in texts})
                elif node.func.attr == "side":
                    sides.update({t: f"{name}:{node.lineno}" for t in texts})
    assert states, "никой не вика ui.state с изписано състояние"
    odd = {state: where for state, where in states.items() if state not in known_states}
    assert not odd, f"непознати състояния: {odd}"
    odd = {side: where for side, where in sides.items() if side not in {"left", "right", "other"}}
    assert not odd, f"непознати страни: {odd}"


# ====================================================================== настройките (config.DEFAULTS) ↔ кода

def _number(v, lo, hi) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi


def _whole(v, lo, hi) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _flag(v) -> bool:
    return isinstance(v, bool)


def _word(v) -> bool:
    return isinstance(v, str) and bool(re.fullmatch(r"[a-z][a-z0-9_\-]*", v))


def _file_name(v, ending: str) -> bool:
    return isinstance(v, str) and bool(re.fullmatch(r"[\w.\-]+", v)) and v.endswith(ending)


def _port(v) -> bool:
    return _whole(v, 1024, 49151)               # потребителският обхват: над системните, под временните портове


# ключ → (какво се очаква, проверка). За ключ, който го няма тук, важат само общите проверки _plain_value и _unit_ok.
SPEC = {
    "character": ("папка в art/ с кадър frames/idle.png",
                  lambda v: _word(v) and (ROOT / "art" / v / "frames" / "idle.png").is_file()),
    "name": ("кратко име (кирилица или латиница), поне три букви",
             lambda v: isinstance(v, str) and 3 <= len(re.sub(r"\W", "", v)) and len(v) <= 24),
    "wake_words": ("списък с поне две думи",
                   lambda v: isinstance(v, list) and 2 <= len(v) <= 40 and all(isinstance(w, str) for w in v)),
    "accent": ("цвят като #E6E6F2", lambda v: isinstance(v, str) and bool(re.fullmatch(r"#[0-9A-Fa-f]{6}", v))),
    "show_name": ("True/False", _flag),
    "pos": ("None или [x, y]",
            lambda v: v is None or (isinstance(v, list) and len(v) == 2 and all(_whole(n, -10**5, 10**5) for n in v))),
    "language": ("bg – потребителят говори български", lambda v: v == "bg"),
    "side": ("right или left", lambda v: v in ("right", "left")),
    "scale": ("между 0.5 и 3", lambda v: _number(v, 0.5, 3)),
    "hide_in_fullscreen": ("True/False", _flag),
    "wander": ("True/False", _flag),
    "listen": ("True – иначе не чува нищо", lambda v: v is True),
    "mic_device": ("None, номер или име на устройство", lambda v: v is None or isinstance(v, str) or _whole(v, 0, 999)),
    "vad_level": ("0–3 (webrtcvad)", lambda v: _whole(v, 0, 3)),
    "follow_up_s": ("между 2 и 30 секунди", lambda v: _number(v, 2, 30)),
    "stt_model": ("име на Whisper модел",
                  lambda v: isinstance(v, str) and bool(re.fullmatch(r"[A-Za-z0-9][\w.\-/]*", v))),
    "stt_fast_model": ("име на Whisper модел",
                       lambda v: isinstance(v, str) and bool(re.fullmatch(r"[A-Za-z0-9][\w.\-/]*", v))),
    "stt_device": ("auto, cpu или cuda", lambda v: v in ("auto", "cpu", "cuda")),
    "stt_threads": ("между 1 и 32", lambda v: _whole(v, 1, 32)),
    "llm_model": ("име на .gguf файл (без път)", lambda v: _file_name(v, ".gguf")),
    "llm_port": ("порт между 1024 и 49151", _port),
    "llm_ctx": ("между 1024 и 131072", lambda v: _whole(v, 1024, 131072)),
    "llm_gpu_layers": ("между -1 и 999", lambda v: _whole(v, -1, 999)),
    "llm_idle_unload_s": ("между 30 секунди и един ден", lambda v: _number(v, 30, 86400)),
    "tts_engine": ("име на двигател с малки букви", _word),
    "bg_voice": ("един от шестте гласа на bgmtts3",
                 lambda v: v in ("woman1", "woman2", "woman3", "man1", "man2", "man3")),
    "tts_melody": ("между 0.8 и 1.6 (толкова приема двигателят)", lambda v: _number(v, 0.8, 1.6)),
    "tts_small": ("True/False", _flag),
    "piper_voice": ("име на .onnx файл (без път)", lambda v: _file_name(v, ".onnx")),
    "tts_speed": ("между 0.6 и 1.8 (толкова приема двигателят)", lambda v: _number(v, 0.6, 1.8)),
    "volume": ("между 0.2 и 1.0", lambda v: _number(v, 0.2, 1.0)),
    "mic_out_device": ("None или част от името на устройство",
                       lambda v: v is None or (isinstance(v, str) and v == v.strip() != "")),
    "mic_monitor": ("True/False", _flag),
    "discord_me": ("празно – личните имена стоят само в data/settings.json", lambda v: v == ""),
    "browser_channel": ("канал на Playwright",
                        lambda v: v in ("chrome", "msedge", "chromium", "chrome-beta", "msedge-beta")),
    "sites_in": ("brave или own", lambda v: v in ("brave", "own")),
    "brave_port": ("порт между 1024 и 49151", _port),
    "search_lang": ("двубуквен код на език", lambda v: isinstance(v, str) and bool(re.fullmatch(r"[a-z]{2}", v))),
    "gravity": ("True/False", _flag),
    "support": ("текст (може и празен)", lambda v: isinstance(v, str) and v == v.strip()),
    "listen_mode": ("always или click", lambda v: v in ("always", "click")),
    "log_transcripts": ("True/False", _flag),
    "log_audio": ("False – гласът на потребителя не се записва, освен ако той сам го включи", lambda v: v is False),
}


def _unit_ok(key: str, value) -> bool:
    """За ключ без ред в SPEC мерната единица в името задава разумния обхват: …_ms, …_s, …_port."""
    if key.endswith("_ms"):
        return _number(value, 1, 60000)
    if key.endswith("_s"):
        return _number(value, 0.1, 86400)
    if key.endswith("_port"):
        return _port(value)
    return True


def _plain_value(v) -> bool:
    """Обща проверка за всяка стойност по подразбиране: JSON я пази без промяна (settings.json!), числата са
    крайни, низовете нямат излишни интервали."""
    try:
        if json.loads(json.dumps(v)) != v:
            return False
    except (TypeError, ValueError):
        return False
    if isinstance(v, float) and abs(v) == float("inf"):
        return False
    return not (isinstance(v, str) and v != v.strip())


MISSING, DYNAMIC = object(), object()            # няма резервна стойност / има, но не е буквална


def _is_cfg(node) -> bool:
    """cfg, self.cfg, overlay.cfg… – речникът с настройките."""
    return (isinstance(node, ast.Name) and node.id == "cfg") or (isinstance(node, ast.Attribute) and node.attr == "cfg")


def _cfg_reads() -> list[tuple[str, int, str, object]]:
    """(файл, ред, ключ, резервна стойност) за всяко cfg.get("…"), cfg["…"] и "…" in cfg в pixie/."""
    out = []
    for name, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("get", "setdefault", "pop") \
                    and _is_cfg(node.func.value) and node.args and _str(node.args[0]) is not None:
                fallback = MISSING
                if len(node.args) > 1:
                    try:
                        fallback = ast.literal_eval(node.args[1])
                    except ValueError:
                        fallback = DYNAMIC
                out.append((name, node.lineno, node.args[0].value, fallback))
            elif isinstance(node, ast.Subscript) and _is_cfg(node.value) and _str(node.slice) is not None:
                out.append((name, node.lineno, node.slice.value, MISSING))
            elif isinstance(node, ast.Compare) and _str(node.left) is not None and len(node.comparators) == 1 \
                    and isinstance(node.ops[0], (ast.In, ast.NotIn)) and _is_cfg(node.comparators[0]):
                out.append((name, node.lineno, node.left.value, MISSING))
    return out


CFG_READS = _collect(_cfg_reads, [])
USED_KEYS = {key for _file, _line, key, _fallback in CFG_READS}


# Ключове, които кодът чете, но ги няма в DEFAULTS (известни грешки). Ключ, който вече е добавен в DEFAULTS, прави
# теста си „неочаквано минаващ“ – тогава редът му тук се маха.
MISSING_SETTING = ("BUG: pixie/assistant.py чете cfg.get('{0}', …), но ключ „{0}“ няма в config.DEFAULTS – config.load "
                   "изхвърля непознатите ключове от settings.json, затова тази настройка не може да се смени и не е "
                   "описана никъде")
SETTING_BUGS: dict = {}      # (ключовете join_ms, partial_max, latency_keep, cut_follow_s вече са в config.DEFAULTS)


@pytest.mark.parametrize("key", [
    pytest.param(key, marks=[_bug(SETTING_BUGS[key])] if key in SETTING_BUGS else [])
    for key in sorted(set(DEFAULTS) | USED_KEYS)])
def test_setting_is_declared_sane_and_used(key):
    """Всяка настройка, която кодът чете, я има в config.DEFAULTS (иначе load я изхвърля от settings.json и не
    може да се смени), има смислена стойност по подразбиране и някой в pixie/ наистина я чете (няма „мъртви“)."""
    readers = sorted({f"{file}:{line}" for file, line, read_key, _fallback in CFG_READS if read_key == key})
    assert key in DEFAULTS, f"кодът чете cfg[{key!r}] ({', '.join(readers)}), а такъв ключ няма в config.DEFAULTS"
    value = DEFAULTS[key]
    assert re.fullmatch("[a-z][a-z0-9_]*", key), "ключовете са с малки латински букви и долна черта"
    assert _plain_value(value), f"{key}={value!r} не е проста JSON стойност"
    if key in SPEC:
        expected, check = SPEC[key]
        assert check(value), f"{key}={value!r}, а трябва да е: {expected}"
    else:
        assert _unit_ok(key, value), f"{key}={value!r} не е разумна стойност за такава мерна единица"
    assert readers, f"мъртъв ключ: никой в pixie/ не чете cfg[{key!r}]"


def test_fallbacks_agree_with_defaults():
    """Един източник на истина: ако cfg.get("ключ", резерва) има резерва, тя е стойността от DEFAULTS.
    (Празните резерви – None, "" – значат „няма“ и не се броят.)"""
    wrong = [f"{file}:{line} {key}: {fallback!r} (DEFAULTS: {DEFAULTS[key]!r})"
             for file, line, key, fallback in CFG_READS
             if key in DEFAULTS and fallback is not MISSING and fallback is not DYNAMIC
             and not (fallback is None or fallback == "") and fallback != DEFAULTS[key]]
    assert not wrong, "\n".join(wrong)


# ---------------------------------------------------------------------- името и думите за събуждане

@pytest.mark.parametrize("word", WAKE, ids=_ids(WAKE))
def test_wake_word_is_usable(word):
    """Всяка дума за събуждане е една дума с малки букви, наистина събужда и сама по себе си не е команда."""
    assert word == word.lower() == norm(word), "с малки букви, без препинателни знаци"
    assert re.fullmatch(r"[^\W\d_]{3,}", word), "една дума от поне 3 букви (по-късите text.split_wake ги отказва)"
    heard, rest = split_wake(f"{word}, колко е часът", WAKE)
    assert heard and rest == "колко е часът"
    assert parse(word) is None, "само името не бива да изпълнява нищо"


def test_wake_words_are_unique_and_start_with_the_name():
    """Без повторения; първите две думи са самото име (те се сравняват приблизително)."""
    assert len(set(WAKE)) == len(WAKE), f"повторени думи: {sorted(w for w in set(WAKE) if WAKE.count(w) > 1)}"
    assert WAKE[0] == norm(NAME), "първата дума за събуждане е самото име"
    # първите две се сравняват „на око“ (text.split_wake) – и двете са самото име: на латиница и на кирилица
    from rapidfuzz import fuzz
    assert fuzz.ratio(phonetic(WAKE[1]), phonetic(NAME)) >= 80, (WAKE[1], NAME)
    scripts = {bool(re.search(r"[а-я]", w)) for w in WAKE[:2]}
    assert scripts == {True, False}, "едната – на кирилица, другата – на латиница"


def test_ports_do_not_collide():
    """Сървърът на модела и връзката с Brave не делят един порт."""
    ports = {key: value for key, value in DEFAULTS.items() if key.endswith("_port")}
    assert len(ports) >= 2 and len(set(ports.values())) == len(ports), ports


# ---------------------------------------------------------------------- настройките ↔ файловете на диска

def test_default_voice_is_a_female_one_and_installed():
    """Потребителят иска „женски, мек“ глас: гласът по подразбиране е женски и го има в инсталираните гласове."""
    engine = DEFAULTS["tts_engine"]
    if engine == "bgmtts":
        voice = DEFAULTS["bg_voice"]
        assert voice.startswith("woman"), f"bg_voice={voice!r} е мъжки глас"
        voices = _read(ROOT / "models" / "voices" / "bgmtts3" / "voices.json")
        installed = json.loads(voices or "{}").get("text") or {}
        assert not installed or voice in installed, f"{voice!r} го няма в models/voices/bgmtts3/voices.json"
    elif engine == "piper":
        assert "dimitar" not in DEFAULTS["piper_voice"].lower(), "Piper „Dimitar“ е мъжки глас"
    else:
        pytest.skip(f"непознат двигател {engine!r} – добави проверка, че гласът му е женски")


def test_default_llm_model_file_is_present():
    """Моделът по подразбиране е свален – иначе тя само казва „Мозъкът ми още спи“."""
    folder = ROOT / "models" / "llm"
    if not folder.is_dir():
        pytest.skip("няма папка models/llm – моделите не са свалени на тази машина")
    assert (folder / DEFAULTS["llm_model"]).is_file(), f"llm_model={DEFAULTS['llm_model']!r} го няма в models/llm"


def test_default_character_has_a_persona_with_her_name():
    """character → папка в art/ (проверено в SPEC) и описание на героя за модела, в което той носи името от name."""
    personas = _module_literal("llm.py", "PERSONAS")
    if not isinstance(personas, dict):
        pytest.skip("llm.PERSONAS не е буквален речник")
    assert DEFAULTS["character"] in personas, f"няма описание на героя {DEFAULTS['character']!r} в llm.PERSONAS"
    assert NAME in personas[DEFAULTS["character"]]


@pytest.mark.parametrize("character", sorted(p.parent.name for p in (ROOT / "art").glob("*/frames")))
def test_art_frames_are_the_ones_the_screen_loads(character):
    """Кадрите в art/<герой>/frames носят имена, които ui.Sprites зарежда (иначе стоят неизползвани), и има idle."""
    names = next((ast.literal_eval(node.value) for node in _find_class("Sprites", "ui.py").body
                  if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "NAMES" for t in node.targets)), None)
    assert names, "не намирам ui.Sprites.NAMES"
    frames = {p.stem for p in (ROOT / "art" / character / "frames").glob("*.png")}
    assert "idle" in frames, "без idle.png героят се рисува с код"
    assert frames <= set(names) | {"icon"}, f"кадри, които никой не зарежда: {sorted(frames - set(names) - {'icon'})}"


# ---------------------------------------------------------------------- config.load / config.save

def test_load_without_a_file_gives_a_copy_of_the_defaults(tmp_path):
    """Без settings.json: настройките по подразбиране, като отделен речник."""
    cfg = config.load(tmp_path / "settings.json")
    assert cfg == DEFAULTS and cfg is not DEFAULTS
    cfg["name"] = "Друга"
    assert DEFAULTS["name"] == NAME


@pytest.mark.parametrize("content", ['{"scale": 1.3', "", "[1, 2, 3]"], ids=["truncated", "empty", "not_a_dict"])
def test_unreadable_settings_do_not_stop_the_start(content, tmp_path):
    """Счупен settings.json не спира пускането: тръгва с настройките по подразбиране."""
    path = tmp_path / "settings.json"
    path.write_text(content, encoding="utf-8")
    assert config.load(path) == DEFAULTS


def test_unknown_keys_are_dropped_and_known_ones_applied(tmp_path):
    """Познатите ключове се прилагат; непознатите (и с грешен регистър) се изхвърлят."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"volume": 0.5, "Volume": 0.1, "няма_такъв_ключ": 1}), encoding="utf-8")
    cfg = config.load(path)
    assert cfg["volume"] == 0.5 and set(cfg) == set(DEFAULTS)


def test_save_writes_only_the_changes_in_readable_utf8(tmp_path):
    """save пише само променените ключове, на четима кирилица, и сам прави папката."""
    path = tmp_path / "data" / "settings.json"              # папката още я няма – save я прави
    cfg = dict(DEFAULTS, name="Мими", scale=1.5)
    config.save(cfg, path)
    text = path.read_text(encoding="utf-8")
    assert json.loads(text) == {"name": "Мими", "scale": 1.5}
    assert "Мими" in text, "кирилицата във файла се чете с просто око"
    assert config.load(path) == cfg


def _setting_values(default):
    if isinstance(default, bool):
        return st.booleans()
    if isinstance(default, int):
        return st.integers(-10**6, 10**6)
    if isinstance(default, float):
        return st.floats(-10**6, 10**6, allow_nan=False)
    if isinstance(default, str):
        return st.text(max_size=12)
    if isinstance(default, list):
        return st.lists(st.text(max_size=6), max_size=4)
    return (st.none() | st.integers(0, 9) | st.text(max_size=6)
            | st.lists(st.integers(-5000, 5000), min_size=2, max_size=2))


@settings(max_examples=60, **PROPERTY)
@given(changes=st.fixed_dictionaries({}, optional={key: _setting_values(value) for key, value in DEFAULTS.items()}))
def test_save_then_load_gives_back_the_same_settings(changes, scratch):
    """Каквито и настройки да смени потребителят, след запис и четене са същите; във файла са само промените."""
    cfg = {**DEFAULTS, **changes}
    path = scratch / "roundtrip.json"
    config.save(cfg, path)
    assert json.loads(path.read_text(encoding="utf-8")) == {k: v for k, v in changes.items() if v != DEFAULTS[k]}
    assert config.load(path) == cfg


_JSON_VALUES = (st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False)
                | st.text(max_size=5) | st.lists(st.integers(), max_size=3))


@settings(max_examples=80, **PROPERTY)
@given(content=st.binary(max_size=120)
       | st.dictionaries(st.sampled_from(sorted(DEFAULTS)) | st.text(max_size=4), _JSON_VALUES, max_size=5)
       .map(lambda d: json.dumps(d).encode("utf-8")))
def test_load_never_fails_whatever_is_in_the_file(content, scratch):
    """Какъвто и боклук да има в settings.json, load не гърми и връща точно ключовете от DEFAULTS."""
    path = scratch / "garbage.json"
    path.write_bytes(content)
    assert set(config.load(path)) == set(DEFAULTS)


def test_settings_saved_with_a_byte_order_mark_are_still_read(tmp_path):
    """Файл, записан от Notepad/PowerShell с BOM, е напълно валиден settings.json."""
    path = tmp_path / "settings.json"
    path.write_bytes(codecs.BOM_UTF8 + json.dumps({"scale": 1.3, "side": "left"}).encode("utf-8"))
    cfg = config.load(path)
    assert (cfg["scale"], cfg["side"]) == (1.3, "left")


@pytest.mark.parametrize("key,value",
                         [("listen", "false"), ("log_audio", "false"), ("volume", "0.5"), ("wake_words", "мими")],
                         ids=["listen", "log_audio", "volume", "wake_words"])
def test_load_keeps_the_type_of_every_setting(key, value, tmp_path):
    """Грешка от бързане в settings.json (кавички около false, низ вместо списък) не бива да стига до кода."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({key: value}, ensure_ascii=False), encoding="utf-8")
    loaded = config.load(path)[key]
    assert type(loaded) is type(DEFAULTS[key]), f"{key}: чака се {type(DEFAULTS[key]).__name__}, заредено е {loaded!r}"


def test_a_broken_settings_file_is_not_wiped_on_exit(tmp_path):
    """Една печатна грешка в settings.json не бива да струва на потребителя целия файл."""
    path = tmp_path / "settings.json"
    written = '{"discord_me": "Иван", "wake_words": ["мими", "mimi"],}'          # излишна запетая накрая
    path.write_text(written, encoding="utf-8")
    cfg = config.load(path)             # при пускане
    config.save(cfg, path)              # при изход
    kept = [p.name for p in tmp_path.iterdir() if written in p.read_text(encoding="utf-8", errors="replace")]
    assert kept, "написаното от потребителя не е запазено никъде"


def test_tests_never_touch_the_real_settings():
    """conftest.py мести данните (PIXIE_DATA) – тестовете не четат и не пишат истинския data/settings.json."""
    assert config.DATA.resolve() != (ROOT / "data").resolve()


# ---------------------------------------------------------------------- requirements.txt ↔ import-ите

OPTIONAL_EXTERNAL: set = set()      # всичко нужно е или в requirements.txt, или в самия проект


def _third_party_imports() -> dict[str, list[str]]:
    """Външните пакети, които pixie/ внася (и на най-горно ниво, и вътре във функции) → в кои файлове."""
    out: dict[str, list[str]] = {}
    for name, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                if top != "pixie" and top not in sys.stdlib_module_names and top not in OPTIONAL_EXTERNAL \
                        and name not in out.setdefault(top, []):
                    out[top].append(name)
    return out


IMPORTS = _collect(_third_party_imports, {})


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@functools.lru_cache(maxsize=None)
def _installed() -> dict:
    return dict(metadata.packages_distributions())


@functools.lru_cache(maxsize=None)
def _declared_requirements() -> frozenset[str]:
    """Пакетите от requirements.txt заедно с всичко, което те сами изискват."""
    todo = [_canon(re.split(r"[<>=!~\[;@ ]", line.strip())[0]) for line in _read(ROOT / "requirements.txt").splitlines()
            if line.strip() and not line.strip().startswith("#")]
    seen: set[str] = set()
    while todo:
        dist = todo.pop()
        if dist in seen:
            continue
        seen.add(dist)
        try:
            requires = metadata.requires(dist) or []
        except metadata.PackageNotFoundError:
            continue
        todo += [_canon(re.split(r"[<>=!~\[;@ (]", req.strip())[0]) for req in requires if "extra ==" not in req]
    return frozenset(seen)


REQUIREMENT_BUGS = {
}


@pytest.mark.parametrize("module", [
    pytest.param(module, marks=[_bug(REQUIREMENT_BUGS[module])] if module in REQUIREMENT_BUGS else [])
    for module in sorted(IMPORTS)])
def test_imported_package_is_in_requirements(module):
    """Всеки външен пакет, който pixie/ внася, е описан в requirements.txt (сам или през пакет, който го изисква)."""
    dists = {_canon(d) for d in _installed().get(module, [])} or {_canon(module)}
    users = ", ".join("pixie/" + name for name in IMPORTS[module])
    assert dists & _declared_requirements(), f"{users} внася {module}, а в requirements.txt го няма"


# ====================================================================== каквото тя казва и показва
#
# Текстовете се четат направо от кода: всичко, което стига до say(…) (изговаря се), до bubble(…) (балончето),
# до подсказка на иконата или до менюто. Променливите части (име на програма, число…) стават „•“.

CYRILLIC = f"{chr(0x0400)}-{chr(0x04FF)}"            # целият кирилски блок – за регулярни изрази
BULGARIAN = set("абвгдежзийклмнопрстуфхцчшщъьюяѝ")
# емоджи и пиктограми (кодовете са изписани с числа, за да няма невидими знаци в този файл)
_PICTURE_RANGES = ((0x1F000, 0x1FAFF), (0x2300, 0x23FF), (0x2600, 0x27BF), (0x2B00, 0x2BFF))
PICTURES = re.compile("[" + "".join(f"{chr(lo)}-{chr(hi)}" for lo, hi in _PICTURE_RANGES)
                      + chr(0xFE0F) + chr(0x200D) + "]")
SHOW_CALLS = {"setToolTip", "setWindowTitle", "showMessage", "setText", "setPlaceholderText", "setStatusTip"}
_FUNCTIONS: dict = {}            # име → (модул, функция) за функциите на ниво модул в pixie/


class _Module:
    def __init__(self, name: str, tree: ast.Module):
        self.name, self.tree = name, tree
        self.vars: dict[str, ast.AST] = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                self.vars[node.targets[0].id] = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                self.vars[node.target.id] = node.value
        self.parent = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        self.functions: dict[str, ast.AST] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions.setdefault(node.name, node)

    def enclosing(self, node):
        while node in self.parent:
            node = self.parent[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node
        return None


def _texts(expr, mod: _Module, fn, depth: int = 0) -> list[str]:
    """Всички текстове, които един израз може да даде: низ, f-низ, „а“ + „б“, „а“ if x else „б“, x or „б“,
    random.choice([...]), ШАБЛОН.format(...), ТАБЛИЦА[ключ], местна променлива, константа на модула и функция
    от pixie/, която връща текст. Каквото не се знае предварително, става „•“."""
    if depth > 6:
        return [HOLE]

    def more(e):
        return _texts(e, mod, fn, depth + 1)

    if isinstance(expr, ast.Constant):
        return [expr.value] if isinstance(expr.value, str) else [HOLE]
    if isinstance(expr, ast.JoinedStr):
        return ["".join(v.value if _str(v) is not None else HOLE for v in expr.values)]
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        return [a + b for a in more(expr.left) for b in more(expr.right)][:64]
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod):                # "… %s …" % x
        return [re.sub("%[-0-9.]*[sdrif]", HOLE, t) for t in more(expr.left)]
    if isinstance(expr, ast.IfExp):
        return more(expr.body) + more(expr.orelse)
    if isinstance(expr, ast.BoolOp):
        return [t for value in expr.values for t in more(value)]
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return [t for value in expr.elts for t in more(value)]
    if isinstance(expr, ast.Dict):
        return [t for value in expr.values if value is not None for t in more(value)]
    if isinstance(expr, ast.Subscript):                                             # РЕПЛИКИ["ключ"], ACK[0]
        return more(expr.value)
    if isinstance(expr, ast.Call):
        f = expr.func
        if isinstance(f, ast.Attribute) and f.attr == "choice" and expr.args:
            return more(expr.args[0])
        if isinstance(f, ast.Attribute) and f.attr == "format":
            return [re.sub("{[^{}]*}", HOLE, t) for t in more(f.value)]
        target = None
        if isinstance(f, ast.Name):
            target = _FUNCTIONS.get(f.id)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "self":
            target = (mod, mod.functions[f.attr]) if f.attr in mod.functions else None
        if target is not None and target[1].name not in ("say", "bubble"):
            out = [t for node in ast.walk(target[1]) if isinstance(node, ast.Return) and node.value is not None
                   for t in _texts(node.value, target[0], target[1], depth + 1)]
            return out or [HOLE]
        return [HOLE]
    if isinstance(expr, ast.Name):
        if fn is not None:
            values = [a.value for a in ast.walk(fn) if isinstance(a, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == expr.id for t in a.targets)]
            if values:
                return [t for value in values for t in more(value)]
            if expr.id in {a.arg for a in fn.args.args + fn.args.kwonlyargs}:
                return [HOLE]
        if expr.id in mod.vars:
            return _texts(mod.vars[expr.id], mod, None, depth + 1)
    return [HOLE]


def _messages() -> list[tuple[str, str, str]]:
    """(вид, текст, къде): spoken – изговаря се; shown – балонче; label – подсказка или ред от менюто."""
    mods = [_Module(name, tree) for name, tree in _trees()]
    for mod in mods:
        for node in mod.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _FUNCTIONS.setdefault(node.name, (mod, node))
    found: dict[tuple[str, str], str] = {}
    for mod in mods:
        for node in ast.walk(mod.tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = _call_name(node)
            if name == "say":
                kind = "spoken"
            elif name == "bubble":
                if len(node.args) > 1 and _str(node.args[1]) == "you":
                    continue                                     # думите на потребителя, не нейните
                kind = "shown"
            elif name in SHOW_CALLS:
                kind = "label"
            else:
                continue
            for text in _texts(node.args[0], mod, mod.enclosing(node)):
                if re.sub(r"[\W_]+", "", text.replace(HOLE, "")):        # има ли изобщо постоянен текст
                    found.setdefault((kind, text), f"{mod.name}:{node.lineno}")
    for label in MENU_LABELS:
        found.setdefault(("label", label), "menu")
    return [(kind, text, where) for (kind, text), where in found.items()]


def _violations(kind: str, text: str) -> list[str]:
    """Какво не е наред с един текст за потребителя (празен списък = всичко е наред)."""
    bad = []
    letters = [ch for ch in text if ch.isalpha()]
    foreign = sorted({ch for ch in letters if 0x0400 <= ord(ch) <= 0x04FF and ch.lower() not in BULGARIAN})
    if foreign:
        bad.append(f"букви, които ги няма в българската азбука: {foreign}")
    if OLD_NAME.search(text):
        bad.append("старото име (името идва от настройките: cfg[name])")
    if re.search(r"[A-Za-z]{2,}(?:\s+[A-Za-z]{2,})+", text):
        bad.append("изречение на английски")
    if letters and 2 * sum(ch.lower() in BULGARIAN for ch in letters) < len(letters):
        bad.append("повече латиница, отколкото кирилица")
    if text != text.strip() or "  " in text:
        bad.append("излишни интервали")
    if text[:1].isalpha() and not text[:1].isupper():
        bad.append("започва с малка буква")
    if kind == "spoken":
        if PICTURES.search(text):
            bad.append("емоджи в изговорен текст")
        if re.search(r"[*_`#<>\[\]{}|~^]|\n|\t", text):
            bad.append("markdown или знаци, които не се изговарят")
    if kind in ("spoken", "shown"):
        last = text.rstrip()[-1:]
        if last != HOLE and last not in tuple(".!?…") and not (kind == "shown" and unicodedata.category(last) == "So"):
            bad.append("изречението не завършва с препинателен знак")
    return bad


MESSAGES = _collect(_messages, [])
TEXT_BUGS: dict = {   # (поправено: подсказката на иконата е „Сора“)
    ("label", "Сора"): "BUG: подсказката на иконата до часовника (ui.Tray вика setToolTip със „Сора“) още показва "
                       "старото име – трябва да идва от настройките (cfg name = Сора)",
}


@pytest.mark.parametrize("kind,text,where", [
    pytest.param(kind, text, where, id=test_id,
                 marks=[_bug(TEXT_BUGS[(kind, text)])] if (kind, text) in TEXT_BUGS else [])
    for (kind, text, where), test_id in zip(MESSAGES, _ids(f"{kind}_{where}" for kind, _text, where in MESSAGES))])
def test_what_she_says_and_shows_is_clean_bulgarian(kind, text, where):
    """Всяка нейна реплика: само български букви, без старото име, без английски изречения; изговореното е без
    емоджи и markdown; изреченията започват с главна буква и завършват с препинателен знак."""
    bad = _violations(kind, text)
    assert not bad, f"{where}: „{text}“ – " + "; ".join(bad)


def test_help_text_is_clean_bulgarian():
    """Помощният текст се изговаря целият – важат същите правила като за всяка реплика."""
    assert _violations("spoken", HELP) == []


def _taught_examples() -> list[tuple[str, str]]:
    """Команди, на които тя сама учи на глас: „…например: •, отвори Ютуб.“, „Кажи: •, събуди се, и ще дойда.“"""
    out: dict[str, str] = {}
    for kind, text, where in MESSAGES:
        if kind == "spoken":
            for example in re.findall(r":\s*" + HOLE + r",\s*([^,.!?" + HOLE + r"]+)", text):
                out.setdefault(example.strip(), where)
    return list(out.items())


TAUGHT = _collect(_taught_examples, [])


@pytest.mark.parametrize("example,where", TAUGHT, ids=_ids(example for example, _where in TAUGHT))
def test_command_she_teaches_aloud_really_works(example, where):
    """Щом тя казва „кажи: <Име>, <нещо>“, това <нещо> трябва да е команда, която разбира."""
    heard, cmd = _hear(f"{NAME}, {example}")
    assert heard and cmd is not None, f"{where}: учи „{NAME}, {example}“, а това не е команда"


# ====================================================================== чистота на кода

def _sources(group: str) -> list[Path]:
    if group == "brave_ext":
        return sorted((ROOT / group).glob("*.js")) + sorted((ROOT / group).glob("*.json"))
    return sorted((ROOT / group).glob("*.py"))


def _line(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


@pytest.mark.parametrize("group", ["pixie", "tools", "brave_ext", "tests"])
def test_no_control_characters_in_source(group):
    """Пазим се от „невидими“ знаци: backslash-b в регулярен израз, превърнат в backspace от обвивката (случвало
    се е три пъти в този проект) – изразът изглежда същият, а вече не хваща нищо."""
    files = _sources(group)
    assert files, f"няма файлове в {group}/"
    bad = []
    for path in files:
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            bad.append(f"{path.name}: не е UTF-8 ({exc.reason} при байт {exc.start})")
            continue
        bad += [f"{path.name}:{_line(text, i)} U+{ord(ch):04X}" for i, ch in enumerate(text)
                if (ch < " " and ch not in "\t\n\r") or ch == "\x7f"]
    assert not bad, bad[:10]


def _invisible(ch: str) -> bool:
    code = ord(ch)
    return (0x80 <= code <= 0x9F or code in (0xAD, 0x200B, 0x200C, 0x2028, 0x2029, 0x2060, 0xFEFF)
            or 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069 or (unicodedata.category(ch) == "Zs" and ch != " "))


def test_no_invisible_characters_in_product_code():
    """Знаци, които не се виждат, но променят смисъла: неразделим интервал в регулярен израз, знак с нулева
    ширина, BOM, обръщане на посоката на текста. (Тестовете могат да ги ползват като данни, но изписани
    с кодовете им.)"""
    bad = []
    for group in ("pixie", "tools", "brave_ext"):
        for path in _sources(group):
            text = path.read_bytes().decode("utf-8", errors="replace")
            bad += [f"{group}/{path.name}:{_line(text, i)} U+{ord(ch):04X}" for i, ch in enumerate(text)
                    if ch > "\x7f" and _invisible(ch)]
    assert not bad, bad[:10]


def test_no_latin_letters_hidden_in_cyrillic_words():
    """„с“ и „c“, „а“ и „a“, „о“ и „o“ изглеждат еднакво. Латинска буква в кирилска дума в правило на двигателя
    значи команда, която никога не се разпознава – и никой не вижда защо."""
    bad = []
    for name, tree in _trees():
        for node in ast.walk(tree):
            if _str(node) is None:
                continue
            text = re.sub(r"\x5c[A-Za-z]", " ", node.value)            # \b \s \w \d от регулярните изрази
            text = re.sub(r"\[[^\]]*\]", " ", text)                    # класове като [a-zа-я0-9]
            bad += [f"{name}:{node.lineno} {word!r}" for word in re.findall(f"[A-Za-z{CYRILLIC}]+", text)
                    if re.search("[A-Za-z]", word) and re.search(f"[{CYRILLIC}]", word)]
    assert not bad, bad[:10]


def test_no_print_left_in_pixie_modules():
    """Асистентът върви без конзола (pythonw) и конзолата на Windows е cp1252 – print на кирилица гърми.
    За съобщения има logging."""
    bad = [f"{name}:{node.lineno}" for name, tree in _trees() for node in ast.walk(tree)
           if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"]
    assert not bad, f"print() в pixie/: {bad}"


# ---------------------------------------------------------------------- import без странични ефекти

# pixie/__main__.py НЕ е в списъка: неговата работа е точно да пусне асистента (с микрофона).
IMPORTABLE = ["pixie" if name == "__init__.py" else "pixie." + name[:-3] for name in MODULES if name != "__main__.py"]

IMPORT_PROBE = '''
import io, json, os, socket, subprocess, sys, threading, types

if sys.argv[1].endswith("__main__"):
    raise SystemExit("never import __main__ here")
events = []


def trap(kind):
    def blocked(*args, **kwargs):
        events.append(kind)
        raise RuntimeError("side effect at import: " + kind)
    return blocked


for name in ("connect", "connect_ex", "bind", "sendto"):
    setattr(socket.socket, name, trap("socket." + name))
socket.create_connection = trap("socket.create_connection")
socket.getaddrinfo = trap("socket.getaddrinfo")
subprocess.Popen.__init__ = trap("subprocess.Popen")
os.system = trap("os.system")
if hasattr(os, "startfile"):
    os.startfile = trap("os.startfile")


class Muted(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return trap("sounddevice." + name)


sys.modules["sounddevice"] = Muted("sounddevice")
before = {t.ident for t in threading.enumerate()}
printed = io.StringIO()
real_stdout, sys.stdout = sys.stdout, printed
error = ""
try:
    __import__(sys.argv[1])
except BaseException as exc:
    error = type(exc).__name__ + ": " + str(exc)
finally:
    sys.stdout = real_stdout
qt = sys.modules.get("PySide6.QtCore")
data = os.environ.get("PIXIE_DATA", "")
print(json.dumps({
    "error": error,
    "events": events,
    "threads": sorted(t.name for t in threading.enumerate() if t.ident not in before),
    "qt_app": bool(qt is not None and qt.QCoreApplication.instance() is not None),
    "printed": printed.getvalue()[:300],
    "data_dir_created": bool(data) and os.path.exists(data),
    "files_in_cwd": sorted(os.listdir(".")),
}))
'''


@pytest.fixture(scope="module")
def import_reports(tmp_path_factory) -> dict:
    """Всеки модул се зарежда в собствен чист процес с капани за мрежа, процеси и звук. Процесите вървят
    успоредно, затова цялата проверка отнема секунда-две."""
    base = tmp_path_factory.mktemp("imports")

    def probe(module: str) -> dict:
        cwd = base / module.replace(".", "_")
        cwd.mkdir()
        try:
            out = subprocess.run([sys.executable, "-X", "utf8", "-c", IMPORT_PROBE, module], cwd=str(cwd),
                                 env=_child_env(base / "data" / module), capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=120)
        except subprocess.TimeoutExpired:
            return {"error": "не се зареди за 120 секунди"}
        try:
            report = json.loads(out.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            report = {"error": f"процесът не върна отчет (код {out.returncode})"}
        report["stderr"] = out.stderr[-600:]
        return report

    with ThreadPoolExecutor(max_workers=min(16, len(IMPORTABLE))) as pool:
        return dict(zip(IMPORTABLE, pool.map(probe, IMPORTABLE)))


@pytest.mark.parametrize("module", IMPORTABLE)
def test_module_imports_without_side_effects(module, import_reports):
    """Самото import не бива да прави нищо: нито нишка, нито прозорец, нито мрежа, звук, процес, файл или текст
    на екрана. Иначе зареждането на модул за тест може да пусне микрофона или да проговори в разговора на
    потребителя."""
    report = import_reports[module]
    assert not report.get("error"), f"{module} не се зарежда чисто: {report['error']}\n{report.get('stderr', '')}"
    assert report["events"] == [], f"{module} посяга към света още при import: {report['events']}"
    assert report["threads"] == [], f"{module} пуска нишки при import: {report['threads']}"
    assert report["qt_app"] is False, f"{module} създава QApplication при import"
    assert report["printed"] == "", f"{module} печата при import: {report['printed']!r}"
    assert report["data_dir_created"] is False, f"{module} създава папката с данни при import"
    assert report["files_in_cwd"] == [], f"{module} оставя файлове в текущата папка: {report['files_in_cwd']}"
