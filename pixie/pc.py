"""Управление на компютъра: писане, клавиши, звук, медия, програми, цял екран.

Само безопасни неща: отваря и затваря програми нормално (както с X-а), никога не трие файлове,
не пуска команди в терминал и не купува нищо."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from .config import DATA
from rapidfuzz import fuzz

from .text import norm, phonetic, similar

log = logging.getLogger("pixie.pc")
IS_WIN = os.name == "nt"

# ---------------------------------------------------------------- SendInput

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_EXTENDEDKEY = 0x0001

if IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _INPUTunion(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTunion)]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT

VK = {
    "Enter": 0x0D, "Tab": 0x09, "Escape": 0x1B, "Space": 0x20, "Backspace": 0x08, "Delete": 0x2E,
    "ArrowLeft": 0x25, "ArrowUp": 0x26, "ArrowRight": 0x27, "ArrowDown": 0x28, "Home": 0x24, "End": 0x23,
    "PageUp": 0x21, "PageDown": 0x22, "F5": 0x74, "F11": 0x7A, "Control": 0x11, "Shift": 0x10, "Alt": 0x12,
    "VolumeMute": 0xAD, "VolumeDown": 0xAE, "VolumeUp": 0xAF, "MediaNext": 0xB0, "MediaPrev": 0xB1,
    "MediaPlayPause": 0xB3,
}
EXTENDED = {0x25, 0x26, 0x27, 0x28, 0x24, 0x23, 0x21, 0x22, 0x2E, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB3}
# клавишите на препинателните знаци (американска подредба): знак → виртуален код
OEM = {";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC,
       "]": 0xDD, "'": 0xDE}
# фонетичната подредба: българската буква е на мястото на латинската със същия звук (за „контрол т“ = Ctrl+T)
CYR_KEY = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "j", "з": "z", "и": "i", "й": "y",
           "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
           "ф": "f", "х": "h", "ц": "c", "я": "q", "ю": "w", "ч": "x"}


def unicode_inputs(text: str) -> list[tuple[int, int, int]]:
    """(vk, scan, flags) за всеки символ – чисто, тества се без Windows."""
    out = []
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for ch in text:
        if ch == "\n":
            out += [(VK["Enter"], 0, 0), (VK["Enter"], 0, KEYEVENTF_KEYUP)]
            continue
        units = ch.encode("utf-16-le", "surrogatepass")
        for i in range(0, len(units), 2):
            code = int.from_bytes(units[i:i + 2], "little")
            out += [(0, code, KEYEVENTF_UNICODE), (0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
    return out


def _key_events(p: str) -> list[tuple[int, int, int]]:
    """Един клавиш от комбинацията → [(vk, scan, flags) надолу] (нагоре се прави от извикващия)."""
    if p in VK:
        v = VK[p]
        return [(v, 0, KEYEVENTF_EXTENDEDKEY if v in EXTENDED else 0)]
    if len(p) == 1:
        c = CYR_KEY.get(p.lower(), p).upper() if not p.isascii() else p.upper()
        if c.isascii() and (c.isalpha() or c.isdigit()):
            return [(ord(c), 0, 0)]
        if p in OEM:
            return [(OEM[p], 0, 0)]
        if p == "_":
            return [(VK["Shift"], 0, 0), (OEM["-"], 0, 0)]
        if p == " ":
            return [(VK["Space"], 0, 0)]
        if p.isprintable():
            code = int.from_bytes(p.encode("utf-16-le")[:2], "little")
            if len(p.encode("utf-16-le")) == 2:
                return [(0, code, KEYEVENTF_UNICODE)]
    raise ValueError(p)


def combo_inputs(combo: str) -> list[tuple[int, int, int]]:
    """"Control+c" → натискания и пускания."""
    down: list[tuple[int, int, int]] = []
    for p in combo.split("+"):
        down += _key_events(p)
    up = [(v, s, f | KEYEVENTF_KEYUP) for v, s, f in reversed(down)]
    return down + up


def _send(events: list[tuple[int, int, int]]) -> int:
    if not IS_WIN or not events:
        return 0
    arr = (INPUT * len(events))()
    for i, (vk, scan, flags) in enumerate(events):
        arr[i].type = INPUT_KEYBOARD
        arr[i].u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def type_text(text: str, chunk: int = 40) -> None:
    ev = unicode_inputs(text)
    for i in range(0, len(ev), chunk * 2):
        _send(ev[i:i + chunk * 2])
        time.sleep(0.01)


def press(combo: str) -> None:
    _send(combo_inputs(combo))


_BRAVE: list = []


def brave_exe() -> str | None:
    """Къде е инсталиран Brave (None, ако го няма)."""
    if not _BRAVE:
        roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        found = [Path(r) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe" for r in roots if r]
        _BRAVE.append(next((str(p) for p in found if p.exists()), None))
    return _BRAVE[0]


def open_in_brave(url: str = "") -> bool:
    """Отваря адреса като нов таб в твоя Brave. Празен адрес → само пуска Brave. Само http(s) адреси."""
    exe = brave_exe()
    if exe is None or (url and not url.lower().startswith(("http://", "https://"))):
        return False
    subprocess.Popen([exe] + ([url] if url else []), close_fds=True)
    return True


def click_at(x: int, y: int, back: bool = True) -> None:
    """Ляв клик на точка от екрана (в пиксели). После мишката се връща, където е била."""
    if not IS_WIN:
        return
    was = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(was))
    user32.SetCursorPos(int(x), int(y))
    arr = (INPUT * 2)()
    for i, flag in enumerate((0x0002, 0x0004)):          # ляв бутон: надолу, после нагоре
        arr[i].type = 0                                  # INPUT_MOUSE
        arr[i].u.mi = MOUSEINPUT(0, 0, 0, flag, 0, 0)
    user32.SendInput(2, arr, ctypes.sizeof(INPUT))
    if back:
        time.sleep(0.05)
        user32.SetCursorPos(was.x, was.y)


def media(key: str) -> None:
    press({"pause": "MediaPlayPause", "play": "MediaPlayPause", "next": "MediaNext", "prev": "MediaPrev"}[key])


# ---------------------------------------------------------------- звук

def _endpoint():
    from comtypes import CLSCTX_ALL, CoInitialize
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    try:
        CoInitialize()
    except OSError:
        pass
    dev = AudioUtilities.GetSpeakers()
    ep = getattr(dev, "EndpointVolume", None)
    if ep is not None:
        return ep
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))


def get_volume() -> int:
    return int(round(_endpoint().GetMasterVolumeLevelScalar() * 100))


def set_volume(level: int) -> int:
    level = max(0, min(100, int(level)))
    ep = _endpoint()
    ep.SetMasterVolumeLevelScalar(level / 100.0, None)
    if level > 0:
        ep.SetMute(0, None)
    return level


def change_volume(delta: int) -> int:
    return set_volume(get_volume() + delta)


def set_mute(on: bool) -> None:
    _endpoint().SetMute(1 if on else 0, None)


# ---------------------------------------------------------------- програми

ALIASES = {
    "калкулатор": "Calculator", "калкулатора": "Calculator", "смятане": "Calculator",
    "бележник": "Notepad", "бележника": "Notepad", "нотпад": "Notepad",
    "пейнт": "Paint", "паинт": "Paint", "рисуване": "Paint",
    "настройки": "Settings", "настройките": "Settings",
    "файлове": "File Explorer", "файловете": "File Explorer", "папките": "File Explorer", "експлорър": "File Explorer",
    "моите документи": "File Explorer", "компютъра": "File Explorer",
    "диспечера на задачите": "Task Manager", "диспечер на задачите": "Task Manager", "таск мениджър": "Task Manager",
    "таск мениджъра": "Task Manager",
    "стийм": "Steam", "стийма": "Steam", "дискорд": "Discord", "дискорда": "Discord", "спотифай": "Spotify",
    "обс": "OBS Studio", "о би ес": "OBS Studio", "вс код": "Visual Studio Code", "вскод": "Visual Studio Code",
    "вижуъл студио код": "Visual Studio Code", "код": "Visual Studio Code",
    "кс": "Counter-Strike 2", "каунтър страйк": "Counter-Strike 2", "каунтъра": "Counter-Strike 2", "кс2": "Counter-Strike 2",
    "роблокс": "Roblox Player", "роблокс студио": "Roblox Studio", "студиото": "Roblox Studio",
    "ворд": "Word", "уърд": "Word", "ексел": "Excel", "ексела": "Excel", "пауърпойнт": "PowerPoint",
    "брейв": "Brave", "брейва": "Brave", "едж": "Microsoft Edge", "хром": "Google Chrome",
    "снимки": "Photos", "снимките": "Photos", "камерата": "Camera", "часовник": "Clock", "часовника": "Clock",
    "тикток студио": "TikTok LIVE Studio", "тик ток студио": "TikTok LIVE Studio", "путти": "PuTTY", "пути": "PuTTY",
    "лм студио": "LM Studio", "бионик": "Bionic", "докер": "Docker Desktop", "виртуал бокс": "Oracle VirtualBox",
    "виртуалбокс": "Oracle VirtualBox", "ножицата": "Snipping Tool", "снипинг тул": "Snipping Tool",
    "obs": "OBS Studio", "cs2": "Counter-Strike 2", "кс 2": "Counter-Strike 2", "vs code": "Visual Studio Code",
    "ноутпад": "Notepad", "фаерфокс": "Firefox", "ворда": "Word", "докера": "Docker Desktop",
}
# общи думи в имената: сами по себе не стигат за съвпадение („Microsoft“, „Studio“, „Games Launcher“, „Code“)
_GENERIC = {phonetic(w) for w in (
    "microsoft", "майкрософт", "studio", "студио", "games", "game", "геймс", "лаунчър", "launcher", "code", "код",
    "desktop", "десктоп", "windows", "уиндоус", "player", "плейър", "manager", "мениджър", "center", "centre",
    "tools", "tool", "app", "client", "connect", "store", "стор", "of", "the", "for", "and")}


def _has_word(tok: str, name: str) -> bool:
    """Думата от казаното се среща (звуково) в името на програмата."""
    p = phonetic(tok).replace(" ", "")
    if not p:
        return True
    compact = phonetic(name).replace(" ", "")
    return p in compact or (len(p) >= 3 and fuzz.partial_ratio(p, compact) >= 80)


def _word_match(spoken: str, name: str) -> bool:
    """Само когато казаното съдържа обща дума: поне една отличителна дума трябва да е в името; ако всички са общи –
    всички (иначе „Studio“ или „Microsoft“ стигат, за да се отвори друга програма)."""
    toks = [t for t in norm(spoken).split() if phonetic(t)]
    key = [t for t in toks if phonetic(t) not in _GENERIC]
    if len(key) == len(toks):
        return True
    return any(_has_word(t, name) for t in key) if key else all(_has_word(t, name) for t in toks)
# програми, които Пикси НЕ отваря с глас (могат да пускат команди)
BLOCKED = ("powershell", "command prompt", "cmd", "terminal", "registry", "regedit", "windows tools",
           "uninstall", "деинсталир", "recovery", "disk management", "bash", "powershell ise")
# обвивки на терминали: цялото име (или началото му), за да остане „WSL Settings“
_SHELL_NAMES = ("wsl", "ubuntu", "debian", "kali linux", "opensuse", "git bash", "msys2", "cygwin")


def is_blocked(name: str) -> bool:
    low = name.lower()
    if any(b in low for b in BLOCKED):
        return True
    return "settings" not in low and any(low == w or low.startswith(w + " ") for w in _SHELL_NAMES)


class Apps:
    """Списък с програмите от Start менюто (Get-StartApps), пазен в data/apps.json за един ден."""

    def __init__(self, cache: Path | None = None):
        self.cache = cache or DATA / "apps.json"
        self.items: list[dict] = []

    def load(self, refresh: bool = False) -> list[dict]:
        stale: list[dict] = []
        try:
            cached = json.loads(self.cache.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                stale = cached
                if not refresh and time.time() - self.cache.stat().st_mtime < 86400:
                    self.items = cached
                    return self.items
        except (OSError, ValueError):
            pass
        if IS_WIN:
            try:
                out = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                    capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                data = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
                if isinstance(data, dict):
                    data = [data]
                fresh = [{"name": d.get("Name", ""), "id": d.get("AppID", "")} for d in data if d.get("Name")]
                if fresh:                      # празен отговор (грешка, прекъсване) не е нов кеш
                    self.items = fresh
                    self.cache.parent.mkdir(parents=True, exist_ok=True)
                    self.cache.write_text(json.dumps(self.items, ensure_ascii=False), encoding="utf-8")
            except Exception:
                log.exception("Get-StartApps")
        if not self.items and stale:           # PowerShell се провали: старият списък е по-добър от празен
            self.items = stale
        return self.items

    def find(self, spoken: str) -> dict | None:
        """„дискорд“ → {"name": "Discord", ...}. None ако нищо не прилича достатъчно."""
        if not self.items:
            self.load()
        s = norm(spoken)
        s = ALIASES.get(s, s)
        best, score = None, 0.0
        for it in self.items:
            name = it["name"]
            low = name.lower()
            if is_blocked(name) or not _word_match(s, name):
                continue
            sc = similar(s, name)
            # „стийм“ трябва да намери „Steam“, а не „Steamworks Common Redistributables“
            if norm(s) == low:
                sc = 101
            elif low.startswith(s.lower()) and len(s) >= 4:
                sc = max(sc, 92)
            sc -= min(8, max(0, len(low) - len(s)) * 0.15)
            if sc > score:
                best, score = it, sc
        return best if score >= 78 else None

    @staticmethod
    def launch(item: dict) -> None:
        app_id = item.get("id", "")
        if not IS_WIN or not app_id:
            return
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


# ---------------------------------------------------------------- прозорци

if IS_WIN:
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]


def _class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def is_fullscreen_rect(win: tuple[int, int, int, int], mon: tuple[int, int, int, int]) -> bool:
    l, t, r, b = win
    ml, mt, mr, mb = mon
    return l <= ml and t <= mt and r >= mr and b >= mb


def foreground_fullscreen(own_pid: int | None = None, my_hwnd: int | None = None) -> bool:
    """Има ли програма на цял екран отпред (игра, видео)? Работният плот не се брои.
    my_hwnd – прозорецът на асистента: брои се само ако играта е на НЕГОВИЯ монитор."""
    if not IS_WIN:
        return False
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    if _class_name(hwnd) in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False
    if own_pid and _pid(hwnd) == own_pid:
        return False
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    mon = user32.MonitorFromWindow(hwnd, 2)
    if my_hwnd and user32.MonitorFromWindow(my_hwnd, 2) != mon:
        return False                      # играта е на друг монитор – асистентът си стои
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    return is_fullscreen_rect((rect.left, rect.top, rect.right, rect.bottom), (m.left, m.top, m.right, m.bottom))


def close_app(spoken: str) -> list[str]:
    """Затваря нормално (WM_CLOSE) прозорците на програма. Връща имената на процесите."""
    import psutil
    if not IS_WIN:
        return []
    target = norm(ALIASES.get(norm(spoken), spoken))
    WM_CLOSE = 0x0010
    hits: dict[int, str] = {}

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        pid = _pid(hwnd)
        try:
            pname = psutil.Process(pid).name().rsplit(".", 1)[0]
        except Exception:
            return True
        if pid == os.getpid() or pname.lower() in ("explorer", "python", "pythonw"):
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if similar(target, pname) >= 82 or similar(target, title.split(" - ")[-1]) >= 85:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            hits[pid] = pname
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return sorted(set(hits.values()))


def app_windows(spoken: str) -> list[tuple[int, str, str]]:
    """Видимите прозорци на програма: [(hwnd, име на процеса, заглавие)]. Не пипа нищо."""
    import psutil
    if not IS_WIN:
        return []
    target = norm(ALIASES.get(norm(spoken), spoken))
    found: list[tuple[int, str, str]] = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        pid = _pid(hwnd)
        try:
            pname = psutil.Process(pid).name().rsplit(".", 1)[0]
        except Exception:
            return True
        if pid == os.getpid() or pname.lower() in ("explorer", "python", "pythonw", "textinputhost",
                                                    "applicationframehost", "searchhost", "shellexperiencehost"):
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if similar(target, pname) >= 82 or similar(target, title.split(" - ")[-1]) >= 85:
            found.append((int(hwnd), pname, title))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def focus_window(hwnd: int) -> bool:
    """Вади прозореца отпред (и от минимизиран). Windows понякога не дава – връща дали е успяло."""
    if not IS_WIN or not hwnd:
        return False
    kernel32 = ctypes.WinDLL("kernel32")
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                       # SW_RESTORE
    fg = user32.GetForegroundWindow()
    me = kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(other and other != me and user32.AttachThreadInput(me, other, True))
    try:
        # кратко натискане на Alt – иначе Windows забранява смяната на прозореца отпред
        _send([(VK["Alt"], 0, 0), (VK["Alt"], 0, KEYEVENTF_KEYUP)])
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, other, False)
    time.sleep(0.15)
    return int(user32.GetForegroundWindow() or 0) == int(hwnd)


def is_foreground(hwnd: int) -> bool:
    return IS_WIN and int(user32.GetForegroundWindow() or 0) == int(hwnd)


def focus_app(spoken: str) -> tuple[int, str] | None:
    """Ако програмата вече е отворена – вади я отпред и връща (hwnd, име). Иначе None."""
    wins = app_windows(spoken)
    if not wins:
        return None
    # най-големия прозорец (главния), не някое малко изскачащо
    def area(w):
        r = wintypes.RECT()
        user32.GetWindowRect(w[0], ctypes.byref(r))
        return (r.right - r.left) * (r.bottom - r.top)
    hwnd, pname, title = max(wins, key=area)
    focus_window(hwnd)
    return hwnd, pname


def wait_for_app(spoken: str, timeout: float = 12.0) -> tuple[int, str] | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = focus_app(spoken)
        if got:
            return got
        time.sleep(0.5)
    return None
