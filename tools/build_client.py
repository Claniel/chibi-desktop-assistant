"""Сглобява пакет за един герой – за човек, който ще си го инсталира с двоен клик.

  python tools/build_client.py pixie                         → dist/Pixie/ и dist/Pixie.zip
  python tools/build_client.py pixie --support "Discord: X" → към кого да се обърне, ако нещо липсва
                                                             (иначе "support" от art/<герой>/character.json)

В пакета има само кодът и картинките на ТОЗИ герой: без другите герои, без data/ (твоите настройки, глас,
записи), без модели и без тестове. Моделите и Python се свалят при инсталацията (tools/install.ps1), с проверка
на подписите. Ако героят още няма нарязани кадри, но има sheet.png – първо ги нарязва."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pixie import config  # noqa: E402

CODE_SKIP = {"__pycache__"}
TOOLS = ["fetch_models.py", "install.ps1", "uninstall.ps1", "shortcut.cs"]
TOP_FILES = ["requirements.lock", "commands.example.toml"]
# нищо такова не бива да излиза от компютъра
SECRET = re.compile(r"(ghp_[A-Za-z0-9]{20,}|github_pat_\w{20,}|hf_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{20,}|"
                    r"BEGIN (?:RSA |OPENSSH )?PRIVATE KEY|"
                    r"[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
# (последното е личен имейл адрес; „…@users.noreply.github.com“ е позволен)

INSTALL_CMD = '@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\\install.ps1"\r\n'
REMOVE_CMD = '@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\\uninstall.ps1"\r\n'

README = """{name} – гласов помощник на екрана

ИНСТАЛИРАНЕ (веднъж)
1. Разархивирай архива там, където ще стои (например в Документи). Трябват около 16 GB свободно място.
2. Цъкни два пъти на „Инсталирай.cmd“.
   Ако Windows попита дали да го пусне – „Run“ / „Изпълни“.
   Ако излезе син прозорец „Windows protected your PC“ – „More info“ → „Run anyway“.
3. Изчакай – според интернета е между 15 и 60 минути. Накрая {name} се появява на екрана.

ПУСКАНЕ
Иконката „{name}“ на работния плот (или в менюто Старт).

КАК СЕ ПОЛЗВА
Кажи името ѝ и какво искаш: „{said}, колко е часът?“, „{said}, пусни музика в Ютуб“, „{said}, потърси рецепта за палачинки“.
Десен бутон върху нея – менюто. „Ще ти пиша“ – ако не ти се говори.
Влачиш я с мишката, където искаш (и на друг монитор).
Всичко работи на твоя компютър – нищо не се праща навън, освен сайтовете, които ѝ кажеш да отвори.

