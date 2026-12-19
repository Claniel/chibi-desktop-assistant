"""„Какво има на екрана“: снимка на монитора с активния прозорец.

Снимката остава в паметта – не се записва на диска и не излиза от компютъра: описва я местният модел
(Gemma със зрение) през 127.0.0.1."""

from __future__ import annotations

import ctypes
import io
import logging
import os

log = logging.getLogger("pixie.screen")
MAX_SIDE = 1280
QUESTION = ("Това е снимка на екрана на потребителя. Кажи на български с едно-две кратки изречения за слушане "
            "какво има на него: коя програма или сайт е отпред и какво се вижда там. Малкото аниме момиче в "
            "ъгъла си ти – не го споменавай. Без списъци и без въведение.")


def active_monitor() -> tuple[int, int, int, int] | None:
    """(ляво, горе, дясно, долу) на монитора, на който е активният прозорец; None, ако не се разбере."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
        user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MONITORINFO))
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        mon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 1)      # 1 = основният, ако няма прозорец
        if not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
            return None
        r = info.rcMonitor
        return (r.left, r.top, r.right, r.bottom) if r.right > r.left and r.bottom > r.top else None
    except Exception:
        log.exception("не намирам монитора")
        return None


def shrink(img, max_side: int = MAX_SIDE):
    """Смалява картинката, така че по-дългата ѝ страна да е най-много max_side (по-малките не се пипат)."""
    w, h = img.size
    k = max_side / max(w, h, 1)
    if k >= 1:
        return img
    from PIL import Image
    return img.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)


def to_jpeg(img, quality: int = 85) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def grab(max_side: int = MAX_SIDE) -> bytes | None:
    """JPEG на монитора с активния прозорец (смален). None, ако не стане."""
    try:
        from PIL import ImageGrab
        box = active_monitor()
        img = ImageGrab.grab(bbox=box, all_screens=True) if box else ImageGrab.grab()
        return to_jpeg(shrink(img, max_side))
    except Exception:
        log.exception("снимката на екрана не стана")
        return None
