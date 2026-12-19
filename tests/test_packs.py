"""Свои команди (pixie/packs.py + Assistant.do_pack): проверка при четенето, презареждане, точно и по смисъл
съвпадение, ред на изпълнение през фалшивите части. Нищо не пипа истинския компютър."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from pixie import intents, packs
from pixie.assistant import Assistant
from pixie.config import DEFAULTS
from pixie.packs import PackError, PackStore, check_step, parse_command, parse_text
from test_assistant import (FakeApps, FakeBrowser, FakeLLM, FakePC, FakeSpeaker, FakeSTT, FakeUI, text)
from test_intents import BASE, FakeEmbedder

ROOT = Path(__file__).resolve().parent.parent

GOOD = """
[[command]]
name = "геймърски режим"
phrases = ["геймърски режим", "време е за игри", "пускай игрите"]
say = "Пускам геймърския режим."
steps = [ { app = "Discord" }, { app = "Steam" }, { open = "https://www.twitch.tv" }, { wait = 0.01 }, { volume = 40 } ]
"""


def cmd(**kw) -> dict:
    d = {"name": "тест", "phrases": ["тест команда"], "steps": [{"say": "здрасти"}]}
    d.update(kw)
    return d


def store_with(tmp_path, source: str = GOOD, **kw) -> PackStore:
    path = tmp_path / "commands.toml"
    path.write_text(source, encoding="utf-8")
    s = PackStore(path=path, example=tmp_path / "none.toml", check_every=0, **kw)
    s.check(force=True)
    return s


# ---------------------------------------------------------------- стъпки: валидни

@pytest.mark.parametrize("step,expect", [
    ({"open": "https://www.twitch.tv"}, ("open", "https://www.twitch.tv")),
    ({"open": "http://example.com/a?b=1"}, ("open", "http://example.com/a?b=1")),
    ({"app": "Discord"}, ("app", "Discord")),
    ({"app": "Counter-Strike 2"}, ("app", "Counter-Strike 2")),
    ({"keys": "Control+c"}, ("keys", "Control+c")),
    ({"keys": "Enter"}, ("keys", "Enter")),
    ({"keys": "Alt+Tab"}, ("keys", "Alt+Tab")),
    ({"type": "здравей"}, ("type", "здравей")),
    ({"say": "готово"}, ("say", "готово")),
    ({"volume": 40}, ("volume", 40)),
    ({"volume": 0}, ("volume", 0)),
    ({"volume": 100}, ("volume", 100)),
    ({"volume": 55.0}, ("volume", 55)),
    ({"youtube": "lofi hip hop"}, ("youtube", "lofi hip hop")),
    ({"search": "времето в София"}, ("search", "времето в София")),
    ({"wait": 1}, ("wait", 1.0)),
    ({"wait": 0}, ("wait", 0.0)),
    ({"wait": 5}, ("wait", 5.0)),
    ({"wait": 0.25}, ("wait", 0.25)),
])
def test_valid_steps(step, expect):
    assert check_step(step) == expect


def test_valid_run_exe_with_args(tmp_path):
    exe = tmp_path / "game.exe"
    exe.write_bytes(b"MZ")
    assert check_step({"run": str(exe), "args": ["-windowed", "-w", "1920"]}) == ("run", (str(exe), ["-windowed", "-w", "1920"]))


@pytest.mark.parametrize("ext", [".exe", ".lnk", ".url", ".EXE", ".Lnk"])
def test_valid_run_extensions(tmp_path, ext):
    f = tmp_path / f"thing{ext}"
    f.write_bytes(b"x")
    assert check_step({"run": str(f)})[0] == "run"


# ---------------------------------------------------------------- стъпки: всяка грешка

@pytest.mark.parametrize("step,why", [
    ("отвори", "таблица"),
    ({}, "едно действие"),
    ({"open": "https://a.bg", "app": "Discord"}, "едно действие"),
    ({"fly": "moon"}, "непознато"),
    ({"say": "здрасти", "args": ["x"]}, "args"),
    ({"open": "javascript:alert(1)"}, "http"),
    ({"open": "file:///C:/Windows/System32/cmd.exe"}, "http"),
    ({"open": "ftp://example.com/x"}, "http"),
    ({"open": "data:text/html,hi"}, "http"),
    ({"open": "twitch.tv"}, "http"),
    ({"open": "https://"}, "http"),
    ({"open": "https://exa mple.com"}, "интервали"),
    ({"open": ""}, "празно"),
    ({"open": 5}, "текст"),
    ({"app": ""}, "празно"),
    ({"app": 3}, "текст"),
    ({"app": "PowerShell"}, "забранен"),
    ({"app": "Windows Terminal"}, "забранен"),
    ({"app": "Command Prompt"}, "забранен"),
    ({"app": "Registry Editor"}, "забранен"),
    ({"app": "x" * 81}, "дълго"),
    ({"keys": ""}, "празно"),
    ({"keys": "Control+Невъзможен"}, "клавиш"),
    ({"keys": "Control+"}, "клавиш"),
    ({"keys": 5}, "текст"),
    ({"type": ""}, "празно"),
    ({"type": "a" * 501}, "дълго"),
    ({"type": "a\x07b"}, "управляващи"),
    ({"say": ""}, "празно"),
    ({"say": "a" * 301}, "дълго"),
    ({"volume": 101}, "между"),
    ({"volume": -1}, "между"),
    ({"volume": "40"}, "число"),
    ({"volume": True}, "число"),
    ({"volume": float("nan")}, "между"),
    ({"youtube": ""}, "празно"),
    ({"search": 7}, "текст"),
    ({"wait": 5.01}, "между"),
    ({"wait": 60}, "между"),
    ({"wait": -1}, "между"),
    ({"wait": "1"}, "число"),
    ({"wait": False}, "число"),
])
def test_invalid_steps(step, why):
    with pytest.raises(PackError, match=why):
        check_step(step)


def test_run_rejects_missing_file(tmp_path):
    with pytest.raises(PackError, match="не съществува"):
        check_step({"run": str(tmp_path / "ghost.exe")})


@pytest.mark.parametrize("name", ["cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "regedit.exe", "bash.exe",
                                  "rundll32.exe", "mshta.exe", "taskkill.exe", "python.exe"])
def test_run_rejects_dangerous_programs(tmp_path, name):
    f = tmp_path / name
    f.write_bytes(b"MZ")
    with pytest.raises(PackError, match="забранените"):
        check_step({"run": str(f)})


@pytest.mark.parametrize("name", ["script.bat", "script.cmd", "script.ps1", "thing.vbs", "thing.js", "doc.txt", "noext"])
def test_run_rejects_other_extensions(tmp_path, name):
    f = tmp_path / name
    f.write_text("x")
    with pytest.raises(PackError, match="разрешени са само"):
        check_step({"run": str(f)})


def test_run_rejects_relative_and_parent_paths(tmp_path):
    with pytest.raises(PackError, match="пълен"):
        check_step({"run": "game.exe"})
    with pytest.raises(PackError, match="пълен"):
        check_step({"run": "sub/game.exe"})
    f = tmp_path / "game.exe"
    f.write_bytes(b"MZ")
    with pytest.raises(PackError, match=r"\.\."):
        check_step({"run": str(tmp_path / "sub" / ".." / "game.exe")})


def test_run_rejects_directory_named_like_exe(tmp_path):
    d = tmp_path / "dir.exe"
    d.mkdir()
    with pytest.raises(PackError, match="не съществува"):
        check_step({"run": str(d)})


def test_run_args_rules(tmp_path):
    exe, lnk = tmp_path / "g.exe", tmp_path / "g.lnk"
    exe.write_bytes(b"MZ")
    lnk.write_bytes(b"L")
    with pytest.raises(PackError, match="args"):
        check_step({"run": str(lnk), "args": ["x"]})
    with pytest.raises(PackError, match="args"):
        check_step({"run": str(exe), "args": "x"})
    with pytest.raises(PackError, match="args"):
        check_step({"run": str(exe), "args": [1]})
    with pytest.raises(PackError, match="args"):
        check_step({"run": str(exe), "args": ["a"] * 21})
    with pytest.raises(PackError, match="управляващи"):
        check_step({"run": str(exe), "args": ["a\x07"]})
    assert check_step({"run": str(exe), "args": []})[1][1] == []


# ---------------------------------------------------------------- команда

def test_parse_command_minimal_and_full():
    p = parse_command(cmd())
    assert p.name == "тест" and p.steps == [("say", "здрасти")] and p.label == "pack:тест"
    full = parse_command(cmd(say="Започваме.", steps=[{"wait": 1}, {"volume": 30}]))
    assert full.say == "Започваме." and [s[0] for s in full.steps] == ["wait", "volume"]


def test_command_with_only_say_is_valid():
    p = parse_command({"name": "поздрав", "phrases": ["здравей сора"], "say": "Здравей!"})
    assert p.steps == [] and p.say == "Здравей!"


@pytest.mark.parametrize("raw,why", [
    ("не таблица", "таблица"),
    (cmd(name=""), "name"),
    (cmd(name=5), "name"),
    (cmd(name="н" * 61), "name"),
    ({"phrases": ["а б"], "steps": [{"say": "x"}]}, "name"),
    (cmd(phrases=[]), "phrases"),
    (cmd(phrases="тест"), "phrases"),
    (cmd(phrases=[""]), "празно"),
    (cmd(phrases=[5]), "текст"),
    (cmd(phrases=["..."]), "няма думи"),
    (cmd(phrases=["а" * 121]), "дълго"),
    (cmd(phrases=["а б"] * 61), "дълъг"),
    (cmd(say=5), "say"),
    (cmd(say=""), "say"),
    (cmd(steps="не списък"), "steps"),
    (cmd(steps=[{"say": "x"}] * 31), "дълъг"),
    (cmd(steps=[]), "нито стъпки"),
    (cmd(steps=[{"wait": 9}]), "стъпка 1"),
    (cmd(steps=[{"say": "ok"}, {"open": "ftp://x.y"}]), "стъпка 2"),
    (cmd(extra="x"), "непознат ключ"),
    (cmd(phrase=["а"]), "непознат ключ"),
])
def test_invalid_commands(raw, why):
    with pytest.raises(PackError, match=why):
        parse_command(raw)


def test_every_step_error_names_the_step_number():
    with pytest.raises(PackError, match=r"стъпка 3: .*http"):
        parse_command(cmd(steps=[{"say": "a"}, {"wait": 1}, {"open": "mailto:x@y.z"}]))


# ---------------------------------------------------------------- файл

def test_parse_text_good():
    ps, warns = parse_text(GOOD)
    assert [p.name for p in ps] == ["геймърски режим"] and warns == []
    assert [s[0] for s in ps[0].steps] == ["app", "app", "open", "wait", "volume"]


def test_parse_text_skips_bad_command_and_keeps_good():
    src = GOOD + """