ПРЕМАХВАНЕ
Цъкни два пъти на „Премахни.cmd“ в тази папка.
{support}"""


def say(*a) -> None:
    print(*a, flush=True)


def ensure_frames(character: str) -> None:
    """Кадрите на героя (и на голямата му версия, ако има картинки) – нарязва ги, ако липсват или са стари."""
    for ch in (character, character + "_big"):
        art = ROOT / "art" / ch
        sheet = art / "sheet.png"
        idle = art / "frames" / "idle.png"
        if not sheet.exists():
            continue
        newest = max(p.stat().st_mtime for p in art.glob("*.png"))
        # допуск 60 с: след git clone всички файлове са с почти еднакво време и не бива да се нарязват наново (иска модел)
        if not idle.exists() or idle.stat().st_mtime < newest - 60:
            say(f"нарязвам кадрите на {ch}…")
            subprocess.run([sys.executable, str(ROOT / "tools" / "slice_art.py"), ch], check=True, cwd=ROOT)
    if not config.has_art(character):
        raise SystemExit(f"Героят {character} няма картинки: сложи sheet.png в art/{character}/ "
                         f"(промптовете са в art/{character}/PROMPTS.md).")


def make_icon(character: str, dest: Path) -> Path:
    """Главата от кадъра „idle“ → .ico (за иконката на работния плот) и .png 128 (за разширението)."""
    from PIL import Image
    im = Image.open(ROOT / "art" / character / "frames" / "idle.png").convert("RGBA")
    box = im.getchannel("A").point(lambda a: 255 if a > 12 else 0).getbbox()
    if box:
        im = im.crop(box)
    side = im.width
    head = im.crop((0, 0, side, min(side, im.height)))
    sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    sq.paste(head, (0, 0))
    sq.save(dest, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    png = dest.with_suffix(".png")
    sq.resize((128, 128), Image.LANCZOS).save(png)
    return png


def copy_tree(src: Path, dst: Path, skip: set[str] = CODE_SKIP) -> None:
    shutil.copytree(src, dst, ignore=lambda d, names: [n for n in names if n in skip or n.endswith(".pyc")])


def write_bom(path: Path, text: str) -> None:
    """PowerShell 5.1 чете скриптовете на кирилица правилно само с UTF-8 BOM."""
    path.write_text(text.lstrip("\ufeff"), encoding="utf-8-sig")


def build(character: str, out: Path, support: str = "") -> Path:
    ensure_frames(character)
    prof = config.profile(character)
    name = str(prof.get("name") or character)
    said = str(prof.get("say_name") or name)
    support = support or str(prof.get("support") or "")      # по подразбиране – от character.json на героя
    pkg = out / name
    if pkg.exists():
        shutil.rmtree(pkg)
    pkg.mkdir(parents=True)
    say(f"сглобявам {pkg}")

    copy_tree(ROOT / "pixie", pkg / "pixie")
    (pkg / "tools").mkdir()
    for t in TOOLS:
        src = ROOT / "tools" / t
        if t.endswith(".ps1"):
            write_bom(pkg / "tools" / t, src.read_text(encoding="utf-8-sig"))
        else:
            shutil.copy2(src, pkg / "tools" / t)
    for f in TOP_FILES:
        shutil.copy2(ROOT / f, pkg / f)

    # картинките: само на този герой (кадрите, размерите, профила) – без листовете от ChatGPT и референциите
    for ch in (character, character + "_big"):
        src = ROOT / "art" / ch
        if not config.has_art(ch):
            continue
        dst = pkg / "art" / ch
        copy_tree(src / "frames", dst / "frames")
        for f in ("layout.json", "character.json"):
            if (src / f).exists():
                shutil.copy2(src / f, dst / f)
    icon_png = make_icon(character, pkg / "art" / character / "icon.ico")

    # разширението за Brave – с нейното име и лице; ключът (config.js) се прави при първото пускане
    ext = pkg / "brave_ext"
    copy_tree(ROOT / "brave_ext", ext, skip=CODE_SKIP | {"config.js"})
    for f in ("manifest.json", "bg.js"):
        p = ext / f
        p.write_text(p.read_text(encoding="utf-8").replace("Pixie", name), encoding="utf-8")
    shutil.copy2(icon_png, ext / "icon.png")
    icon_png.unlink()

    # настройките: само кой е героят (и към кого да се обърне); всичко друго е по подразбиране
    settings = {"character": character}
    if support:
        settings["support"] = support
    (pkg / "data").mkdir()
    (pkg / "data" / "settings.json").write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")

    (pkg / "Инсталирай.cmd").write_bytes(INSTALL_CMD.encode("ascii"))
    (pkg / "Премахни.cmd").write_bytes(REMOVE_CMD.encode("ascii"))
    help_line = f"\nПРОБЛЕМ?\n{support}\n" if support else ""
    write_bom(pkg / "Прочети ме.txt", README.format(name=name, said=said, support=help_line).replace("\n", "\r\n"))

    check(pkg, character)
    zip_path = out / f"{name}.zip"
    zip_path.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(pkg.rglob("*")):
            if p.is_file():
                z.write(p, Path(name) / p.relative_to(pkg))
    say(f"готово: {zip_path} ({zip_path.stat().st_size // 1024} KB)")
    return zip_path


def check(pkg: Path, character: str) -> None:
    """Последна проверка: нищо от другите герои, нищо лично, нищо тайно."""
    bad = []
    for p in pkg.rglob("*"):
        rel = p.relative_to(pkg).as_posix()
        parts = rel.split("/")
        if parts[0] == "art" and len(parts) > 1 and config.base_of(parts[1]) != character:
            bad.append(rel)
        if parts[0] == "data" and rel != "data/settings.json" and p.is_file():
            bad.append(rel)
        if p.is_file() and p.suffix in (".py", ".js", ".json", ".ps1", ".txt", ".toml", ".md", ".cmd", ".lock"):
            if SECRET.search(p.read_text(encoding="utf-8-sig", errors="replace")):
                bad.append(rel + " (прилича на парола/ключ/личен адрес)")
    if bad:
        raise SystemExit("Пакетът НЕ е готов – вътре има неща, които не бива да излизат:\n  " + "\n  ".join(sorted(set(bad))))
    say("проверка: само този герой, без лични данни и ключове – наред")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("character", help="папката на героя в art/ (напр. pixie)")
    ap.add_argument("--out", default=str(ROOT / "dist"), help="къде да е пакетът (по подразбиране dist/)")
    ap.add_argument("--support", default="", help="към кого да се обърне, ако нещо липсва (напр. „Discord: име“)")
    a = ap.parse_args()
    build(a.character, Path(a.out), a.support)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
