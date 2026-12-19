"""Свои команди като данни: data/commands.toml.

Всяка команда има име, изречения, с които се вика, по желание какво казва, и стъпки (отвори сайт, пусни програма,
клавиши, писане, звук, изчакване, пускане на файл). Файлът се чете с tomllib и се прочита наново сам, щом се
промени. Всичко се проверява при четенето: лоша команда се прескача с едно ясно предупреждение (файл, команда,
причина), счупен файл не руши асистента – остават последните добри команди.

Изпълнението е в assistant.do_pack (през същите методи като останалите команди); тук е само четенето,
проверката и намирането по точно изречение. По смисъл (когато има модел) изреченията се търсят от intents.py."""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import commands, config, pc
from .text import norm

log = logging.getLogger("pixie.packs")

FILE_NAME = "commands.toml"
EXAMPLE_NAME = "commands.example.toml"
LABEL = "pack:"                        # етикетът на командата в разпознаването по смисъл: „pack:<име>“
MAX_STEPS = 30
MAX_WAIT = 5.0
RUN_EXT = (".exe", ".lnk", ".url")
# файлове, които никога не се пускат със стъпка „run“: обвивки, скриптови двигатели, системни инструменти
RUN_DENY = frozenset({
    "cmd", "powershell", "powershell_ise", "pwsh", "wscript", "cscript", "mshta", "rundll32", "regsvr32", "reg",
    "regedit", "bash", "wsl", "wslhost", "msiexec", "schtasks", "sc", "net", "net1", "taskkill", "bcdedit",
    "diskpart", "format", "certutil", "bitsadmin", "installutil", "msbuild", "cmstp", "forfiles", "runas",
    "psexec", "python", "pythonw", "node", "wt", "conhost",
})
STEP_KEYS = ("open", "app", "keys", "type", "say", "volume", "youtube", "search", "wait", "run")
COMMAND_KEYS = {"name", "phrases", "say", "steps"}
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class PackError(ValueError):
    """Командата е лоша; текстът е причината (на български)."""


@dataclass
class Pack:
    name: str
    phrases: list[str]
    say: str = ""
    steps: list[tuple[str, object]] = field(default_factory=list)   # („open“, url), („run“, (път, [аргументи]))…
    keys: frozenset = field(default_factory=frozenset)             # изреченията след изчистване (за точно съвпадение)

    @property
    def label(self) -> str:
        return LABEL + self.name


def key(text: str) -> str:
    """Изречение във вида за точно сравнение (малки букви, без пунктуация, без учтиви думи)."""
    return commands.clean(text)


# ---------------------------------------------------------------- проверка

