"""Няколко героя: профил (art/<герой>/character.json), смяна от менюто, изговаряне на име на латиница,
пакет само с един герой (tools/build_client.py)."""

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from pixie import config, llm
from pixie.speak import Speaker
from test_assistant import make, text

ROOT = Path(__file__).resolve().parent.parent


def add_char(art: Path, name: str, profile: dict | None = None, frames: bool = True) -> None:
    d = art / name
    (d / "frames").mkdir(parents=True, exist_ok=True)
    if frames:
        Image.new("RGBA", (8, 16), (200, 120, 40, 255)).save(d / "frames" / "idle.png")
    if profile is not None:
        (d / "character.json").write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")


DOG = {"name": "Miko", "say_name": "Мико", "wake_words": ["мико", "miko", "мику"], "accent": "#F2B544",
       "persona": "Ти си Мико – диво куче."}
CAT = {"name": "Мия", "wake_words": ["мия", "mia"], "accent": "#AA88FF"}


@pytest.fixture
def art(tmp_path, monkeypatch):
    a = tmp_path / "art"
    a.mkdir()
    monkeypatch.setattr(config, "ART", a)
    return a


def test_profile_is_above_defaults_and_settings_are_above_profile(art, tmp_path):
    add_char(art, "miko", DOG)
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"character": "miko", "accent": "#000000"}), encoding="utf-8")
    cfg = config.load(s)
    assert cfg["name"] == "Miko" and cfg["say_name"] == "Мико"
    assert cfg["wake_words"] == DOG["wake_words"]
    assert cfg["accent"] == "#000000"                     # написаното на ръка печели


def test_save_does_not_write_what_comes_from_the_profile(art, tmp_path):
    add_char(art, "miko", DOG)
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"character": "miko"}), encoding="utf-8")
    cfg = config.load(s)
    cfg["volume"] = 0.5
    config.save(cfg, s)
    assert json.loads(s.read_text(encoding="utf-8")) == {"character": "miko", "volume": 0.5}


def test_missing_default_character_falls_back_to_one_that_exists(art, tmp_path):
    add_char(art, "miko", DOG)                          # пакет само с нея: Сора я няма
    cfg = config.load(tmp_path / "none.json")
    assert cfg["character"] == "miko" and cfg["name"] == "Miko"


def test_explicit_character_is_kept_even_without_pictures(art, tmp_path):
    add_char(art, "miko", DOG)
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"character": "someone"}), encoding="utf-8")
    assert config.load(s)["character"] == "someone"


def test_characters_lists_only_ones_with_pictures_and_not_big(art):
    add_char(art, "miko", DOG)
    add_char(art, "miko_big", None)
    add_char(art, "mia", CAT)
    add_char(art, "empty", {"name": "X"}, frames=False)
    assert config.characters() == [("mia", "Мия"), ("miko", "Miko")]


def test_switch_character_there_and_back(art):
    add_char(art, "miko", DOG)
    add_char(art, "mia", CAT)
    cfg = dict(config.DEFAULTS)
    config.switch_character(cfg, "miko")
    assert (cfg["name"], cfg["say_name"], cfg["accent"]) == ("Miko", "Мико", "#F2B544")
    config.switch_character(cfg, "mia")
    assert (cfg["name"], cfg["say_name"], cfg["wake_words"]) == ("Мия", "", ["мия", "mia"])   # без чуждото име
    config.switch_character(cfg, "miko_big")
    assert cfg["name"] == "Miko" and cfg["character"] == "miko_big"


def test_bad_profile_values_are_ignored(art, tmp_path):
    add_char(art, "miko", {"name": 5, "wake_words": "мико", "accent": "#123456"})
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"character": "miko"}), encoding="utf-8")
    cfg = config.load(s)
    assert cfg["name"] == config.DEFAULTS["name"] and cfg["wake_words"] == config.DEFAULTS["wake_words"]
    assert cfg["accent"] == "#123456"


def test_persona_comes_from_the_profile(art):
    add_char(art, "miko", DOG)
    assert "Ти си Мико – диво куче." in llm.persona("miko")
    assert "Ти си Мико – диво куче." in llm.persona("miko_big")
    assert "Пикси" in llm.persona("nobody")                # без профил – вграденият характер


def test_spoken_names_and_speaker_spelling():
    cfg = {"name": "Miko", "say_name": "Мико"}
    names = config.spoken_names(cfg)
    assert names == {"Miko": "Мико"}
    sp = SimpleNamespace(names=names)
    assert Speaker.spell(sp, "Аз съм Miko! MIKO, miko.") == "Аз съм Мико! Мико, Мико."
    assert Speaker.spell(sp, "Mikoson и XMiko") == "Mikoson и XMiko"      # само цялата дума
    assert config.spoken_names({"name": "Сора", "say_name": ""}) == {}


