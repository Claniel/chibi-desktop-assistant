"""Компютърът: клавиши, програми, цял екран – без да пипа истинския ти компютър (освен четене)."""

import json
import os

import pytest

from pixie import pc

FAKE_APPS = [
    {"name": "Discord", "id": "com.squirrel.Discord.Discord"},
    {"name": "Steam", "id": "Valve.Steam"},
    {"name": "Steamworks Common Redistributables", "id": "x"},
    {"name": "Calculator", "id": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
    {"name": "Notepad", "id": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"},
    {"name": "Paint", "id": "Microsoft.Paint_8wekyb3d8bbwe!App"},
    {"name": "Spotify", "id": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"},
    {"name": "OBS Studio", "id": "obs"},
    {"name": "Visual Studio Code", "id": "vscode"},
    {"name": "Counter-Strike 2", "id": "steam://rungameid/730"},
    {"name": "Roblox Player", "id": "roblox"},
    {"name": "Roblox Studio", "id": "robloxstudio"},
    {"name": "Windows PowerShell", "id": "ps"},
    {"name": "Command Prompt", "id": "cmd"},
    {"name": "Settings", "id": "settings"},
    {"name": "File Explorer", "id": "explorer"},
    {"name": "Brave", "id": "brave"},
    {"name": "Microsoft Edge", "id": "edge"},
]


@pytest.fixture
def apps(tmp_path):
    a = pc.Apps(cache=tmp_path / "apps.json")
    (tmp_path / "apps.json").write_text(json.dumps(FAKE_APPS), encoding="utf-8")
    a.load()
    return a


@pytest.mark.parametrize("spoken,name", [
    ("дискорд", "Discord"), ("дискорда", "Discord"), ("discord", "Discord"), ("стийм", "Steam"),
    ("стийма", "Steam"), ("steam", "Steam"), ("калкулатор", "Calculator"), ("калкулатора", "Calculator"),
    ("бележника", "Notepad"), ("пейнт", "Paint"), ("спотифай", "Spotify"), ("обс", "OBS Studio"),
    ("вс код", "Visual Studio Code"), ("кс", "Counter-Strike 2"), ("каунтър страйк", "Counter-Strike 2"),
    ("роблокс", "Roblox Player"), ("роблокс студио", "Roblox Studio"), ("настройките", "Settings"),
    ("файловете", "File Explorer"), ("брейв", "Brave"), ("едж", "Microsoft Edge"),
])
def test_find_app(apps, spoken, name):
    item = apps.find(spoken)
    assert item is not None, spoken
    assert item["name"] == name


@pytest.mark.parametrize("spoken", ["пауършел", "powershell", "командния ред", "command prompt", "cmd",
                                    "фотошоп", "нещо несъществуващо", "асдф"])
def test_find_app_blocked_or_unknown(apps, spoken):
    item = apps.find(spoken)
    assert item is None or item["name"] not in ("Windows PowerShell", "Command Prompt"), item


def test_unicode_inputs_cyrillic_and_emoji():
    ev = pc.unicode_inputs("Аб😀\n")
    # А, б → по 2 събития; емоджито е 2 UTF-16 единици → 4 събития; нов ред → Enter надолу/нагоре
    assert len(ev) == 2 + 2 + 4 + 2
    assert ev[0] == (0, ord("А"), pc.KEYEVENTF_UNICODE)
    assert ev[1][2] & pc.KEYEVENTF_KEYUP
    assert ev[-2][0] == pc.VK["Enter"]


def test_combo_inputs():
    ev = pc.combo_inputs("Control+c")
    assert [e[0] for e in ev] == [0x11, ord("C"), ord("C"), 0x11]
    assert not ev[0][2] & pc.KEYEVENTF_KEYUP and ev[-1][2] & pc.KEYEVENTF_KEYUP
    with pytest.raises(ValueError):
        pc.combo_inputs("Control+NoSuchKey")


def test_combo_extended_keys():
    ev = pc.combo_inputs("ArrowDown")
    assert ev[0][2] & pc.KEYEVENTF_EXTENDEDKEY


@pytest.mark.parametrize("win,mon,fs", [
    ((0, 0, 1920, 1080), (0, 0, 1920, 1080), True),
    ((-8, -8, 1928, 1088), (0, 0, 1920, 1080), True),      # максимизиран без рамка
    ((0, 0, 1920, 1040), (0, 0, 1920, 1080), False),       # с лентата
    ((100, 100, 800, 600), (0, 0, 1920, 1080), False),
    ((1920, 0, 4480, 1440), (1920, 0, 4480, 1440), True),  # втори монитор
])
def test_fullscreen_rect(win, mon, fs):
    assert pc.is_fullscreen_rect(win, mon) is fs


@pytest.mark.skipif(os.name != "nt", reason="само Windows")
def test_foreground_fullscreen_runs():
    assert pc.foreground_fullscreen() in (True, False)


@pytest.mark.skipif(os.name != "nt", reason="само Windows")
def test_volume_read_only():
    v = pc.get_volume()
    assert 0 <= v <= 100


@pytest.mark.skipif(os.name != "nt", reason="само Windows")
def test_volume_set_and_restore():
    before = pc.get_volume()
    try:
        assert pc.set_volume(before) == before          # същата стойност – нищо не се чува
    finally:
        pc.set_volume(before)
    assert pc.get_volume() == before


@pytest.mark.skipif(os.name != "nt", reason="само Windows")
@pytest.mark.slow
def test_real_start_apps_list(tmp_path):
    a = pc.Apps(cache=tmp_path / "apps.json")
    items = a.load(refresh=True)
    assert len(items) > 10
    assert any(i["name"] for i in items)