[[command]]
name = "лоша"
phrases = ["лоша команда"]
steps = [ { open = "javascript:1" } ]
"""
    ps, warns = parse_text(src, "commands.toml")
    assert [p.name for p in ps] == ["геймърски режим"]
    assert len(warns) == 1 and "commands.toml" in warns[0] and "лоша" in warns[0] and "http" in warns[0]


def test_duplicate_names_and_phrases_are_skipped():
    src = GOOD + """
[[command]]
name = "ГЕЙМЪРСКИ режим"
phrases = ["друго изречение"]
say = "x"

[[command]]
name = "друга"
phrases = ["Време е за игри!"]
say = "x"
"""
    ps, warns = parse_text(src)
    assert len(ps) == 1 and len(warns) == 2
    assert "същото име" in warns[0] and "вече вика" in warns[1]


def test_command_table_must_be_a_list():
    with pytest.raises(PackError):
        parse_text('command = "x"')


def test_broken_toml_raises_decode_error():
    import tomllib
    with pytest.raises(tomllib.TOMLDecodeError):
        parse_text("[[command]\nname = ")


# ---------------------------------------------------------------- магазинът: четене и презареждане

def test_store_loads_and_finds_exact(tmp_path):
    s = store_with(tmp_path)
    assert [p.name for p in s.packs] == ["геймърски режим"]
    for said in ("геймърски режим", "Геймърски режим!", "ВРЕМЕ Е ЗА ИГРИ", "моля те пускай игрите", "пускай игрите моля"):
        assert s.find_exact(said).name == "геймърски режим", said


@pytest.mark.parametrize("said", ["геймърски", "режим", "пускай", "геймърски режим и още нещо", "", "   ", "време за игри"])
def test_exact_requires_the_whole_phrase(tmp_path, said):
    assert store_with(tmp_path).find_exact(said) is None


def test_reload_when_file_changes(tmp_path):
    s = store_with(tmp_path)
    assert len(s.packs) == 1
    s.path.write_text(GOOD + '\n[[command]]\nname = "втора"\nphrases = ["втора команда"]\nsay = "ей"\n', encoding="utf-8")
    assert s.check() is True
    assert [p.name for p in s.packs] == ["геймърски режим", "втора"]
    assert s.find_exact("втора команда").name == "втора"


def test_no_reload_when_unchanged(tmp_path):
    s = store_with(tmp_path)
    assert s.check() is False
    first = s.packs
    s.find_exact("нещо")
    assert s.packs is first


def test_lookup_reloads_by_itself(tmp_path):
    s = store_with(tmp_path)
    s.path.write_text(GOOD.replace("геймърски режим\", \"време", "геймърски режим\", \"нова фраза\", \"време"), encoding="utf-8")
    assert s.find_exact("нова фраза") is not None


def test_check_is_throttled(tmp_path):
    s = store_with(tmp_path)
    s.check_every = 3600
    s._next_check = 0
    s.check()
    s.path.write_text(GOOD + "\n", encoding="utf-8")
    assert s.check() is False                    # още е в паузата между проверките
    assert s.check(force=True) is True


def test_on_change_called_on_reload(tmp_path):
    calls = []
    s = store_with(tmp_path, on_change=lambda: calls.append(1))
    assert calls == [1]
    s.path.write_text(GOOD + "\n# нов ред\n", encoding="utf-8")
    s.check()
    assert calls == [1, 1]


def test_on_change_exception_is_survived(tmp_path):
    def boom():
        raise RuntimeError("x")
    s = store_with(tmp_path, on_change=boom)
    assert len(s.packs) == 1


def test_broken_toml_keeps_last_good_commands(tmp_path, caplog):
    s = store_with(tmp_path)
    s.path.write_text("[[command]\nname = ", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="pixie.packs"):
        assert s.check() is True
    assert [p.name for p in s.packs] == ["геймърски режим"]
    assert s.find_exact("геймърски режим") is not None
    assert any("commands.toml" in r.message and "счупен" in r.message for r in caplog.records)
    assert s.warnings and "счупен" in s.warnings[0]
    s.path.write_text(GOOD.replace("геймърски режим", "нов режим"), encoding="utf-8")
    s.check()
    assert [p.name for p in s.packs] == ["нов режим"]


def test_broken_toml_at_first_load_gives_no_commands(tmp_path):
    s = store_with(tmp_path, "това не е toml [[")
    assert s.packs == [] and s.find_exact("каквото и да е") is None


def test_wrong_structure_does_not_crash(tmp_path):
    s = store_with(tmp_path, 'command = "x"')
    assert s.packs == []


def test_binary_garbage_does_not_crash(tmp_path):
    path = tmp_path / "commands.toml"
    path.write_bytes(b"\xff\xfe\x00garbage\x80")
    s = PackStore(path=path, example=tmp_path / "x", check_every=0)
    s.check(force=True)
    assert s.packs == []


def test_utf8_bom_is_accepted(tmp_path):
    path = tmp_path / "commands.toml"
    path.write_bytes(b"\xef\xbb\xbf" + GOOD.encode("utf-8"))
    s = PackStore(path=path, example=tmp_path / "x", check_every=0)
    s.check(force=True)
    assert len(s.packs) == 1


def test_deleted_file_means_no_commands(tmp_path):
    s = store_with(tmp_path)
    s.path.unlink()
    assert s.check() is True and s.packs == []


def test_missing_file_is_fine(tmp_path):
    s = PackStore(path=tmp_path / "nope.toml", example=tmp_path / "x", check_every=0)
    assert s.check(force=True) in (True, False) and s.packs == []
    assert s.find_exact("нещо") is None


def test_one_warning_per_bad_command(tmp_path, caplog):
    src = GOOD + """