def test_assistant_switches_name_wake_words_and_brain(art, monkeypatch):
    add_char(art, "miko", DOG)
    add_char(art, "mia", CAT)
    a, sp, _ = make(["x"], character="mia", name="Мия", wake_words=["мия", "mia"])
    a.llm.character = "mia"
    sp.names = {}
    saved = []
    a.save_cfg = lambda: saved.append(dict(a.cfg))
    a.ui.character = lambda ch: a.ui.events.append(("character", ch))
    assert a.set_character("miko") is True
    assert a.cfg["character"] == "miko" and a.llm.character == "miko"
    assert ("character", "miko") in a.ui.events and saved
    assert sp.names == {"Miko": "Мико"}
    for _ in range(100):                                   # поздравът се казва от отделна нишка
        if any("Miko" in s for s in sp.said):
            break
        import time
        time.sleep(0.02)
    assert any("Аз съм Miko" in s for s in sp.said)
    sp.said.clear()
    text(a, "Мику, колко е часът")                        # новото име (и как го чува Whisper)
    assert sp.said
    sp.said.clear()
    text(a, "Мия, колко е часът")                          # старото – вече не
    assert sp.said == []
    assert a.set_character("miko") is False              # вече е тя
    assert a.set_character("nobody") is False              # няма картинки


def test_assistant_changes_voice_only_when_the_profile_says_so(art, monkeypatch):
    add_char(art, "miko", dict(DOG, bg_voice="woman1"))
    add_char(art, "mia", CAT)
    made = []
    import pixie.speak
    monkeypatch.setattr(pixie.speak, "make_engine", lambda cfg: made.append(cfg["bg_voice"]) or "engine")
    a, sp, _ = make(["x"], character="mia", name="Мия", wake_words=["мия"])
    got = []
    sp.set_engine = got.append
    a.set_character("miko")
    for _ in range(100):
        if got:
            break
        import time
        time.sleep(0.02)
    assert made == ["woman1"] and got == ["engine"]




def test_words_marked_with_bang_are_never_the_name():
    from pixie.text import split_wake
    assert split_wake("ще го стори", ["тори", "tori"])[0] is True            # без изключение – минава по прилика
    assert split_wake("ще го стори", ["тори", "tori", "!стори"])[0] is False
    assert split_wake("Тори, колко е часът", ["тори", "tori", "!стори"]) == (True, "колко е часът")
    assert split_wake("Стори", ["!стори", "тори", "tori"])[0] is False          # и когато изключението е първо


def test_build_client_package_has_only_one_character(tmp_path):
    sys.path.insert(0, str(ROOT / "tools"))
    import build_client
    z = build_client.build("pixie", tmp_path, support="Discord: тест")
    pkg = tmp_path / "Pixie"
    assert sorted(p.name for p in (pkg / "art").iterdir()) == ["pixie"]
    assert (pkg / "art" / "pixie" / "icon.ico").exists() and not (pkg / "art" / "pixie" / "sheet.png").exists()
    assert json.loads((pkg / "data" / "settings.json").read_text(encoding="utf-8")) == \
        {"character": "pixie", "support": "Discord: тест"}
    assert [p.name for p in (pkg / "data").iterdir()] == ["settings.json"]
    assert not (pkg / "tests").exists() and not (pkg / "models").exists() and not (pkg / "brave_ext" / "config.js").exists()
    assert (pkg / "tools" / "install.ps1").read_bytes().startswith(b"\xef\xbb\xbf")      # PowerShell 5.1 + кирилица
    assert (pkg / "Инсталирай.cmd").read_bytes().isascii()
    assert sorted(p.name for p in (pkg / "tools").iterdir()) == \
        ["fetch_models.py", "install.ps1", "shortcut.cs", "uninstall.ps1"]
    with zipfile.ZipFile(z) as f:
        names = f.namelist()
    assert "Pixie/Инсталирай.cmd" in names and "Pixie/pixie/app.py" in names
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)


def _ps(command: str) -> str:
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    return (out.stdout or "").strip() + (out.stderr or "").strip()


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="само под Windows")
@pytest.mark.parametrize("name", ["install.ps1", "uninstall.ps1"])
def test_powershell_scripts_parse_and_have_no_smart_quotes(name):
    p = ROOT / "tools" / name
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                 # без BOM PowerShell 5.1 чупи кирилицата
    s = raw.decode("utf-8-sig")
    assert not [c for c in s if c in "„“”‘’‚‛"]          # PowerShell ги приема за кавички и реже текста
    got = _ps("[Console]::OutputEncoding=[Text.Encoding]::UTF8; $e=$null; "
              f"[void][System.Management.Automation.Language.Parser]::ParseFile('{p}', [ref]$null, [ref]$e); $e.Count")
    assert got == "0", got


@pytest.mark.skipif(not shutil.which("powershell.exe"), reason="само под Windows")
def test_shortcut_works_with_cyrillic_paths(tmp_path):
    d = tmp_path / "Папка с кирилица"
    d.mkdir()
    target = d / "Мико.exe"
    target.write_bytes(b"")
    lnk = d / "Мико.lnk"
    got = _ps("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              f"Add-Type -Path '{ROOT / 'tools' / 'shortcut.cs'}'; "
              f"[Assistant.Shortcut]::Make('{lnk}', '{target}', '-m pixie', '{d}', 'Мико – помощник', ''); "
              f"[Assistant.Shortcut]::WorkDir('{lnk}')")
    assert lnk.exists()
    assert got.endswith(str(d)), got


def test_build_client_refuses_a_character_without_pictures(tmp_path):
    sys.path.insert(0, str(ROOT / "tools"))
    import build_client
    with pytest.raises(SystemExit):
        build_client.build("nobody_here", tmp_path)
