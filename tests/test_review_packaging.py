"""Проверки преди публикуване: инсталатор, пакетиране и документация (статично, без сваляне и без прозорци)."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PS1 = [ROOT / "tools" / "install.ps1", ROOT / "tools" / "uninstall.ps1"]
MDS = [ROOT / n for n in ("README.md", "README.bg.md", "SETUP.bg.md", "DEV_NOTES.md", "art/IMAGE_PROMPTS.md")]


def _fetch_models():
    spec = importlib.util.spec_from_file_location("fetch_models_under_test", ROOT / "tools" / "fetch_models.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("path", PS1, ids=lambda p: p.name)
def test_ps1_bom_and_no_curly_quotes(path):
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "PowerShell 5.1 иска UTF-8 BOM"
    text = raw.decode("utf-8-sig")
    assert "„" not in text and "“" not in text, "„ “ са кавички за PowerShell 5.1 – ползвай « »"


@pytest.mark.skipif(shutil.which("powershell") is None, reason="няма PowerShell")
@pytest.mark.parametrize("path", PS1, ids=lambda p: p.name)
def test_ps1_parses(path):
    cmd = ("$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
           f"'{path}',[ref]$null,[ref]$e);$e.Count")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    assert out == "0"


def test_cmd_launchers_point_to_existing_scripts():
    for cmd, ps in (("Install.cmd", "install.ps1"), ("Uninstall.cmd", "uninstall.ps1")):
        text = (ROOT / cmd).read_text(encoding="ascii")
        assert f"tools\\{ps}" in text
        assert (ROOT / "tools" / ps).is_file()


def test_install_references_exist():
    text = PS1[0].read_text(encoding="utf-8-sig")
    for rel in ("requirements.lock", "tools/fetch_models.py", "tools/shortcut.cs", "art/pixie/character.json"):
        assert (ROOT / rel).is_file(), rel
    for ref in ("requirements.lock", "fetch_models.py", "shortcut.cs", "-m pixie"):
        assert ref in text
    assert (ROOT / "pixie" / "__main__.py").is_file()
    # съобщенията не бива да сочат файл с име, което в хранилището го няма
    assert "Install.cmd" in text


def test_lock_covers_requirements():
    lock = {re.split(r"==", l)[0].strip().lower().replace("_", "-")
            for l in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines() if "==" in l}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "@" in line:       # bgmtts* са по адрес (резервен глас)
            continue
        assert line.lower().replace("_", "-") in lock, f"{line} липсва в requirements.lock"
    assert "websockets" in lock and "uiautomation" in lock


def test_fetch_models_entries_are_pinned_and_official():
    fm = _fetch_models()
    for rel, url, sha in fm.FILES:
        assert re.fullmatch(r"[0-9a-f]{64}", sha), rel
        assert url.startswith("https://huggingface.co/"), url
        assert rel.startswith("models/")
    for name, sha in fm.VOICE_FILES:
        assert sha is None or re.fullmatch(r"[0-9a-f]{64}", sha), name
    assert re.fullmatch(r"[0-9a-f]{40}", fm.VOICE_REV), "гласът трябва да е закован към издание, не към main"
    assert any(n.endswith(".whl") and s for n, s in fm.VOICE_FILES), "пакетът, който се изпълнява, е с подпис"
    voices = {Path(r).name for r, _, _ in fm.FILES}
    for v in ("en_US-amy-medium.onnx", "ru_RU-irina-medium.onnx", "de_DE-kerstin-low.onnx", "es_AR-daniela-high.onnx"):
        assert v in voices


def test_no_personal_data_in_docs_and_tools():
    """Без абсолютни пътища до нечий компютър (C:\\Users\\…, D:\\папка\\…) и без имейл адреси."""
    personal = re.compile(r"(?<![\w%$])[A-Za-z]:\\(?!\\|папка\b|folder\b|Program Files|Windows\\)\S"   # примерите са позволени
                          r"|[\w.+-]+@[\w-]+\.(?:com|net|org|me|bg|io)\b", re.I)
    files = MDS + [ROOT / "tools" / n for n in ("build_client.py", "fetch_models.py", "install.ps1", "uninstall.ps1")]
    for p in files:
        text = p.read_text(encoding="utf-8-sig")
        found = personal.search(text)
        assert not found, f"лични данни в {p.name}: {found.group()!r}"


def test_md_links_and_anchors_resolve():
    def slug(h):
        h = re.sub(r"<[^>]+>", "", h).strip().lower()
        return re.sub(r"[^\w\- ]", "", h).replace(" ", "-")

    for md in MDS:
        text = md.read_text(encoding="utf-8")
        anchors = {slug(m.group(2)) for m in re.finditer(r"^(#+)\s+(.*)$", text, re.M)}
        anchors |= {slug(m) for m in re.findall(r"<b>(.*?)</b>", text)}
        for m in re.finditer(r"(?:\]\(|src=\")([^)\" ]+)", text):
            url = m.group(1)
            if url.startswith(("http", "mailto")):
                continue
            if url.startswith("#"):
                assert url[1:] in anchors, f"{md.name}: {url}"
            else:
                assert (md.parent / url.split("#")[0]).exists(), f"{md.name}: {url}"


def test_docs_agree_on_languages_menu_and_disk():
    en = (ROOT / "README.md").read_text(encoding="utf-8")
    bg = (ROOT / "README.bg.md").read_text(encoding="utf-8")
    setup = (ROOT / "SETUP.bg.md").read_text(encoding="utf-8")
    assert "languages-5" in en
    for word in ("Name…", "Language"):
        assert word in en
    for word in ("Име…", "Език"):
        assert word in bg
    for voice in ("Amy", "Irina", "Kerstin", "Daniela"):
        assert voice in en and voice in bg
    assert "16 GB" in en and "16 GB" in setup
    assert "Install.cmd" in en and "Install.cmd" in bg


def test_build_client_package(tmp_path):
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "build_client.py"), "pixie", "--out", str(out)],
                       capture_output=True, timeout=300, cwd=tmp_path)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-500:]
    with zipfile.ZipFile(out / "Pixie.zip") as z:
        names = z.namelist()
        assert all(n.startswith("Pixie/") for n in names)
        assert not [n for n in names if re.search(r"__pycache__|\.git|/tests/|/models/|\.pyc$", n)]
        assert [n for n in names if n.startswith("Pixie/art/")]
        assert all(n.startswith("Pixie/art/pixie/") for n in names if n.startswith("Pixie/art/"))
        assert [n for n in names if n.startswith("Pixie/data/")] == ["Pixie/data/settings.json"]
        assert json.loads(z.read("Pixie/data/settings.json")) == {"character": "pixie"}
        assert z.read("Pixie/tools/install.ps1").startswith(b"\xef\xbb\xbf")
        assert "Pixie" in json.loads(z.read("Pixie/brave_ext/manifest.json"))["name"]
        for need in ("Pixie/tools/shortcut.cs", "Pixie/tools/fetch_models.py", "Pixie/requirements.lock"):
            assert need in names
        assert any(n.endswith(".cmd") for n in names)