[[command]]
name = "лоша една"
phrases = ["лоша една"]
steps = [ { wait = 99 } ]

[[command]]
name = "лоша две"
phrases = []
"""
    with caplog.at_level(logging.WARNING, logger="pixie.packs"):
        s = store_with(tmp_path, src)
    msgs = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert len(msgs) == 2 and len(s.packs) == 1
    assert "лоша една" in msgs[0] and "commands.toml" in msgs[0] and "между" in msgs[0]
    assert "лоша две" in msgs[1] and "phrases" in msgs[1]


def test_get_and_has_label_and_phrases(tmp_path):
    s = store_with(tmp_path)
    assert s.get("геймърски режим") is not None and s.get("няма такава") is None
    assert s.has_label("pack:геймърски режим") and not s.has_label("pack:няма") and not s.has_label("stop")
    ph = s.phrases()
    assert list(ph) == ["pack:геймърски режим"] and "време е за игри" in ph["pack:геймърски режим"]


def test_concurrent_lookups_while_file_changes(tmp_path):
    s = store_with(tmp_path)
    errors, stop = [], threading.Event()

    def reader():
        while not stop.is_set():
            try:
                s.find_exact("геймърски режим")
            except Exception as e:                     # pragma: no cover
                errors.append(e)

    ts = [threading.Thread(target=reader) for _ in range(4)]
    for t in ts:
        t.start()
    for i in range(15):
        s.path.write_text(GOOD + f"\n# {i}\n" + ("[[" if i % 5 == 4 else ""), encoding="utf-8")
        s.check(force=True)
    stop.set()
    for t in ts:
        t.join(10)
    assert not errors


# ---------------------------------------------------------------- пример и първо пускане

def test_example_is_copied_only_when_missing(tmp_path):
    example = tmp_path / "ex.toml"
    example.write_text(GOOD, encoding="utf-8")
    s = PackStore(path=tmp_path / "data" / "commands.toml", example=example)
    assert s.ensure_file() is True
    assert (tmp_path / "data" / "commands.toml").read_text(encoding="utf-8") == GOOD
    (tmp_path / "data" / "commands.toml").write_text("# мое\n", encoding="utf-8")
    assert s.ensure_file() is False
    assert (tmp_path / "data" / "commands.toml").read_text(encoding="utf-8") == "# мое\n"


def test_no_example_no_copy(tmp_path):
    s = PackStore(path=tmp_path / "commands.toml", example=tmp_path / "missing.toml")
    assert s.ensure_file() is False and not (tmp_path / "commands.toml").exists()


def test_shipped_example_is_valid_and_documented():
    src = (ROOT / packs.EXAMPLE_NAME).read_text(encoding="utf-8")
    ps, warns = parse_text(src, packs.EXAMPLE_NAME)
    assert warns == []
    assert len(ps) >= 3
    apps = {v for p in ps for k, v in p.steps if k == "app"}
    assert {"Discord", "Steam", "Counter-Strike 2", "Visual Studio Code", "Spotify"} <= apps
    head = src.split("\n[[command]]\n")[0]
    assert head.count("#") > 15 and any(w in head for w in ("phrases", "steps")) and "стъпки" in head
    for key in packs.STEP_KEYS:
        assert key in head, key


def test_shipped_example_phrases_do_not_shadow_builtins():
    from pixie import commands
    ps, _ = parse_text((ROOT / packs.EXAMPLE_NAME).read_text(encoding="utf-8"))
    for p in ps:
        for ph in p.phrases:
            assert commands.parse(ph, raw=ph) is None, ph


# ---------------------------------------------------------------- Assistant

class Log:
    def __init__(self):
        self.events: list = []


class RSpeaker(FakeSpeaker):
    def __init__(self, log):
        super().__init__()
        self.log = log

    def say(self, text, to_mic=False):
        super().say(text, to_mic)
        self.log.events.append(("say", text))


class RApps(FakeApps):
    KNOWN = {"discord": "Discord", "steam": "Steam", "spotify": "Spotify"}

    def __init__(self, log):
        super().__init__()
        self.log = log

    def find(self, name):
        n = self.KNOWN.get(name.lower())
        return {"name": n, "id": n} if n else None

    def launch(self, item):
        super().launch(item)
        self.log.events.append(("launch", item["name"]))


class RPC(FakePC):
    def __init__(self, log):
        super().__init__()
        self.log = log

    def press(self, k):
        super().press(k)
        self.log.events.append(("press", k))

    def type_text(self, t):
        super().type_text(t)
        self.log.events.append(("type", t))

    def set_volume(self, v):
        self.log.events.append(("volume", v))
        return super().set_volume(v)


class RBrowser(FakeBrowser):
    def __init__(self, log):
        super().__init__()
        self.log = log

    def open(self, url=None):
        super().open(url)
        self.log.events.append(("open", url))

    def youtube(self, q):
        super().youtube(q)
        self.log.events.append(("youtube", q))

    def search(self, q):
        self.log.events.append(("search", q))
        return super().search(q)


def build(tmp_path, source: str = GOOD, llm=None, matcher=None, **cfg):
    log = Log()
    c = dict(DEFAULTS)
    c["wake_words"] = ["сора"]
    c["name"] = "Сора"
    c.update(cfg)
    store = store_with(tmp_path, source)
    sp, stt = RSpeaker(log), FakeSTT([])
    a = Assistant(c, sp, stt, stt, llm or FakeLLM(), RBrowser(log), RApps(log), RPC(log), FakeUI(),
                  intents=matcher, packs=store)
    a.log = log
    return a, sp, store


def test_exact_phrase_runs_all_steps_in_order(tmp_path):
    a, sp, _ = build(tmp_path)
    text(a, "геймърски режим", True)
    assert a.log.events == [("say", "Пускам геймърския режим."), ("launch", "Discord"), ("launch", "Steam"),
                            ("open", "https://www.twitch.tv"), ("volume", 40)]
    assert a.handled[-1].intent == "pack"


def test_every_step_type_goes_through_the_fakes(tmp_path):
    exe = tmp_path / "g.exe"
    exe.write_bytes(b"MZ")
    src = f"""