def _text(value, what: str, limit: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise PackError(f"{what} трябва да е текст")
    value = value.strip()
    if not value and not allow_empty:
        raise PackError(f"{what} е празно")
    if len(value) > limit:
        raise PackError(f"{what} е твърде дълго (над {limit} знака)")
    if _CONTROL.search(value):
        raise PackError(f"{what} съдържа управляващи знаци")
    return value


def _number(value, what: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PackError(f"{what} трябва да е число")
    if value != value or not lo <= value <= hi:
        raise PackError(f"{what} трябва да е между {lo:g} и {hi:g}")
    return float(value)


def check_url(value) -> str:
    url = _text(value, "open", 2000)
    if re.search(r"\s", url):
        raise PackError(f"адресът «{url}» има интервали")
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise PackError(f"адресът «{url}» не е http/https")
    return url


def check_run(path_value, args) -> tuple[str, list[str]]:
    raw = _text(path_value, "run", 500)
    p = Path(raw)
    if not p.is_absolute():
        raise PackError(f"run: пътят «{raw}» трябва да е пълен (с буква на диска)")
    if ".." in p.parts:
        raise PackError(f"run: пътят «{raw}» има «..»")
    ext = p.suffix.lower()
    if ext not in RUN_EXT:
        raise PackError(f"run: разрешени са само {', '.join(RUN_EXT)} (не «{p.suffix or raw}»)")
    stem = p.stem.lower()
    if stem in RUN_DENY or pc.is_blocked(p.stem):
        raise PackError(f"run: «{p.name}» е от забранените (терминали, скриптове, системни инструменти)")
    if not p.is_file():
        raise PackError(f"run: файлът «{raw}» не съществува")
    if args is None:
        args = []
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise PackError("args трябва да е списък от текстове")
    if args and ext != ".exe":
        raise PackError("args има смисъл само за .exe")
    if len(args) > 20:
        raise PackError("args е твърде дълъг (над 20)")
    for a in args:
        _text(a, "аргумент", 500, allow_empty=True)
    return str(p), list(args)


def check_step(step) -> tuple[str, object]:
    if not isinstance(step, dict):
        raise PackError("всяка стъпка трябва да е таблица, например { wait = 1 }")
    keys = [k for k in step if k != "args"]
    if len(keys) != 1:
        raise PackError("стъпката трябва да има точно едно действие от: " + ", ".join(STEP_KEYS)
                        + (f" (има: {', '.join(map(str, keys))})" if keys else ""))
    kind, value = keys[0], step[keys[0]]
    if kind not in STEP_KEYS:
        raise PackError(f"непознато действие «{kind}» (позволени: {', '.join(STEP_KEYS)})")
    if "args" in step and kind != "run":
        raise PackError("args има смисъл само за run")
    if kind == "open":
        return kind, check_url(value)
    if kind == "app":
        name = _text(value, "app", 80)
        if pc.is_blocked(name):
            raise PackError(f"app: «{name}» е от забранените програми (терминали и системни инструменти)")
        return kind, name
    if kind == "keys":
        combo = _text(value, "keys", 60)
        try:
            pc.combo_inputs(combo)
        except (ValueError, KeyError, IndexError):
            raise PackError(f"keys: непознат клавиш в «{combo}»") from None
        return kind, combo
    if kind == "type":
        return kind, _text(value, "type", 500)
    if kind == "say":
        return kind, _text(value, "say", 300)
    if kind == "volume":
        return kind, int(_number(value, "volume", 0, 100))
    if kind in ("youtube", "search"):
        return kind, _text(value, kind, 200)
    if kind == "wait":
        return kind, _number(value, "wait", 0, MAX_WAIT)
    return kind, check_run(value, step.get("args"))


def parse_command(raw) -> Pack:
    """Една таблица [[command]] → Pack, или PackError с причината."""
    if not isinstance(raw, dict):
        raise PackError("командата трябва да е таблица [[command]]")
    extra = sorted(set(raw) - COMMAND_KEYS)
    if extra:
        raise PackError(f"непознат ключ «{extra[0]}» (позволени: {', '.join(sorted(COMMAND_KEYS))})")
    name = _text(raw.get("name"), "name", 60)
    phrases_raw = raw.get("phrases")
    if not isinstance(phrases_raw, list) or not phrases_raw:
        raise PackError("phrases трябва да е непразен списък с изречения")
    if len(phrases_raw) > 60:
        raise PackError("phrases е твърде дълъг (над 60 изречения)")
    phrases, keys = [], set()
    for ph in phrases_raw:
        ph = _text(ph, "изречение във phrases", 120)
        k = key(ph)
        if not k:
            raise PackError(f"изречението «{ph}» няма думи")
        phrases.append(ph)
        keys.add(k)
    say = _text(raw["say"], "say", 300) if "say" in raw else ""
    steps_raw = raw.get("steps", [])
    if not isinstance(steps_raw, list):
        raise PackError("steps трябва да е списък от стъпки")
    if len(steps_raw) > MAX_STEPS:
        raise PackError(f"steps е твърде дълъг (над {MAX_STEPS} стъпки)")
    steps = []
    for i, st in enumerate(steps_raw, 1):
        try:
            steps.append(check_step(st))
        except PackError as e:
            raise PackError(f"стъпка {i}: {e}") from None
    if not steps and not say:
        raise PackError("няма нито стъпки, нито say – няма какво да прави")
    return Pack(name=name, phrases=phrases, say=say, steps=steps, keys=frozenset(keys))


def parse_text(source: str, where: str = FILE_NAME) -> tuple[list[Pack], list[str]]:
    """Съдържанието на файла → (добрите команди, предупрежденията). Хвърля tomllib.TOMLDecodeError при счупен файл."""
    data = tomllib.loads(source)
    warnings: list[str] = []
    items = data.get("command", [])
    if not isinstance(items, list):
        raise PackError("«command» трябва да е списък от таблици [[command]]")
    packs: list[Pack] = []
    names: set[str] = set()
    taken: dict[str, str] = {}
    for i, raw in enumerate(items, 1):
        label = raw.get("name") if isinstance(raw, dict) and isinstance(raw.get("name"), str) else f"№{i}"
        try:
            pack = parse_command(raw)
            if pack.name.lower() in names:
                raise PackError("има друга команда със същото име")
            clash = next((taken[k] for k in pack.keys if k in taken), None)
            if clash:
                raise PackError(f"изречение, което вече вика «{clash}»")
        except PackError as e:
            warnings.append(f"{where}: командата «{label}» се прескача: {e}")
            continue
        names.add(pack.name.lower())
        for k in pack.keys:
            taken[k] = pack.name
        packs.append(pack)
    return packs, warnings


# ---------------------------------------------------------------- файлът

class PackStore:
    """Прочита commands.toml и го следи: при промяна (време на файла, размер) го чете наново."""

    def __init__(self, path: Path | None = None, example: Path | None = None, on_change=None,
                 check_every: float = 1.0):
        self.path = Path(path) if path else config.DATA / FILE_NAME
        self.example = Path(example) if example else config.ROOT / EXAMPLE_NAME
        self.on_change = on_change
        self.check_every = check_every
        self.packs: list[Pack] = []
        self.warnings: list[str] = []
        self._sig: tuple | None = None
        self._next_check = 0.0
        self._lock = threading.RLock()
        self._index: dict[str, Pack] = {}

    def ensure_file(self) -> bool:
        """При първо пускане копира примера в data/commands.toml – само ако такъв файл няма."""
        try:
            if self.path.exists() or not self.example.is_file():
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.example, self.path)
            return True
        except OSError:
            log.warning("не мога да копирам примера %s в %s", self.example, self.path)
            return False

    def _signature(self) -> tuple | None:
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def check(self, force: bool = False) -> bool:
        """Чете файла наново, ако се е променил. Връща дали е променено."""
        now = time.monotonic()
        with self._lock:
            if not force and now < self._next_check:
                return False
            self._next_check = now + self.check_every
            sig = self._signature()
            if sig == self._sig:
                return False
            self._sig = sig
            self._load()
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                log.exception("свои команди: обновяване на разпознаването по смисъл")
        return True

    def _load(self) -> None:
        if self._sig is None:                               # файлът е изчезнал: няма свои команди
            self.packs, self.warnings, self._index = [], [], {}
            return
        try:
            source = self.path.read_bytes().decode("utf-8-sig")
            packs, warnings = parse_text(source, str(self.path))
        except (OSError, UnicodeDecodeError) as e:
            log.warning("%s: не мога да го прочета (%s) – оставам последните добри команди", self.path, e)
            self.warnings = [f"{self.path}: не се чете ({e})"]
            return
        except tomllib.TOMLDecodeError as e:
            log.warning("%s: счупен е (%s) – оставам последните добри команди", self.path, e)
            self.warnings = [f"{self.path}: счупен TOML ({e})"]
            return
        except PackError as e:
            log.warning("%s: %s – оставам последните добри команди", self.path, e)
            self.warnings = [f"{self.path}: {e}"]
            return
        for w in warnings:
            log.warning("%s", w)
        self.packs, self.warnings = packs, warnings
        self._index = {k: p for p in packs for k in p.keys}
        log.info("свои команди: %d от %s", len(packs), self.path)

    # ---- търсене

    def find_exact(self, text: str) -> Pack | None:
        self.check()
        k = key(text)
        return self._index.get(k) if k else None

    def get(self, name: str) -> Pack | None:
        self.check()
        return next((p for p in self.packs if p.name == name), None)

    def has_label(self, label: str) -> bool:
        return label.startswith(LABEL) and self.get(label[len(LABEL):]) is not None

    def phrases(self) -> dict[str, list[str]]:
        """Изреченията на всички команди с етикет «pack:<име>» – за разпознаването по смисъл."""
        return {p.label: [norm(x) for x in p.phrases] for p in self.packs}


def launch_file(path: str, args: list[str]) -> None:
    """Пуска .exe/.lnk/.url БЕЗ обвивка: .exe директно със списък от аргументи, останалите през os.startfile."""
    import subprocess
    if path.lower().endswith(".exe"):
        subprocess.Popen([path, *args], shell=False, close_fds=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        os.startfile(path)                                   # type: ignore[attr-defined]