[[command]]
name = "всичко"
phrases = ["направи всичко"]
steps = [ {{ say = "едно" }}, {{ keys = "Control+c" }}, {{ type = "текст" }}, {{ volume = 20 }}, {{ youtube = "музика" }},
          {{ search = "времето" }}, {{ app = "Spotify" }}, {{ open = "https://github.com" }}, {{ run = '{exe}', args = ["-x"] }} ]
"""
    ran = []
    a, sp, _ = build(tmp_path, src)
    orig = packs.launch_file
    packs.launch_file = lambda p, args: ran.append((p, args))
    try:
        text(a, "направи всичко", True)
    finally:
        packs.launch_file = orig
    assert [e[0] for e in a.log.events] == ["say", "press", "type", "volume", "youtube", "search", "launch", "open"]
    assert ("press", "Control+c") in a.log.events and ("type", "текст") in a.log.events
    assert ran == [(str(exe), ["-x"])]


def test_pack_beats_the_builtin_parser(tmp_path):
    src = '[[command]]\nname = "моят стоп"\nphrases = ["стоп"]\nsay = "Мой стоп."\n'
    a, sp, _ = build(tmp_path, src)
    text(a, "стоп", True)
    assert a.handled[-1].intent == "pack" and sp.said == ["Мой стоп."]


def test_builtin_still_works_for_other_sentences(tmp_path):
    a, sp, _ = build(tmp_path)
    text(a, "колко е часът", True)
    assert a.handled[-1].intent == "time"


def test_pack_with_wake_word(tmp_path):
    a, sp, _ = build(tmp_path)
    text(a, "Сора, време е за игри")
    assert a.handled[-1].intent == "pack" and ("launch", "Steam") in a.log.events


def test_pack_not_run_while_sleeping(tmp_path):
    a, sp, _ = build(tmp_path)
    a.sleeping = True
    text(a, "геймърски режим", True)
    assert a.log.events == []


def test_unknown_app_is_skipped_and_rest_continues(tmp_path):
    src = '[[command]]\nname = "х"\nphrases = ["пусни х"]\nsteps = [ { app = "Нещо Непознато" }, { volume = 10 } ]\n'
    a, sp, _ = build(tmp_path, src)
    text(a, "пусни х", True)
    assert a.log.events == [("volume", 10)]


def test_blocked_app_is_never_launched_at_run_time(tmp_path):
    a, sp, _ = build(tmp_path)
    a.apps.KNOWN = dict(a.apps.KNOWN, powershell="PowerShell")
    a._pack_step("app", "powershell")
    a._pack_step("app", "Windows Terminal")
    assert a.apps.launched == []


def test_blocked_app_in_file_is_rejected_at_load(tmp_path):
    src = '[[command]]\nname = "х"\nphrases = ["пусни х"]\nsteps = [ { app = "PowerShell" } ]\n'
    a, sp, store = build(tmp_path, src)
    assert store.packs == [] and "забранен" in store.warnings[0]
    llm = a.llm
    text(a, "пусни х", True)
    assert a.apps.launched == [] and llm.routed


def test_run_file_that_vanished_is_not_started(tmp_path):
    exe = tmp_path / "g.exe"
    exe.write_bytes(b"MZ")
    src = f'[[command]]\nname = "р"\nphrases = ["пусни р"]\nsteps = [ {{ run = \'{exe}\' }}, {{ volume = 5 }} ]\n'
    ran = []
    a, sp, _ = build(tmp_path, src)
    exe.unlink()
    orig = packs.launch_file
    packs.launch_file = lambda p, args: ran.append(p)
    try:
        text(a, "пусни р", True)
    finally:
        packs.launch_file = orig
    assert ran == [] and ("volume", 5) in a.log.events        # следващата стъпка пак върви


def test_launch_file_uses_no_shell(monkeypatch, tmp_path):
    seen = {}

    class P:
        def __init__(self, argv, **kw):
            seen["argv"], seen["kw"] = argv, kw
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", P)
    packs.launch_file(str(tmp_path / "g.exe"), ["-a", "b c"])
    assert seen["argv"] == [str(tmp_path / "g.exe"), "-a", "b c"] and seen["kw"]["shell"] is False


def test_launch_file_shortcuts_use_startfile(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(os, "startfile", lambda p: seen.append(p), raising=False)
    packs.launch_file(str(tmp_path / "g.lnk"), [])
    assert seen == [str(tmp_path / "g.lnk")]


def test_wait_is_interruptible(tmp_path):
    src = '[[command]]\nname = "в"\nphrases = ["чакай малко"]\nsteps = [ { say = "а" }, { wait = 5 }, { say = "б" } ]\n'
    a, sp, _ = build(tmp_path, src)
    threading.Timer(0.15, a._abort.set).start()
    t0 = time.monotonic()
    a.do_pack(__import__("pixie.commands", fromlist=["Command"]).Command("pack", {"name": "в"}, "чакай малко"))
    assert time.monotonic() - t0 < 2 and a.log.events == [("say", "а")]


def test_wait_really_waits(tmp_path):
    src = '[[command]]\nname = "в"\nphrases = ["чакай малко"]\nsteps = [ { wait = 0.2 }, { volume = 1 } ]\n'
    a, sp, _ = build(tmp_path, src)
    t0 = time.monotonic()
    text(a, "чакай малко", True)
    assert time.monotonic() - t0 >= 0.15 and a.log.events == [("volume", 1)]


def test_one_failing_step_does_not_stop_the_rest(tmp_path):
    a, sp, _ = build(tmp_path)

    def boom(url=None):
        raise RuntimeError("браузърът се счупи")
    a.browser.open = boom
    text(a, "геймърски режим", True)
    assert ("volume", 40) in a.log.events and ("launch", "Steam") in a.log.events


def test_pack_removed_from_file_after_matching(tmp_path):
    a, sp, store = build(tmp_path)
    from pixie.commands import Command
    store.path.write_text("", encoding="utf-8")
    store.check(force=True)
    a.do_pack(Command("pack", {"name": "геймърски режим"}, "x"))
    assert sp.said == ["Тази команда вече я няма."]


def test_packs_switch_in_config(tmp_path):
    a, sp, _ = build(tmp_path, packs=False)
    text(a, "геймърски режим", True)
    assert ('launch', 'Discord') not in a.log.events and a.llm.routed


def test_assistant_without_packs_is_unchanged():
    a = Assistant(dict(DEFAULTS, wake_words=["сора"]), FakeSpeaker(), FakeSTT([]), FakeSTT([]), FakeLLM(), FakeBrowser(),
                  FakeApps(), FakePC(), FakeUI())
    assert a.packs is None and a.intents is None
    text(a, "геймърски режим", True)
    assert a.handled == [] or a.handled[-1].intent != "pack"


def test_broken_store_lookup_does_not_break_commands(tmp_path):
    a, sp, store = build(tmp_path)
    store.find_exact = lambda t: (_ for _ in ()).throw(RuntimeError("boom"))
    text(a, "колко е часът", True)
    assert a.handled[-1].intent == "time"


def test_early_path_does_not_run_pack_as_builtin(tmp_path):
    src = '[[command]]\nname = "моят стоп"\nphrases = ["стоп"]\nsay = "Мой стоп."\n'
    a, sp, _ = build(tmp_path, src)
    cmd = a._parse("стоп")
    assert cmd.intent == "pack"
    from pixie.assistant import EARLY, NEVER_EARLY
    assert "pack" not in EARLY and "pack" in NEVER_EARLY


# ---------------------------------------------------------------- по смисъл

def semantic_assistant(tmp_path, source=GOOD, llm=None, **cfg):
    m = IntentMatcherFactory(tmp_path)
    a, sp, store = build(tmp_path, source, llm=llm, matcher=m, **cfg)
    return a, sp, store, m


def IntentMatcherFactory(tmp_path):
    m = intents.IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=tmp_path / "icache")
    assert m.load()
    return m


def test_assistant_wires_store_into_matcher(tmp_path):
    a, sp, store, m = semantic_assistant(tmp_path)
    assert m.match("геймърски режим")[0][0] == "pack:геймърски режим"


def test_semantic_pack_runs_before_the_model(tmp_path):
    a, sp, store, m = semantic_assistant(tmp_path)
    text(a, "време е за игри", True)               # точно изречение → преди парсера
    assert a.handled[-1].intent == "pack"
    a.handled.clear()
    a.log.events.clear()
    text(a, "време за игри", True)                  # не е точно: ще мине по смисъл (думата „време“ и „игри“ са от командата)
    assert a.handled and a.handled[-1].intent == "pack"
    assert a.llm.routed == []
    assert ("launch", "Discord") in a.log.events


def test_semantic_pack_with_unrelated_word_goes_to_the_model(tmp_path):
    a, sp, store, m = semantic_assistant(tmp_path, llm=FakeLLM({"action": "chat"}))
    text(a, "време за игри и баница", True)
    assert a.llm.routed and ("launch", "Discord") not in a.log.events


def test_semantic_pack_ignored_when_packs_disabled_in_config(tmp_path):
    a, sp, store, m = semantic_assistant(tmp_path, packs=False, llm=FakeLLM({"action": "chat"}))
    text(a, "време за игри", True)
    assert ('launch', 'Discord') not in a.log.events and a.llm.routed


def test_semantic_pack_ignored_after_it_is_deleted(tmp_path):
    a, sp, store, m = semantic_assistant(tmp_path, llm=FakeLLM({"action": "chat"}))
    store.path.write_text("", encoding="utf-8")
    text(a, "време за игри", True)
    assert ('launch', 'Discord') not in a.log.events and a.llm.routed


def test_matcher_updated_when_file_changes(tmp_path):
    a, sp, store, m = semantic_assistant(tmp_path)
    store.path.write_text(GOOD.replace("пускай игрите", "започваме забавлението"), encoding="utf-8")
    store.check(force=True)
    assert m.match("започваме забавлението")[0][0] == "pack:геймърски режим"
    assert all("пускай" not in r[2] for r in m.match("пускай игрите"))


def test_dangerous_builtin_never_by_pack_similarity_but_pack_is_users_choice(tmp_path):
    src = '[[command]]\nname = "затваряне"\nphrases = ["затвори всичко сега"]\nsay = "Окей."\n'
    a, sp, store, m = semantic_assistant(tmp_path, src)
    text(a, "затвори всичко сега", True)
    assert a.handled[-1].intent == "pack" and sp.said == ["Окей."]
