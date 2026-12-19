"""Пикси на екрана: прозрачен прозорец винаги отгоре, който НИКОГА не взема фокуса (не пречи на игри и писане).

Рисува се с код (докато няма картинки от ChatGPT) или от art/frames/*.png.
Мига, диша, движи уста като говори, понякога се разхожда, маха, оглежда се, заспива при дълга тишина."""

from __future__ import annotations

import ctypes
import json
import math
import os
import random
import time
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, QPoint, QPointF, QPropertyAnimation, QRect, QRectF,
                            Qt, QTimer, Signal)
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QFontMetrics, QIcon, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPalette, QPen, QPixmap, QRadialGradient, QRegion, QTransform)
from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QSlider, QSystemTrayIcon, QWidget, QWidgetAction

from . import i18n
from .config import ART

SKY = QColor("#8FD3F4")
SKY_LIGHT = QColor("#CFEFFF")
SKY_DEEP = QColor("#3BA7E0")
OUTLINE = QColor("#2B5D8A")
SKIN = QColor("#FFE9DE")
BLUSH = QColor(255, 140, 160, 90)
WHITE = QColor("#FFFFFF")
SHORTS = QColor("#A8DBF5")

W, H = 170, 215          # рисувателно поле (преди мащаба)


class Bridge(QObject):
    """Мост от работните нишки към екрана (сигналите се изпълняват в главната нишка)."""
    sig_state = Signal(str)
    sig_bubble = Signal(str, str)
    sig_side = Signal(str)
    sig_visible = Signal(bool)
    sig_quit = Signal()
    sig_mouth = Signal(float)
    sig_level = Signal(float)
    sig_monitor = Signal(str)
    sig_peek = Signal(bool)
    sig_point = Signal(int, int, int, int)
    sig_act = Signal(str)
    sig_character = Signal(str)
    sig_mic = Signal(str)

    # интерфейсът UI на асистента
    def state(self, s): self.sig_state.emit(s)
    def bubble(self, text, who): self.sig_bubble.emit(i18n.tr(text) if who == "me" else text, who)   # нейното – на избрания език
    def side(self, s): self.sig_side.emit(s)
    def visible(self, on): self.sig_visible.emit(on)
    def quit(self): self.sig_quit.emit()
    def mouth(self, v): self.sig_mouth.emit(v)
    def level(self, v): self.sig_level.emit(v)
    def monitor(self, which): self.sig_monitor.emit(str(which))
    def peek(self, on): self.sig_peek.emit(bool(on))
    def act(self, name): self.sig_act.emit(str(name))
    def character(self, name): self.sig_character.emit(str(name))
    def mic(self, state): self.sig_mic.emit(str(state))
    def point(self, left, top, right, bottom): self.sig_point.emit(int(left), int(top), int(right), int(bottom))


def no_activate(widget: QWidget) -> None:
    """WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW: кликът не краде фокуса, няма бутон в лентата."""
    if os.name != "nt":
        return
    try:
        hwnd = int(widget.winId())
        GWL_EXSTYLE = -20
        WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = 0x08000000, 0x00000080, 0x00000008
        u = ctypes.windll.user32
        get = u.GetWindowLongPtrW if hasattr(u, "GetWindowLongPtrW") else u.GetWindowLongW
        set_ = u.SetWindowLongPtrW if hasattr(u, "SetWindowLongPtrW") else u.SetWindowLongW
        get.restype = ctypes.c_ssize_t
        set_.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
        style = get(hwnd, GWL_EXSTYLE)
        set_(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST)
    except Exception:
        pass


# ======================================================================= героят


class Look:
    """Състояние на анимацията – чиста логика, тества се без прозорец."""

    def __init__(self):
        self.t = 0.0
        self.state = "idle"        # idle | listening | thinking | talking | sleeping
        self.mouth = 0.0
        self.blink_at = 2.0
        self.blink_until = 0.0
        self.look_x = 0.0
        self.look_target = 0.0
        self.wave_until = 0.0
        self.happy_until = 0.0
        self.walking = False
        self.walk_dir = 1          # 1 = надясно, -1 = наляво
        self.dozing = False
        self.pout_until = 0.0
        self.act = ""              # движение по желание: dance | wave | cheer | sit
        self.act_t0 = 0.0
        self.act_until = 0.0
        self.peek = ""             # „left“/„right“, докато наднича от ръба на екрана
        self.held = False          # носиш я с мишката
        self.falling = False       # пусната е във въздуха и пада

    def start(self, act: str, seconds: float) -> None:
        self.act, self.act_t0, self.act_until = act, self.t, self.t + seconds

    @property
    def acting(self) -> str:
        return self.act if self.t < self.act_until else ""

    def step(self, dt: float) -> None:
        self.t += dt
        if self.t >= self.blink_at:
            self.blink_until = self.t + 0.13
            self.blink_at = self.t + random.uniform(2.2, 6.0)
            if random.random() < 0.18:            # двойно мигане
                self.blink_at = self.t + 0.3
        if random.random() < dt * 0.15 and not self.walking:
            self.look_target = random.choice([-1.0, 0.0, 0.0, 1.0])
        self.look_x += (self.look_target - self.look_x) * min(1.0, dt * 6)

    @property
    def eyes_closed(self) -> bool:
        return self.state == "sleeping" or self.dozing or self.t < self.blink_until

    @property
    def happy(self) -> bool:
        return self.t < self.happy_until

    @property
    def waving(self) -> bool:
        return self.t < self.wave_until

    @property
    def pout(self) -> bool:
        return self.t < self.pout_until

    def bob(self) -> float:
        if self.walking:
            return -abs(math.sin(self.t * 9)) * 5
        if self.state == "sleeping" or self.dozing:
            return 0.0                       # докато спи, стои съвсем неподвижно
        return math.sin(self.t * 2.0) * 2.2


def _cloud(p: QPainter, cx: float, cy: float, s: float, fill: QColor, pen: QPen | None = None) -> None:
    path = QPainterPath()
    for dx, dy, r in ((-0.55, 0.1, 0.42), (0.0, -0.18, 0.55), (0.55, 0.08, 0.45), (0.15, 0.22, 0.4),
                      (-0.25, 0.25, 0.38)):
        e = QPainterPath()
        e.addEllipse(QPointF(cx + dx * s, cy + dy * s), r * s, r * s)
        path = e if path.isEmpty() else path.united(e)
    if pen:
        p.setPen(pen)
    else:
        p.setPen(Qt.NoPen)
    p.setBrush(fill)
    p.drawPath(path)


def draw_pixie(p: QPainter, look: Look) -> None:
    """Пикси, нарисувана с код (chibi). Координати в поле W×H."""
    p.setRenderHint(QPainter.Antialiasing)
    cx = W / 2
    y0 = look.bob()
    line = QPen(OUTLINE, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    flip = look.walking and look.walk_dir > 0

    p.save()
    if flip:
        p.translate(W, 0)
        p.scale(-1, 1)

    # сянка
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(20, 60, 100, 45))
    sh = 1.0 - min(0.3, abs(y0) / 20)
    p.drawEllipse(QPointF(cx, H - 8), 34 * sh, 6 * sh)

    p.translate(0, y0)

    # крака
    swing = math.sin(look.t * 9) * 6 if look.walking else 0
    for i, sx in enumerate((-11, 11)):
        dx = swing if i == 0 else -swing
        p.setPen(line)
        p.setBrush(SKIN)
        p.drawRoundedRect(QRectF(cx + sx - 6 + dx * 0.4, H - 46, 12, 28), 5, 5)
        p.setBrush(WHITE)                                    # обувки
        p.drawRoundedRect(QRectF(cx + sx - 9 + dx * 0.6, H - 22, 18, 10), 5, 5)
        p.setPen(Qt.NoPen)
        p.setBrush(SKY_DEEP)
        p.drawRect(QRectF(cx + sx - 8 + dx * 0.6, H - 15, 16, 2))

    # шорти
    p.setPen(line)
    p.setBrush(SHORTS)
    p.drawRoundedRect(QRectF(cx - 24, H - 58, 48, 18), 6, 6)

    # суитшърт
    body = QPainterPath()
    body.moveTo(cx - 26, 108)
    body.cubicTo(cx - 34, 125, cx - 32, 150, cx - 30, 162)
    body.lineTo(cx + 30, 162)
    body.cubicTo(cx + 32, 150, cx + 34, 125, cx + 26, 108)
    body.cubicTo(cx + 12, 102, cx - 12, 102, cx - 26, 108)
    p.setPen(line)
    g = QLinearGradient(0, 105, 0, 162)
    g.setColorAt(0, WHITE)
    g.setColorAt(1, QColor("#E6F5FD"))
    p.setBrush(g)
    p.drawPath(body)
    p.setPen(QPen(SKY_DEEP, 1.6))
    p.drawLine(QPointF(cx - 5, 112), QPointF(cx - 6, 126))            # връзки на качулката
    p.drawLine(QPointF(cx + 5, 112), QPointF(cx + 6, 126))
    _cloud(p, cx + 12, 142, 7, SKY, QPen(SKY_DEEP, 0.8))             # облаче на гърдите

    # ръце (ръкави) – над тялото, отстрани
    def arm(side: int, raised: bool):
        p.save()
        p.translate(cx + side * 25, 112)
        if raised:
            ang = -140 + math.sin(look.t * 14) * 15
        elif look.walking:
            ang = -side * 12 + math.sin(look.t * 9 + (0 if side < 0 else math.pi)) * 20
        else:
            ang = -side * 12 + math.sin(look.t * 2) * 1.5
        p.rotate(ang)
        p.setPen(line)
        p.setBrush(SKY)
        p.drawRoundedRect(QRectF(-7, -4, 14, 30), 7, 7)
        p.setBrush(SKIN)
        p.drawEllipse(QPointF(0, 29), 6.5, 6.5)
        p.restore()

    arm(-1, False)
    if not look.waving:
        arm(1, False)

    # коса отзад
    p.setPen(line)
    hair = QRadialGradient(cx - 10, 40, 80)
    hair.setColorAt(0, SKY_LIGHT)
    hair.setColorAt(0.6, SKY)
    hair.setColorAt(1, QColor("#74C4EC"))
    p.setBrush(hair)
    back = QPainterPath()
    back.addEllipse(QPointF(cx, 66), 53, 52)
    back.addRoundedRect(QRectF(cx - 52, 66, 26, 52), 12, 12)
    back.addRoundedRect(QRectF(cx + 26, 66, 26, 52), 12, 12)
    p.drawPath(back.simplified())

    # глава
    tilt = math.sin(look.t * 0.7) * 2.5 + look.look_x * 2
    p.save()
    p.translate(cx, 75)
    p.rotate(tilt)
    p.translate(-cx, -75)
    p.setBrush(SKIN)
    p.drawEllipse(QPointF(cx, 72), 44, 41)

    # руменина
    p.setPen(Qt.NoPen)
    p.setBrush(BLUSH)
    p.drawEllipse(QPointF(cx - 27, 88), 8, 4.5)
    p.drawEllipse(QPointF(cx + 27, 88), 8, 4.5)

    # очи
    ex = look.look_x * 3
    for sx in (-17, 17):
        x, y = cx + sx, 76
        if look.eyes_closed or look.happy:
            p.setPen(QPen(OUTLINE, 2.4, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            path = QPainterPath()
            if look.happy and not look.eyes_closed:
                path.moveTo(x - 8, y + 2)
                path.quadTo(x, y - 8, x + 8, y + 2)       # ^ ^
            else:
                path.moveTo(x - 8, y)
                path.quadTo(x, y + 6, x + 8, y)           # затворени
            p.drawPath(path)
            continue
        p.setPen(QPen(OUTLINE, 1.8))
        p.setBrush(WHITE)
        p.drawEllipse(QPointF(x, y), 9, 11.5)
        iris = QLinearGradient(0, y - 10, 0, y + 10)
        iris.setColorAt(0, QColor("#1F7FB8"))
        iris.setColorAt(1, QColor("#7ED0F7"))
        p.setPen(Qt.NoPen)
        p.setBrush(iris)
        p.drawEllipse(QPointF(x + ex, y + 1), 7, 9.5)
        p.setBrush(QColor("#164E78"))
        p.drawEllipse(QPointF(x + ex, y + 2), 3.4, 4.6)
        p.setBrush(WHITE)
        p.drawEllipse(QPointF(x + ex - 2.6, y - 3.2), 2.6, 2.6)
        p.drawEllipse(QPointF(x + ex + 2.2, y + 4.0), 1.2, 1.2)
        p.setPen(QPen(OUTLINE, 2.6, Qt.SolidLine, Qt.RoundCap))     # мигли отгоре
        p.drawArc(QRectF(x - 9.5, y - 12, 19, 18), 20 * 16, 140 * 16)

    # уста
    my = 96
    p.setPen(QPen(QColor("#8A3B4F"), 1.6, Qt.SolidLine, Qt.RoundCap))
    if look.state == "talking" and look.mouth > 0.08:
        h = 2.5 + look.mouth * 7
        p.setBrush(QColor("#C2475E"))
        p.drawEllipse(QPointF(cx, my + h / 2), 4 + look.mouth * 1.5, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FF9DB0"))
        p.drawEllipse(QPointF(cx, my + h * 0.9), 2.8, h * 0.35)
    elif look.state == "sleeping" or look.dozing:
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(cx, my + 1), 2, 1.6)
    else:
        p.setBrush(Qt.NoBrush)
        path = QPainterPath()
        w = 6 if not look.happy else 8
        path.moveTo(cx - w, my)
        path.quadTo(cx, my + (6 if look.happy else 4.5), cx + w, my)
        p.drawPath(path)

    # бретон
    p.setPen(line)
    p.setBrush(hair)
    bangs = QPainterPath()
    bangs.moveTo(cx - 47, 74)
    bangs.cubicTo(cx - 52, 30, cx - 20, 14, cx + 4, 16)
    bangs.cubicTo(cx + 34, 16, cx + 54, 36, cx + 47, 74)
    bangs.lineTo(cx + 38, 58)
    bangs.lineTo(cx + 30, 66)
    bangs.lineTo(cx + 22, 50)
    bangs.lineTo(cx + 12, 62)
    bangs.lineTo(cx + 2, 46)
    bangs.lineTo(cx - 8, 62)
    bangs.lineTo(cx - 18, 48)
    bangs.lineTo(cx - 28, 64)
    bangs.lineTo(cx - 38, 54)
    bangs.closeSubpath()
    p.drawPath(bangs)
    p.setPen(QPen(SKY_LIGHT, 2.2, Qt.SolidLine, Qt.RoundCap))     # отблясъци
    p.drawLine(QPointF(cx - 24, 28), QPointF(cx - 12, 22))
    p.drawLine(QPointF(cx + 10, 22), QPointF(cx + 22, 26))
    # облаче в косата
    _cloud(p, cx + 36, 30, 10, WHITE, QPen(OUTLINE, 1.4))
    p.restore()   # глава
    if look.waving:
        arm(1, True)              # махащата ръка е пред косата
    p.restore()   # обръщане

    # ефекти над всичко (не се обръщат)
    p.save()
    p.translate(0, y0)
    if look.state == "listening":
        p.setBrush(Qt.NoBrush)
        for i in range(3):
            a = (math.sin(look.t * 6 - i) + 1) / 2
            p.setPen(QPen(QColor(59, 167, 224, int(80 + a * 150)), 2.2, Qt.SolidLine, Qt.RoundCap))
            r = 10 + i * 7
            p.drawArc(QRectF(cx + 46 - r, 70 - r, 2 * r, 2 * r), -45 * 16, 90 * 16)
    elif look.state == "thinking":
        p.setPen(QPen(OUTLINE, 1.4))
        for i in range(3):
            a = (math.sin(look.t * 5 - i * 0.9) + 1) / 2
            p.setBrush(QColor(255, 255, 255, int(150 + a * 105)))
            p.drawEllipse(QPointF(cx + 38 + i * 11, 18 - i * 4 - a * 3), 4 + a, 4 + a)
    elif look.state == "sleeping" or look.dozing:
        f = QFont("Segoe UI", 11, QFont.Bold)
        p.setFont(f)
        for i in range(3):
            ph = (look.t * 0.5 + i / 3) % 1
            p.setPen(QColor(43, 93, 138, int(255 * (1 - ph))))
            p.drawText(QPointF(cx + 34 + ph * 18 + i * 4, 30 - ph * 26), "z")
    p.restore()


def _alpha(pm: QPixmap, step: int = 3):
    import numpy as np
    img = pm.toImage().convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    arr = np.frombuffer(img.constBits(), np.uint8, img.sizeInBytes()).reshape(h, img.bytesPerLine() // 4, 4)
    return arr[::step, :w:step, 3] > 128


def _iou(a: QPixmap, b: QPixmap) -> float:
    if a.size() != b.size():
        return 0.0
    x, y = _alpha(a), _alpha(b)
    union = (x | y).sum()
    return float((x & y).sum() / union) if union else 0.0


class Sprites:
    """Картинки от art/<герой>/frames/*.png (нарязани с tools/slice_art.py). Ако ги няма – рисува се с код."""

    NAMES = ("idle", "blink", "talk", "listen", "think", "happy", "pout", "sleep",
             "walk_0", "walk_1", "walk_2", "walk_3", "sleep_1", "listen_blink", "peek", "peek_blink",
             "dance_0", "dance_1", "dance_2", "dance_3", "sit_0", "sit_1", "sit_2", "sit_3",
             "wave_0", "wave_1", "wave_2", "wave_3", "cheer_0", "cheer_1", "cheer_2", "cheer_3",
             "hang", "hang_blink")

    def __init__(self, folder: Path | None = None):
        self.frames: dict[str, QPixmap] = {}
        folder = folder or ART / "frames"
        self.base = 0                        # ръстът на правия герой + въздух (от рязането); 0 = цялото платно
        self.zoom = 1.0                      # колко по-голям е на екрана (layout.json → zoom), напр. голямата версия
        try:
            z = float(json.loads((folder.parent / "layout.json").read_text(encoding="utf-8")).get("zoom", 1.0))
            self.zoom = z if 0.3 <= z <= 4.0 else 1.0
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        try:
            self.base = int(json.loads((folder / "meta.json").read_text(encoding="utf-8")).get("base_h", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        for n in self.NAMES:
            f = folder / f"{n}.png"
            if f.exists():
                pm = QPixmap(str(f))
                if not pm.isNull():
                    self.frames[n] = pm
        # ако позата за говорене/мигане е различна от основната – не ги редуваме (иначе „подскача“)
        idle = self.frames.get("idle")
        self.talk_swap = bool(idle and "talk" in self.frames and _iou(idle, self.frames["talk"]) >= 0.93)
        self.blink_ok = bool(idle and "blink" in self.frames and _iou(idle, self.frames["blink"]) >= 0.93)

    @property
    def ok(self) -> bool:
        return "idle" in self.frames

    @property
    def base_h(self) -> int:
        return self.base or (self.frames["idle"].height() if "idle" in self.frames else 1)

    # движение → (кадри в секунда, ред на кадрите); върти се, докато трае
    ACTS = {"dance": (4.0, (0, 1, 2, 3)), "wave": (6.0, (0, 1, 2, 1, 2, 1, 2, 3)), "cheer": (7.0, (0, 1, 2, 2, 3))}

    def cycle(self, act: str, since: float) -> str | None:
        """Кой кадър от движението се пада в този момент (None, ако кадрите му липсват)."""
        fps, order = self.ACTS[act]
        name = f"{act}_{order[int(max(0.0, since) * fps) % len(order)]}"
        return name if name in self.frames else None

    def pick(self, look: Look) -> tuple[QPixmap, bool]:
        f = self.frames
        flip = False
        act = look.acting
        if look.walking and any(k.startswith("walk") for k in f):
            walk = sorted(k for k in f if k.startswith("walk"))
            name = walk[int(look.t * 8) % len(walk)]
            flip = look.walk_dir > 0             # кадрите гледат наляво
        elif look.held and "hang" in f:
            name = "hang_blink" if look.t < look.blink_until and "hang_blink" in f else "hang"   # виси
        elif look.held and "pout" in f:
            name = "pout"                        # няма кадър за висене – поне се цупи
        elif look.falling and "cheer_2" in f:
            name = "cheer_2"                     # пада с разперени ръце
        elif look.walking:
            name = "idle"                        # без кадри за ходене – подскача и се обръща накъдето върви
            flip = look.walk_dir > 0
        elif look.state == "sleeping" or look.dozing:
            name = "sleep" if "sleep" in f else ("blink" if "blink" in f else "idle")
        elif look.pout and "pout" in f:
            name = "pout"
        elif look.peek and "peek" in f and look.state in ("idle", "listening"):
            name = "peek_blink" if look.t < look.blink_until and "peek_blink" in f else "peek"
            flip = look.peek == "left"           # нарисувана е да наднича от десния ръб на екрана
        elif look.state == "talking":
            if "talk" not in f:
                name = "idle"
            elif self.talk_swap:
                name = "talk" if look.mouth > 0.3 else "idle"
            else:
                name = "talk"                    # различна поза – държим я, докато говори
        # движенията (танц, сядане…) са преди слушането и мисленето: след разговор тя „слуша“ още малко и
        # иначе „Седни“ от менюто не се вижда; седнала си остава седнала и докато те слуша
        elif act in self.ACTS and self.cycle(act, look.t - look.act_t0):
            name = self.cycle(act, look.t - look.act_t0)
        elif act == "sit" and "sit_1" in f:
            edge = min(look.t - look.act_t0, look.act_until - look.t) < 0.22      # тъкмо сяда или вече става
            if edge and "sit_0" in f:
                name = "sit_0"
            elif look.happy and "sit_3" in f:
                name = "sit_3"
            else:
                name = "sit_2" if look.t < look.blink_until and "sit_2" in f else "sit_1"
        elif look.state == "listening" and "listen" in f:
            name = "listen_blink" if look.t < look.blink_until and "listen_blink" in f else "listen"
        elif look.state == "thinking" and "think" in f:
            name = "think"
        elif look.waving and self.cycle("wave", look.t):
            name = self.cycle("wave", look.t)
        elif (look.happy or look.waving) and "happy" in f:
            name = "happy"
        elif look.eyes_closed and "blink" in f and self.blink_ok:
            name = "blink"
        else:
            name = "idle"
        return f.get(name) or f["idle"], flip


def draw_zzz(p: QPainter, look: Look) -> None:
    p.save()
    p.setFont(QFont("Segoe UI", 12, QFont.Bold))
    for i in range(3):
        ph = (look.t * 0.5 + i / 3) % 1
        p.setPen(QColor(43, 93, 138, int(255 * (1 - ph))))
        p.drawText(QPointF(W / 2 + 30 + ph * 18 + i * 4, 36 - ph * 26), "z")
    p.restore()


def draw_listen_waves(p: QPainter, look: Look) -> None:
    p.save()
    p.translate(0, look.bob())
    p.setBrush(Qt.NoBrush)
    for i in range(3):
        a = (math.sin(look.t * 6 - i) + 1) / 2
        p.setPen(QPen(QColor(120, 190, 240, int(80 + a * 150)), 2.4, Qt.SolidLine, Qt.RoundCap))
        r = 9 + i * 7
        p.drawArc(QRectF(W / 2 + 52 - r, 62 - r, 2 * r, 2 * r), -45 * 16, 90 * 16)
    p.restore()


LABEL_H = 24


def draw_label(p: QPainter, name: str, width: float, accent: QColor, dot: QColor | None = None) -> None:
    """Табелка с името над героя. dot: цветна точка пред името – слуша ли в момента (зелено), чака ли клик
    (сиво) или микрофонът е спрян (червено)."""
    if not name:
        return
    pad = 22 + (12 if dot is not None else 0)
    f = QFont("Segoe UI", 10, QFont.Bold)
    p.setFont(f)
    fm = QFontMetrics(f)
    tw = fm.horizontalAdvance(name)
    room = max(20, width - 4)
    while tw + pad > room and f.pointSize() > 7:             # дългото име се смалява, после се съкращава
        f.setPointSize(f.pointSize() - 1)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance(name)
    if tw + pad > room:
        name = fm.elidedText(name, Qt.ElideRight, int(room - pad))
        tw = fm.horizontalAdvance(name)
    p.setFont(f)
    w, h = tw + pad, 19
    r = QRectF((width - w) / 2, 2, w, h)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(accent, 1.6))
    p.setBrush(QColor(18, 20, 30, 190))
    p.drawRoundedRect(r, h / 2, h / 2)
    if dot is not None:
        p.setPen(Qt.NoPen)
        p.setBrush(dot)
        p.drawEllipse(QPointF(r.left() + 11.5, r.center().y()), 3.6, 3.6)
        r = r.adjusted(12, 0, 0, 0)
    p.setPen(QColor(255, 255, 255))
    p.drawText(r, Qt.AlignCenter, name)


def draw_sprite(p: QPainter, pm: QPixmap, flip: bool, look: Look, base_h: int | None = None) -> None:
    """Всички кадри с един и същ мащаб (по височината на idle), за да не „подскача“ размерът."""
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    target_h = H - 8
    s = target_h / (base_h or pm.height())
    w = pm.width() * s
    y0 = look.bob()
    asleep = look.state == "sleeping" or look.dozing
    breathe = 1.0 if asleep else 1 + math.sin(look.t * 2) * 0.008
    p.save()
    p.translate(W / 2, H - 4 + y0)
    p.scale(-s if flip else s, s * breathe)
    p.drawPixmap(QPointF(-pm.width() / 2, -pm.height()), pm)
    p.restore()


def walk_pose(t: float) -> tuple[float, float, float]:
    """Поза при ходене в момент t: (наклон в градуси, подскок 0..1, сплескване 0..1). Една „крачка“ = половин люлеене."""
    ph = t * 9.0
    step = abs(math.sin(ph))                 # 0 = стъпила е, 1 = най-високо във въздуха
    return 5.0 * math.sin(ph), step, 1.0 - step


def draw_sprite_walk(p: QPainter, pm: QPixmap, flip: bool, look: Look, base_h: int | None = None) -> None:
    """Ходене без отделни кадри: клатушка се наляво-надясно около стъпалата, подскача на всяка крачка и леко
    „кляка“ при стъпване (цялата картинка, без рязане – затова няма цепки)."""
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    s = (H - 8) / (base_h or pm.height())
    w, h = pm.width(), pm.height()
    angle, up, down = walk_pose(look.t)
    p.save()
    p.translate(W / 2, H - 4)
    p.scale(-s if flip else s, s)
    p.translate(0, -up * h * 0.022)
    p.rotate(angle - 2.0)                    # люлеене + лек наклон по посоката на движение
    p.scale(1.0 + 0.02 * down, 1.0 - 0.03 * down)
    p.drawPixmap(QPointF(-w / 2, -h), pm)
    p.restore()


# ======================================================================= прозорци


class Bubble(QWidget):
    """Балонче с текст над Пикси. Не взема фокуса, изчезва само."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.text = ""
        self.who = "me"
        self.font_ = QFont("Segoe UI", 10)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.max_w = 300
        self.anchor_x: int | None = None

    def show_text(self, text: str, who: str, anchor: QPoint, align_right: bool) -> None:
        self.text = text if len(text) <= 400 else text[:397] + "…"
        self.who = who
        self.font_.setItalic(who == "you")
        fm = QFontMetrics(self.font_)
        # мери се в max_w - 24 и се рисува в width - 24 (рамка 2 + полета 2 × 11): една и съща ширина
        rect = fm.boundingRect(0, 0, self.max_w - 24, 1000, Qt.TextWordWrap, self.text)
        w, h = min(self.max_w, rect.width() + 28), rect.height() + 22 + 10
        self.resize(w, h)
        self.follow(anchor, align_right)
        self.show()
        no_activate(self)
        self.update()
        self.timer.start(int(max(3.5, len(self.text) / 13) * 1000))

    def follow(self, anchor: QPoint, align_right: bool) -> None:
        """Слага балончето над героя (и го мести, когато тя върви): опашката сочи точно към нея."""
        w, h = self.width(), self.height()
        x = anchor.x() - w + 40 if align_right else anchor.x() - 40
        scr = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        g = scr.availableGeometry()
        x = max(g.left() + 4, min(x, g.right() - w - 4))
        y = max(g.top() + 4, anchor.y() - h)
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)
        if getattr(self, "anchor_x", None) != anchor.x():
            self.anchor_x = anchor.x()
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1, 1, self.width() - 2, self.height() - 12)
        path = QPainterPath()
        path.addRoundedRect(r, 12, 12)
        tail = QPainterPath()
        ax = getattr(self, "anchor_x", None)
        tx = max(22, min(self.width() - 22, ax - self.x())) if ax is not None else 46
        tail.moveTo(tx - 8, r.bottom() - 1)
        tail.lineTo(tx, self.height() - 1)
        tail.lineTo(tx + 8, r.bottom() - 1)
        path = path.united(tail)
        if self.who == "you":
            p.setPen(QPen(QColor(150, 170, 190), 1.4))
            p.setBrush(QColor(245, 248, 252, 235))
        else:
            p.setPen(QPen(SKY_DEEP, 2))
            p.setBrush(QColor(255, 255, 255, 245))
        p.drawPath(path)
        p.setFont(self.font_)
        p.setPen(QColor(70, 90, 110) if self.who == "you" else QColor(30, 60, 90))
        p.drawText(r.adjusted(11, 9, -11, -6), Qt.TextWordWrap, self.text)


def to_logical(left: int, top: int, right: int, bottom: int) -> QRect:
    """Правоъгълник в пиксели на екрана (както го дава Windows) → в единиците на Qt (при мащаб 125 %, 150 %…)."""
    cx, cy = (left + right) / 2, (top + bottom) / 2
    for s in QApplication.screens():
        g, k = s.geometry(), s.devicePixelRatio() or 1.0
        if g.x() <= cx < g.x() + g.width() * k and g.y() <= cy < g.y() + g.height() * k:
            return QRect(int(g.x() + (left - g.x()) / k), int(g.y() + (top - g.y()) / k),
                         max(1, int((right - left) / k)), max(1, int((bottom - top) / k)))
    return QRect(left, top, max(1, right - left), max(1, bottom - top))


class Pointer(QWidget):
    """Златна рамка, която се свива върху бутона, който Пикси натиска – за да видиш какво прави.
    Не взема фокуса и пропуска кликовете през себе си; изчезва сама след по-малко от секунда."""

    LIFE = 0.9
    ROOM = 16            # колко по-широка от бутона започва рамката

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.t0 = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)

    def show_at(self, rect: QRect) -> None:
        self.setGeometry(rect.adjusted(-self.ROOM, -self.ROOM, self.ROOM, self.ROOM))
        self.t0 = time.monotonic()
        self.show()
        no_activate(self)
        self.timer.start()
        self.update()

    def tick(self) -> None:
        if time.monotonic() - self.t0 >= self.LIFE:
            self.timer.stop()
            self.hide()
        else:
            self.update()

    def paintEvent(self, _):
        k = max(0.0, min(1.0, (time.monotonic() - self.t0) / self.LIFE))
        gap = 2 + (self.ROOM - 4) * (1 - min(1.0, k * 2.2)) ** 2          # свива се бързо, после стои и избледнява
        fade = 1.0 if k < 0.55 else max(0.0, 1 - (k - 0.55) / 0.45)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(_tint(MENU_GOLD, int(255 * fade)), 2.6))
        p.setBrush(_tint(MENU_GOLD, int(46 * fade)))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(gap, gap, -gap, -gap), 8, 8)


class Overlay(QWidget):
    def __init__(self, cfg: dict, bridge: Bridge, on_click=None, on_menu=None, fullscreen_check=None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.cfg = cfg
        self.scale = float(cfg.get("scale", 1.0))
        self.label_h = LABEL_H if cfg.get("show_name", True) else 0
        self.setFixedSize(int(W * self.scale), int((H + self.label_h) * self.scale))
        self.look = Look()
        self.sprites = Sprites(ART / cfg.get("character", "pixie") / "frames")
        if self.sprites.zoom != 1.0:
            self.scale *= self.sprites.zoom
            self.setFixedSize(int(W * self.scale), int((H + self.label_h) * self.scale))
        self.accent = QColor(cfg.get("accent", "#E6E6F2"))
        self.bubble = Bubble()
        self.pointer = Pointer()
        self.ask = AskBox(self.accent)
        self.on_click = on_click
        self.on_menu = on_menu
        self.on_character = None               # app.py: да смени и иконката долу при смяна на героя
        self.fullscreen_check = fullscreen_check
        self.user_hidden = False
        self.auto_hidden = False
        self.peeking: str | None = None        # „left“/„right“: наднича от ръба на екрана, полускрита
        self._peek_x = 0
        self._peek_back: QPoint | None = None
        self._press: QPoint | None = None
        self._press_g = QPoint()
        self._moved = False
        self.swing = 0.0                 # наклон в градуси, докато я носиш и малко след това (като махало);
        self.swing_v = 0.0               # положителен = завъртяна по часовника (тялото под ръката – наляво)
        self._drag_x = 0
        self._pivot = QPoint(0, 0)       # мястото, за което е хваната – около него се люлее
        self._pad = 0                    # докато я носиш, прозорчето е по-широко с толкова от всяка страна (за наклона)
        self._th = 0.0                   # махалото: ъгъл на тялото спрямо отвесното (рад, + = тялото е вдясно)…
        self._om = 0.0                   # …и ъглова скорост (рад/с)
        self._carry_prev: tuple[float, float] | None = None    # последното място на ръката (за скорост и ускорение)
        self._carry_v = (0.0, 0.0)       # изгладената скорост на мишката (px/s)
        self.carry_acc = (0.0, 0.0)      # ускорението ѝ (px/s²) – то накланя тялото
        self.falling = False             # пусната е във въздуха и пада малко надолу
        self.fall_v = 0.0
        self._drop_to = 0                # докъде пада (y), след като я пуснеш
        self._press_t = 0.0              # кога е натисната – за разликата между клик и хващане
        self._grab_pos = QPoint(0, 0)    # къде е била, когато са я хванали
        self.on_grab = None              # app.py: вика се с True, ако са я вдигнали, докато спи
        self._grab_cursor = False        # мишката е „хваната ръка“, докато я държиш
        self.mic_state = ""              # on | wait | sleep | off – точката до името (празно = без точка)
        self._last = time.monotonic()
        self.last_activity = time.monotonic()
        self.walk_target: int | None = None
        self.home_x = 0
        self.frames_drawn = 0

        bridge.sig_state.connect(self.set_state)
        bridge.sig_bubble.connect(self.say)
        bridge.sig_side.connect(self.go_side)
        bridge.sig_visible.connect(self.set_user_visible)
        bridge.sig_mouth.connect(self.set_mouth)
        bridge.sig_monitor.connect(self.go_monitor)
        bridge.sig_act.connect(self.do_act)
        bridge.sig_character.connect(self.set_character)
        bridge.sig_mic.connect(self.set_mic)
        bridge.sig_point.connect(lambda l, t, r, b: self.pointer.show_at(to_logical(l, t, r, b)))
        bridge.sig_peek.connect(self.set_peek)

        self.anim = QTimer(self)
        self.anim.timeout.connect(self.tick)
        self.anim.start(50)              # 20 кадъра/с – стига за плавно и почти не товари
        self.wander_timer = QTimer(self)
        self.wander_timer.setSingleShot(True)
        self.wander_timer.timeout.connect(self.wander)
        self._schedule_wander()
        self.fs_timer = QTimer(self)
        self.fs_timer.timeout.connect(self.check_fullscreen)
        if cfg.get("hide_in_fullscreen", True) and fullscreen_check:
            self.fs_timer.start(1500)
        self.place(cfg.get("side", "right"))
        self.restore_pos()

    # ---------------- място

    def _geom(self):
        scr = self.screen() or QApplication.primaryScreen()
        return scr.availableGeometry()

    def _unpad(self) -> None:
        """Преди да я местиш нарочно: прозорчето пак е колкото нея (и наклонът спира)."""
        if self._pad and not self.held():
            self.swing = self.swing_v = 0.0
            self._set_pad(False)

    def place(self, side: str) -> None:
        self._unpad()
        g = self._geom()
        x = g.right() - self.width() - 12 if side == "right" else g.left() + 12
        self.home_x = x
        self.move(x, g.bottom() - self.height() + 2)
        self.cfg["side"] = side

    def restore_pos(self) -> None:
        """Връща я където е била (ако този монитор още го има)."""
        pos = self.cfg.get("pos")
        if not (isinstance(pos, (list, tuple)) and len(pos) == 2):
            return
        pt = QPoint(int(pos[0]), int(pos[1]))
        center = pt + QPoint(self.width() // 2, self.height() // 2)
        if QApplication.screenAt(center) is None:
            return
        self.move(pt)
        self.home_x = pt.x()

    def remember_pos(self) -> None:
        p = self.content_pos()                   # без разширението за наклона
        self.cfg["pos"] = [p.x(), p.y()]
        g = self._geom()
        self.cfg["side"] = "right" if self.x() + self.width() / 2 > g.center().x() else "left"

    def screens(self) -> list:
        return sorted(QApplication.screens(), key=lambda s: (s.geometry().x(), s.geometry().y()))

    def go_monitor(self, which: str) -> None:
        """which: next | prev | 1..N (отляво надясно) | main"""
        self._unpad()
        scr = self.screens()
        if len(scr) < 2 and which not in ("1", "main"):
            return
        cur = self.screen() or QApplication.primaryScreen()
        i = scr.index(cur) if cur in scr else 0
        if which == "next":
            j = (i + 1) % len(scr)
        elif which == "prev":
            j = (i - 1) % len(scr)
        elif which == "main":
            j = scr.index(QApplication.primaryScreen()) if QApplication.primaryScreen() in scr else 0
        else:
            try:
                j = max(0, min(len(scr) - 1, int(which) - 1))
            except ValueError:
                return
        g = scr[j].availableGeometry()
        side = self.cfg.get("side", "right")
        x = g.right() - self.width() - 12 if side == "right" else g.left() + 12
        self.walk_target = None
        self.look.walking = False
        self.move(x, g.bottom() - self.height() + 2)
        self.home_x = x
        self.remember_pos()
        self.look.wave_until = self.look.t + 1.5
        self.look.happy_until = self.look.t + 1.5

    def go_side(self, side: str) -> None:
        if side == "other":
            side = "left" if self.cfg.get("side", "right") == "right" else "right"
        g = self._geom()
        target = g.right() - self.width() - 12 if side == "right" else g.left() + 12
        self.cfg["side"] = side
        self.home_x = target
        self.walk_to(target)

    MIC_DOT = {"on": "#7BE0A6", "wait": "#A9B1D6", "sleep": "#A9B1D6", "off": "#F08A8A"}

    def set_mic(self, state: str) -> None:
        """Точката до името: зелена – слуша сега; сива – чака да я кликнеш (или спи); червена – не слуша."""
        if state != self.mic_state:
            self.mic_state = state
            self.update()

    def set_character(self, name: str) -> bool:
        """Сменя героя (папка в art/) на живо: кадрите и размера му. Краката ѝ остават на същото място."""
        sp = Sprites(ART / name / "frames")
        if not sp.ok:
            return False
        self._unpad()
        feet, center = self.y() + self.height(), self.x() + self.width() // 2
        self.sprites = sp
        self.cfg["character"] = name
        self.accent = QColor(self.cfg.get("accent", "#E6E6F2"))     # всеки герой си има цвят на табелката
        self.ask.accent = QColor(self.accent)
        if self.on_character is not None:
            self.on_character(name)
        self.scale = float(self.cfg.get("scale", 1.0)) * sp.zoom
        self.setFixedSize(int(W * self.scale), int((H + self.label_h) * self.scale))
        self.move(center - self.width() // 2, feet - self.height())
        self.home_x = self.x()
        self.look.act_until = 0.0
        self.update()
        return True

    SIZE_MIN, SIZE_MAX = 0.5, 2.5            # плъзгачът „Размер“: от половин до два и половина пъти

    def set_size(self, value: float) -> None:
        """Размерът на героя (плъзгачът в менюто). Краката ѝ остават на същото място, а тя не излиза от екрана."""
        value = round(max(self.SIZE_MIN, min(self.SIZE_MAX, float(value))), 2)
        if abs(value - float(self.cfg.get("scale", 1.0))) < 0.005 and abs(self.scale - value * self.sprites.zoom) < 1e-6:
            return
        self._unpad()
        feet, center = self.y() + self.height(), self.x() + self.width() // 2
        self.cfg["scale"] = value
        self.scale = value * self.sprites.zoom
        self.setFixedSize(int(W * self.scale), int((H + self.label_h) * self.scale))
        g = self._geom()
        x = max(g.left(), min(g.right() - self.width() + 1, center - self.width() // 2))
        y = max(g.top(), feet - self.height())
        self.move(x, y)
        self.home_x = self.x()
        self.update()

    ACT_SECONDS = {"dance": 8.0, "wave": 1.4, "cheer": 1.5, "sit": 240.0}

    def do_act(self, name: str) -> None:
        """Движение по желание: танц, махане, подскок, сядане; „stand“ я изправя."""
        self.last_activity = time.monotonic()
        if name == "stand":
            self.look.act_until = self.look.t + (0.22 if self.look.acting == "sit" else 0.0)
        elif name in self.ACT_SECONDS:
            self.walk_target = None
            self.look.walking = False
            self.look.start(name, self.ACT_SECONDS[name])

    def walk_to(self, x: int) -> None:
        self._unpad()
        self.look.act_until = 0.0           # тръгне ли, спира да седи/танцува
        self.walk_target = x
        self.look.walking = True
        self.look.walk_dir = 1 if x > self.x() else -1

    # ---------------- анимация

    def tick(self) -> None:
        now = time.monotonic()
        dt = min(0.2, now - self._last)
        self._last = now
        self.look.step(dt)
        self.look.peek = self.peeking or ""
        if self.walk_target is not None:
            step = int(140 * dt) * self.look.walk_dir
            nx = self.x() + step
            if (self.look.walk_dir > 0 and nx >= self.walk_target) or (self.look.walk_dir < 0 and nx <= self.walk_target):
                nx = self.walk_target
                self.walk_target = None
                self.look.walking = False
            self.move(nx, self.y())
        elif self.peeking and self._press is None:
            self.move(self._peek_x + int(5 * math.sin(self.look.t * 0.9)) * (-1 if self.peeking == "right" else 1),
                      self.y())
        if self.peeking:
            self._peek_mask()
        self.physics(dt)
        idle_for = now - self.last_activity
        self.look.dozing = self.look.state == "idle" and idle_for > 15 * 60
        if self.bubble.isVisible():                  # балончето върви с нея (и когато я влачат)
            self.bubble.follow(self._bubble_anchor(), self.cfg.get("side", "right") == "right")
        if self.isVisible():
            self.update()

    SWING_MAX = 55.0         # най-големият наклон в градуси (повече би излязъл и от разширеното прозорче)
    DROP = 60                # колко пада, като я пуснеш (пиксели преди мащаба) – малко, не чак до пода
    HOLD = 0.2               # задържиш ли я толкова секунди, без да мърдаш, това е хващане, а не клик
    # махалото, докато я носиш (пиксели на екрана и секунди)
    CARRY_PAD = 160          # с толкова (преди мащаба) се разширява прозорчето от всяка страна – място за наклона
    GRAVITY = 2600.0         # „земното“ ускорение (px/s²) – същото, с което пада
    CARRY_DAMP = 1.1         # триене (1/s): люлеенето заглъхва за няколко секунди, както на истинско махало
    CARRY_SMOOTH = 0.05      # колко се изглажда скоростта на мишката (s) – иначе всяко трепване я разклаща
    CARRY_ACC_MAX = 3.0      # по-рязко ускорение от толкова пъти „гравитацията“ се отрязва
    KICK = 1.0               # самата тя леко рита с крака (рад/s²) – и на място не виси като парцал

    def held(self) -> bool:
        """Носиш я с мишката в момента."""
        return self._press is not None and self._moved

    def _pad_px(self) -> int:
        return int(round(self._pad * self.scale))

    def content_pos(self) -> QPoint:
        """Къде е самата тя (както без разширението за наклона)."""
        return QPoint(self.x() + self._pad_px(), self.y())

    def _set_pad(self, on: bool) -> None:
        """Разширява прозорчето встрани, докато я носиш (за да се вижда наклонът), и го връща после.
        Тя остава на същото място на екрана, а мястото, за което я държиш, си остава под мишката."""
        want = self.CARRY_PAD if on else 0
        if want == self._pad:
            return
        before = self._pad_px()
        self._pad = want
        d = self._pad_px() - before
        self.setFixedSize(int(W * self.scale) + 2 * self._pad_px(), int((H + self.label_h) * self.scale))
        self.move(self.x() - d, self.y())
        if self._press is not None:
            self._press += QPoint(d, 0)
        self._pivot += QPoint(d, 0)
        self._carry_prev = None                       # скокът на прозореца не е движение на мишката

    def _pend_len(self) -> float:
        """Разстоянието от хванатото място до средата на тялото (px на екрана) – дължината на махалото."""
        py = min(H * 0.45, max(0.0, self._pivot.y() / self.scale - self.label_h))
        return max(40.0, (H * 0.58 - py)) * self.scale

    def _carry(self, dt: float) -> None:
        """Махало, окачено на мишката. Ускорението на ръката накланя тялото: дръпнеш ли рязко надясно, тялото
        изостава наляво, после се връща и се люлее, докато заглъхне; дърпаш ли рязко нагоре, „натежава“
        (люлее се по-бързо), надолу – олеква. θ'' = (−aₓ·cos θ − (g − a_y)·sin θ) / L − триене·θ' + ритане."""
        dt = max(dt, 1e-3)
        p = self.content_pos()
        pos = (float(p.x()), float(p.y()))
        if self._carry_prev is None:                  # току-що е хваната (или прозорецът се е разширил)
            self._carry_prev = pos
        raw = ((pos[0] - self._carry_prev[0]) / dt, (pos[1] - self._carry_prev[1]) / dt)
        k = 1.0 - math.exp(-dt / self.CARRY_SMOOTH)
        vx, vy = self._carry_v
        nv = (vx + (raw[0] - vx) * k, vy + (raw[1] - vy) * k)
        lim = self.CARRY_ACC_MAX * self.GRAVITY
        ax = max(-lim, min(lim, (nv[0] - vx) / dt))
        ay = max(-lim, min(lim, (nv[1] - vy) / dt))
        self._carry_prev, self._carry_v, self.carry_acc = pos, nv, (ax, ay)
        L = self._pend_len()
        g = max(0.15 * self.GRAVITY, self.GRAVITY - ay)          # надолу по-бързо от падане → почти безтегловна
        top = math.radians(self.SWING_MAX)
        n = max(1, int(math.ceil(dt / 0.004)))                    # малки стъпки – стабилно и при 20 кадъра/с
        h = dt / n
        th, om = self._th, self._om
        for i in range(n):
            kick = self.KICK * math.sin((self.look.t - dt + (i + 1) * h) * 2.4)
            alpha = (-ax * math.cos(th) - g * math.sin(th)) / L - self.CARRY_DAMP * om + kick
            om += alpha * h
            th += om * h
            if abs(th) > top:                                     # стигнала е края на прозорчето → отскача меко
                th = math.copysign(top, th)
                om = -0.3 * om
        self._th, self._om = th, om
        self.swing, self.swing_v = -math.degrees(th), -math.degrees(om)   # тялото вдясно = завъртяна обратно

    def floor_y(self) -> int:
        """Къде стъпва на този екран (същото място, на което я слага place)."""
        return self._geom().bottom() - self.height() + 2

    def clamp_to_screen(self) -> None:
        """Пусната е (или е останала) извън екраните → бута я до най-близкия екран, изцяло вътре в работната му
        площ. Разширението за наклона не се брои – вътре трябва да е самата тя."""
        w, h = self.width() - 2 * self._pad_px(), self.height()
        c = self.content_pos()
        center = c + QPoint(w // 2, h // 2)
        scr = QApplication.screenAt(center)
        if scr is None:                          # центърът е в пустотата между (или извън) екраните
            def gap(s) -> int:
                g = s.availableGeometry()
                return (max(g.left() - center.x(), 0, center.x() - g.right()) ** 2
                        + max(g.top() - center.y(), 0, center.y() - g.bottom()) ** 2)
            screens = self.screens()
            if not screens:
                return
            scr = min(screens, key=gap)
        g = scr.availableGeometry()
        x = max(g.left(), min(g.right() - w + 1, c.x()))
        y = max(g.top(), min(g.bottom() - h + 2, c.y()))
        if (x, y) != (c.x(), c.y()):
            self.move(x - self._pad_px(), y)

    def grab_cursor(self, on: bool) -> None:
        """Докато я държиш, мишката е хваната ръка (навсякъде по екрана, дори да изпревариш прозореца ѝ)."""
        if on and not self._grab_cursor:
            QApplication.setOverrideCursor(Qt.ClosedHandCursor)
            self._grab_cursor = True
        elif not on and self._grab_cursor:
            QApplication.restoreOverrideCursor()
            self._grab_cursor = False

    def grabbed(self) -> None:
        """Тъкмо я вдигнаха с мишката. Ако е спяла или дремела – буди се и е малко сърдита."""
        self.grab_cursor(True)
        asleep = self.look.state == "sleeping" or self.look.dozing
        self.last_activity = time.monotonic()
        self.look.act_until = 0.0
        if asleep:
            self.look.dozing = False
            self.look.pout_until = self.look.t + 5.0
        if self.on_grab is not None:
            self.on_grab(asleep)

    def physics(self, dt: float) -> None:
        """Малко „гравитация“: докато я държиш, виси от хванатото място и се полюшва (повече, като я мърдаш);
        пуснеш ли я, пада малко надолу и се поклаща, докато се успокои."""
        if self._press is not None and not self._moved and time.monotonic() - self._press_t > self.HOLD:
            self.grabbed()                       # задържана на място: вдигната е (не е клик → говорът ѝ не спира)
            self._moved, self.falling, self.walk_target, self.look.walking = True, False, None, False
        held = self.held()
        if not held and self._grab_cursor:       # пускането се е изгубило (напр. друг прозорец взе мишката)
            self.grab_cursor(False)
        self.look.held, self.look.falling = held, self.falling and not held
        if held:
            self._set_pad(True)                  # място встрани за наклона
            self._carry(dt)                      # махало, окачено на мишката
        else:
            self._carry_prev, self._carry_v = None, (0.0, 0.0)
            self._th, self._om = -math.radians(self.swing), -math.radians(self.swing_v)
            if abs(self.swing) > 0.05 or abs(self.swing_v) > 0.5:     # пусната: стъпва и се изправя
                self.swing_v += (-self.swing * 55.0 - self.swing_v * 3.5) * dt
                self.swing = max(-self.SWING_MAX, min(self.SWING_MAX, self.swing + self.swing_v * dt))
            else:
                self.swing = self.swing_v = 0.0
                if self._pad and not self.falling:
                    self._set_pad(False)         # успокоила се е → прозорчето пак е колкото нея
        fast = held or bool(self._pad)
        if hasattr(self, "anim") and self.anim.interval() != (16 if fast else 50):
            self.anim.setInterval(16 if fast else 50)       # докато я носиш – 60 кадъра/с, иначе 20 (пести)
        if self.falling and not held:
            stop = min(self.floor_y(), self._drop_to)
            self.fall_v += 2600.0 * dt
            y = self.y() + max(1, int(self.fall_v * dt)) if self.y() < stop else stop
            if y >= stop:                            # спря (или е пусната под пода) → застава и се поклаща
                self.swing_v += min(60.0, self.fall_v * 0.06) * (1 if self.swing >= 0 else -1)
                self.falling, self.fall_v = False, 0.0
                self.move(self.x(), stop)
                self.remember_pos()
            else:
                self.move(self.x(), y)

    def paintEvent(self, _):
        p = QPainter(self)
        p.scale(self.scale, self.scale)
        p.translate(self._pad, 0)                # разширено ли е прозорчето (докато я носиш) – тя е по средата
        if self.label_h:
            if not self.peeking:                 # докато наднича, табелката с името не се показва (би била срязана)
                dot = QColor(self.MIC_DOT[self.mic_state]) if self.mic_state in self.MIC_DOT else None
                draw_label(p, self.cfg.get("name", ""), W, self.accent, dot)
            p.translate(0, self.label_h)
        if abs(self.swing) > 0.05:                # виси от хванатото място (най-много от горната половина)
            px = self._pivot.x() / self.scale - self._pad
            py = min(H * 0.45, max(0.0, self._pivot.y() / self.scale - self.label_h))
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.translate(px, py)
            p.rotate(self.swing)
            p.translate(-px, -py)
        if self.sprites.ok:
            pm, flip = self.sprites.pick(self.look)
            if self.look.walking and not any(k.startswith("walk") for k in self.sprites.frames):
                draw_sprite_walk(p, pm, flip, self.look, self.sprites.base_h)     # няма кадри за ходене → крачи така
            else:
                draw_sprite(p, pm, flip, self.look, self.sprites.base_h)
            if self.look.state == "sleeping" or self.look.dozing:
                draw_zzz(p, self.look)
            elif self.look.state == "listening":     # вълничките са знакът „слушам те“ – и с поза за слушане
                draw_listen_waves(p, self.look)
        else:
            draw_pixie(p, self.look)
        self.frames_drawn += 1

    def set_state(self, s: str) -> None:
        if s == "pout":                      # изражение, не състояние: намусена за малко
            self.look.pout_until = self.look.t + 3.0
            return
        if s != "idle":
            self.last_activity = time.monotonic()
        prev = self.look.state
        woke = (prev == "sleeping" or self.look.dozing) and s != "sleeping"
        self.look.state = s
        if woke:                             # събудиха я (клик, името ѝ, хващане) → малко е сърдита
            self.look.dozing = False
            self.look.pout_until = max(self.look.pout_until, self.look.t + 4.0)
        if prev == "thinking" and s == "talking":
            self.look.happy_until = self.look.t + 0.8
        if s in ("listening", "thinking", "talking") and self.auto_hidden is False and not self.user_hidden:
            self.show()

    def set_mouth(self, v: float) -> None:
        self.look.mouth = v
        if v > 0.05 and self.look.state != "talking":
            self.look.state = "talking"

    def say(self, text: str, who: str) -> None:
        self.last_activity = time.monotonic()
        if not self.isVisible():
            return
        right = self.cfg.get("side", "right") == "right"
        self.bubble.show_text(text, who, self._bubble_anchor(), right)

    def open_ask(self) -> None:
        """Полето за писане – над главата ѝ."""
        self.ask.edit.setPlaceholderText(i18n.tr("Напиши ми нещо и натисни Enter"))
        self.ask.open_at(self._bubble_anchor())

    def _bubble_anchor(self) -> QPoint:
        return QPoint(self.x() + (self.width() // 2), self.y() + int(10 * self.scale))

    def set_user_visible(self, on: bool) -> None:
        if on and self.peeking:
            self.set_peek(False)
        self.user_hidden = not on
        self._apply_visibility()

    # ---------------- надничане: „скрий се“ = отива до най-близкия ръб на екрана и гледа оттам, полускрита

    PEEK_VISIBLE = 0.42          # каква част от ширината ѝ остава на екрана

    def _screen_rect(self) -> QRect:
        scr = self.screen() or QApplication.primaryScreen()
        return scr.geometry()

    def set_peek(self, on: bool) -> None:
        self._unpad()
        if on:
            if self.peeking:
                return
            g = self._screen_rect()
            center = self.x() + self.width() / 2
            self.peeking = "left" if center - g.left() < g.right() - center else "right"
            self._peek_back = self.pos()
            vis = int(self.width() * self.PEEK_VISIBLE)
            self._peek_x = g.left() - (self.width() - vis) if self.peeking == "left" else g.right() + 1 - vis
            self.user_hidden = False
            self._apply_visibility()
            self.bubble.hide()
            self.walk_to(self._peek_x)
        else:
            if not self.peeking:
                return
            self.peeking = None
            self.clearMask()
            back = self._peek_back
            self._peek_back = None
            if back is not None:
                self.move(self.x(), back.y())
                self.walk_to(back.x())

    def _peek_mask(self) -> None:
        """Рисува се само частта върху нейния екран – „скритото“ не излиза на съседния монитор."""
        g = self._screen_rect()
        vis = QRect(g.left() - self.x(), 0, g.width(), self.height()).intersected(self.rect())
        if vis.isEmpty():
            vis = QRect(0, 0, 1, 1)
        self.setMask(QRegion(vis))

    def _apply_visibility(self) -> None:
        if self.user_hidden or self.auto_hidden:
            self.hide()
            self.bubble.hide()
        else:
            self.show()
            no_activate(self)

    def check_fullscreen(self) -> None:
        try:
            fs = bool(self.fullscreen_check(int(self.winId())))
        except Exception:
            fs = False
        if fs != self.auto_hidden:
            self.auto_hidden = fs
            self._apply_visibility()

    # ---------------- разходки

    def _schedule_wander(self) -> None:
        self.wander_timer.start(int(random.uniform(45, 150) * 1000))

    def wander(self) -> None:
        try:
            if not self.cfg.get("wander", True) or self.look.state != "idle" or not self.isVisible() \
                    or self.walk_target is not None or self.look.dozing or self.peeking or self.look.acting \
                    or self._pad:
                # седи (или танцува…) – не става сама да се разхожда; „Стани“ или хващане я изправя
                return
            r = random.random()
            if r < 0.4:
                g = self._geom()
                span = 220
                lo = max(g.left() + 4, self.home_x - span)
                hi = min(g.right() - self.width() - 4, self.home_x + span)
                if abs(self.x() - self.home_x) > 30:
                    self.walk_to(self.home_x)
                else:
                    self.walk_to(int(random.uniform(lo, hi)))
            elif r < 0.65:
                self.look.wave_until = self.look.t + 1.6
                self.look.happy_until = self.look.t + 1.6
            elif "sit_1" in self.sprites.frames and random.random() < 0.3:
                self.look.start("sit", random.uniform(60, 150))       # присяда за минута-две
            else:
                self.look.look_target = random.choice([-1.0, 1.0])
        finally:
            self._schedule_wander()

    # ---------------- мишка

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press_g = e.globalPosition().toPoint()          # прагът се мери спрямо мишката, не спрямо
            self._press = self._press_g - self.pos()              # прозореца (той може да върви)
            self._pivot, self._drag_x = QPoint(self._press), self.x()
            self._press_t, self._grab_pos = time.monotonic(), self.content_pos()
            self._moved = False
        elif e.button() == Qt.RightButton and self.on_menu and self._press is None:
            # докато я държиш с лявата, менюто не се отваря: то взема мишката и пускането на лявата се губи –
            # тя би останала „хваната“ (висяща, с разширено прозорче и бърз таймер) завинаги
            self.on_menu(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        if self._press is not None and e.buttons() & Qt.LeftButton:
            g = e.globalPosition().toPoint()
            if self._moved or (g - self._press_g).manhattanLength() > 3:
                if not self._moved:
                    self.grabbed()
                self._moved = True
                self.falling = False
                self.walk_target = None
                self.look.walking = False
                if self.peeking:                 # издърпаш ли я от ръба, вече не се крие
                    self.peeking = None
                    self._peek_back = None
                    self.clearMask()
                self.move(g - self._press)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            if not self._moved and self.on_click:
                self.look.happy_until = self.look.t + 0.6
                self.on_click()
            elif self._moved and self.content_pos() != self._grab_pos:      # наистина е преместена
                self.clamp_to_screen()              # пусната извън екрана → връща се вътре
                self.home_x = self.content_pos().x()
                self.remember_pos()
                if self.cfg.get("gravity", True):   # пада малко надолу (или се качва до пода, ако е под него)
                    self._drop_to = self.y() + int(self.DROP * self.scale)
                    self.falling, self.fall_v = True, 0.0
            self._press = None
            self.grab_cursor(False)

    def showEvent(self, e):
        super().showEvent(e)
        no_activate(self)


def face_icon(character: str | None) -> QIcon | None:
    """Главата на героя (горната квадратна част от кадъра „idle“) – за иконката долу до часовника."""
    if not character:
        return None
    pm = QPixmap(str(ART / character / "frames" / "idle.png"))
    if pm.isNull():
        return None
    side = min(pm.width(), pm.height())
    return QIcon(pm.copy(0, 0, side, side))


def tray_icon(character: str | None = None) -> QIcon:
    own = face_icon(character)
    if own is not None:
        return own
    f = next(iter([ART / "frames" / "icon.png"] * (ART / "frames" / "icon.png").exists()
                  + sorted(ART.glob("*/frames/icon.png"))), None)     # кадрите са в art/<герой>/frames/
    if f is not None:
        return QIcon(str(f))
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(OUTLINE, 3))
    p.setBrush(SKY)
    p.drawEllipse(QPointF(32, 32), 29, 29)
    _cloud(p, 32, 34, 15, WHITE, QPen(OUTLINE, 1.5))
    p.end()
    return QIcon(pm)


# ======================================================================= менюто (десен бутон и иконката долу)

MENU_PAD = 10            # празно място около панела – там се рисува сянката
MENU_IN = 6              # отстояние на редовете от ръба на панела
MENU_HEAD = 56           # височина на горната част с лицето, името и състоянието
MENU_GOLD = QColor("#D9BD82")                       # златото от короната ѝ – кръгчето около лицето
MENU_DOT = {"on": QColor("#7BE0A6"), "sleep": QColor("#A9B1D6"), "off": QColor("#F2B36B")}
MENU_ICONS = ("write", "moves", "left", "right", "hide", "show", "size", "scale", "name", "language", "quit",
              "dance", "sit", "stand", "wave", "cheer")          # последните пет – подменюто „Анимации“
MENU_STYLE = ("QMenu { padding: 0px; border: 0px; }"
              "QMenu::item { padding: 7px 22px 7px 42px; margin: 1px 0px; }"
              "QMenu::separator { height: 11px; }")
# подменю с пози на героя: по-високи редове, за да се различава коя е позата
MENU_STYLE_POSES = ("QMenu { padding: 0px; border: 0px; }"
                    "QMenu::item { padding: 15px 22px 15px 58px; margin: 1px 0px; }"
                    "QMenu::separator { height: 11px; }")
MENU_TEXT_X = 42           # откъде започва текстът на реда (вляво е иконката)
MENU_TEXT_X_POSES = 58
_faces: dict[int, QPixmap] = {}


def _tint(c: QColor, alpha: int) -> QColor:
    return QColor(c.red(), c.green(), c.blue(), alpha)


def face_crop(pm: QPixmap | None) -> QPixmap | None:
    """Квадратче с лицето от кадъра „idle“ – за кръгчето в менюто (главата е горе, малко под ръба)."""
    if pm is None or pm.isNull():
        return None
    key = pm.cacheKey()
    if key not in _faces:
        w, h = pm.width(), pm.height()
        side = max(1, int(min(w, h * 0.40)))
        top = min(int(h * 0.12), h - side)
        cx = w // 2
        try:
            xs = _alpha(pm, 1)[top:top + side].any(axis=0).nonzero()[0]
            if len(xs):
                cx = int(xs[0] + xs[-1]) // 2
        except Exception:
            pass
        _faces[key] = pm.copy(max(0, min(w - side, cx - side // 2)), top, side, side)
    return _faces[key]


class MenuPic:
    """Картинка вместо иконка в ред от менюто: „face“ – лицето на героя в кръгче (подменю „Герой“),
    „pose“ – целият герой в тази поза (подменю „Анимации“)."""

    def __init__(self, pm: QPixmap, style: str = "pose"):
        self.pm, self.style = pm, style


class SliderSpec:
    """Ред с плъзгач в менюто: (надпис, SliderSpec(…), иконка). on_change се вика на живо, докато влачиш;
    on_done – като пуснеш (или при стъпка с клавиш/клик), напр. за да се запише настройката."""

    def __init__(self, value: float, lo: float, hi: float, on_change, on_done=None, step: float = 0.05):
        self.value, self.lo, self.hi, self.step = float(value), float(lo), float(hi), float(step)
        self.on_change, self.on_done = on_change, on_done


class SliderRow(QWidget):
    """Плъзгачът в менюто: иконка и надпис като другите редове, вдясно – процентът, отдолу – самият плъзгач."""

    def __init__(self, label: str, spec: SliderSpec, icon: str, accent: QColor, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.label, self.spec, self.icon, self.accent = label, spec, icon, QColor(accent)
        self.setFixedHeight(54)
        self.setMinimumWidth(214)
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setRange(int(round(spec.lo * 100)), int(round(spec.hi * 100)))
        self.slider.setSingleStep(int(round(spec.step * 100)))
        self.slider.setPageStep(int(round(spec.step * 200)))
        self.slider.setValue(int(round(spec.value * 100)))
        self.slider.setCursor(Qt.PointingHandCursor)
        a = self.accent
        self.slider.setStyleSheet(
            "QSlider { background: transparent; }"
            "QSlider::groove:horizontal { height: 4px; border-radius: 2px; background: rgba(255,255,255,40); }"
            f"QSlider::sub-page:horizontal {{ height: 4px; border-radius: 2px; background: rgba({a.red()},{a.green()},{a.blue()},200); }}"
            "QSlider::handle:horizontal { width: 14px; height: 14px; margin: -6px 0; border-radius: 7px;"
            f" background: {MENU_GOLD.name()}; border: 1px solid rgba(0,0,0,90); }}")
        self.slider.valueChanged.connect(self._changed)
        self.slider.sliderReleased.connect(self._done)

    def value(self) -> float:
        return self.slider.value() / 100.0

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.slider.setGeometry(QRect(MENU_TEXT_X - 2, 28, max(60, self.width() - MENU_TEXT_X - 14), 20))

    def _changed(self, _v: int) -> None:
        self.spec.value = self.value()
        self.spec.on_change(self.spec.value)
        if not self.slider.isSliderDown() and self.spec.on_done:     # клавиш или клик по пътечката
            self.spec.on_done(self.spec.value)
        self.update()

    def _done(self) -> None:
        if self.spec.on_done:
            self.spec.on_done(self.value())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        draw_menu_icon(p, self.icon, QRectF(13, 6, 16, 16), _tint(self.accent, 185))
        p.setFont(self.font())
        p.setPen(QColor(234, 235, 244))
        p.drawText(QRectF(MENU_TEXT_X, 0, self.width() - MENU_TEXT_X - 14, 28), Qt.AlignLeft | Qt.AlignVCenter,
                   self.label)
        p.setPen(_tint(self.accent, 230))
        p.drawText(QRectF(MENU_TEXT_X, 0, self.width() - MENU_TEXT_X - 14, 28), Qt.AlignRight | Qt.AlignVCenter,
                   f"{self.slider.value()}%")
        p.end()


_poses: dict[int, QPixmap] = {}


def pose_crop(pm: QPixmap | None) -> QPixmap | None:
    """Кадърът без празното около героя (за да е колкото може по-голям в малкото квадратче)."""
    if pm is None or pm.isNull():
        return None
    key = pm.cacheKey()
    if key not in _poses:
        try:
            a = _alpha(pm, 1)
            ys, xs = a.any(axis=1).nonzero()[0], a.any(axis=0).nonzero()[0]
            _poses[key] = pm.copy(int(xs[0]), int(ys[0]), int(xs[-1] - xs[0] + 1), int(ys[-1] - ys[0] + 1)) \
                if len(xs) and len(ys) else pm
        except Exception:
            _poses[key] = pm
    return _poses[key]


def draw_menu_pic(p: QPainter, pic: MenuPic, box: QRectF, ring: QColor, enabled: bool = True) -> None:
    """Лице в кръгче или поза, вписана в квадратчето; сив ред → бледа картинка."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    if not enabled:
        p.setOpacity(0.35)
    if pic.style == "face":
        face = face_crop(pic.pm)
        c, d = box.center(), min(box.width(), box.height())
        circle = QPainterPath()
        circle.addEllipse(c, d / 2, d / 2)
        p.setPen(Qt.NoPen)
        p.setBrush(_tint(ring, 46))
        p.drawPath(circle)
        if face is not None:
            p.setClipPath(circle)
            p.drawPixmap(QRectF(c.x() - d / 2, c.y() - d / 2, d, d), face, QRectF(face.rect()))
            p.setClipping(False)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ring, 1.2))
        p.drawEllipse(c, d / 2, d / 2)
    else:
        pm = pose_crop(pic.pm)
        if pm is not None:
            k = min(box.width() / pm.width(), box.height() / pm.height())
            w, h = pm.width() * k, pm.height() * k
            p.drawPixmap(QRectF(box.center().x() - w / 2, box.bottom() - h, w, h), pm, QRectF(pm.rect()))
    p.restore()


def draw_menu_icon(p: QPainter, kind: str, box: QRectF, color: QColor) -> None:
    """Тънки линейни иконки за менюто, рисувани с код (остри при всеки мащаб). Непозната иконка → точка."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(box.center())
    s = min(box.width(), box.height()) / 16.0
    p.scale(s, s)                                   # рисува се в квадрат 16 × 16 с център (0, 0)
    p.setPen(QPen(color, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    if kind in ("mic", "mic_off"):
        p.drawRoundedRect(QRectF(-2.5, -7, 5, 9), 2.5, 2.5)
        p.drawArc(QRectF(-5, -4, 10, 9), 180 * 16, 180 * 16)
        p.drawLine(QPointF(0, 5), QPointF(0, 7))
        if kind == "mic_off":
            p.drawLine(QPointF(-6, -6), QPointF(6, 6))
    elif kind == "listen":                          # звукови вълни
        for i, half in enumerate((2.0, 5.0, 3.0, 6.5, 2.5)):
            p.drawLine(QPointF(-6 + i * 3, -half), QPointF(-6 + i * 3, half))
    elif kind == "sleep":                           # полумесец
        full, bite = QPainterPath(), QPainterPath()
        full.addEllipse(QPointF(-0.5, 0.5), 6, 6)
        bite.addEllipse(QPointF(3, -2.6), 5.4, 5.4)
        p.drawPath(full.subtracted(bite))
    elif kind == "wake":                            # слънце
        p.drawEllipse(QPointF(0, 0), 2.8, 2.8)
        for i in range(8):
            c, n = math.cos(i * math.pi / 4), math.sin(i * math.pi / 4)
            p.drawLine(QPointF(c * 5.2, n * 5.2), QPointF(c * 7, n * 7))
    elif kind in ("left", "right"):
        d = -1 if kind == "left" else 1
        p.drawLine(QPointF(-6 * d, 0), QPointF(6 * d, 0))
        p.drawLine(QPointF(6 * d, 0), QPointF(2 * d, -4))
        p.drawLine(QPointF(6 * d, 0), QPointF(2 * d, 4))
    elif kind in ("show", "hide"):                  # око (зачеркнато, когато се крие)
        eye = QPainterPath()
        eye.moveTo(-7, 0)
        eye.quadTo(0, -8, 7, 0)
        eye.quadTo(0, 8, -7, 0)
        p.drawPath(eye)
        p.drawEllipse(QPointF(0, 0), 2, 2)
        if kind == "hide":
            p.drawLine(QPointF(-6, 6), QPointF(6, -6))
    elif kind == "moves":                           # искрица: анимациите
        for a, b in (((0, -7), (0, 7)), ((-7, 0), (7, 0)), ((-3.5, -3.5), (3.5, 3.5)), ((-3.5, 3.5), (3.5, -3.5))):
            p.drawLine(QPointF(*a), QPointF(*b))
    elif kind == "write":                           # молив: напиши ми
        for a, b in (((-6, 6), (-4.5, 1.5)), ((-6, 6), (-1.5, 4.5)), ((-4.5, 1.5), (3, -6)), ((-1.5, 4.5), (6, -3)),
                     ((3, -6), (6, -3))):
            p.drawLine(QPointF(*a), QPointF(*b))
    elif kind == "size":                            # малка и голяма фигурка: чиби ↔ голяма версия
        p.drawRoundedRect(QRectF(-7, 1, 5, 6.5), 1.6, 1.6)
        p.drawRoundedRect(QRectF(0.5, -7, 6.5, 14.5), 2, 2)
    elif kind == "me":                              # човече: слуша само теб
        p.drawEllipse(QPointF(0, -3.5), 3, 3)
        p.drawArc(QRectF(-6, 1.5, 12, 11), 0, 180 * 16)
    elif kind == "quit":                            # копче за изключване
        p.drawArc(QRectF(-6, -5, 12, 12), 125 * 16, 290 * 16)
        p.drawLine(QPointF(0, -7), QPointF(0, -1))
    elif kind == "name":                            # етикетче с дупка: името ѝ
        tag = QPainterPath()
        tag.moveTo(-7, -3.5)
        tag.lineTo(3, -3.5)
        tag.lineTo(7.5, 0)
        tag.lineTo(3, 3.5)
        tag.lineTo(-7, 3.5)
        tag.closeSubpath()
        p.drawPath(tag)
        p.drawEllipse(QPointF(3, 0), 1.1, 1.1)
        p.drawLine(QPointF(-5, 0), QPointF(0, 0))
    elif kind == "language":                        # глобус: език
        p.drawEllipse(QPointF(0, 0), 6.5, 6.5)
        p.drawEllipse(QPointF(0, 0), 2.8, 6.5)
        p.drawLine(QPointF(-6.5, 0), QPointF(6.5, 0))
        p.drawLine(QPointF(-5.6, -3.2), QPointF(5.6, -3.2))
        p.drawLine(QPointF(-5.6, 3.2), QPointF(5.6, 3.2))
    elif kind == "scale":                           # двойна стрелка по диагонала: размер
        p.drawLine(QPointF(-6, 6), QPointF(6, -6))
        p.drawLine(QPointF(6, -6), QPointF(1.5, -6))
        p.drawLine(QPointF(6, -6), QPointF(6, -1.5))
        p.drawLine(QPointF(-6, 6), QPointF(-1.5, 6))
        p.drawLine(QPointF(-6, 6), QPointF(-6, 1.5))
    elif kind == "dance":                           # нота: танцувай
        p.drawLine(QPointF(-0.6, 4), QPointF(-0.6, -6.5))
        flag = QPainterPath()
        flag.moveTo(-0.6, -6.5)
        flag.cubicTo(1.5, -5.5, 5.5, -5, 4.5, -0.5)
        p.drawPath(flag)
        p.setBrush(color)
        p.drawEllipse(QPointF(-3.2, 4.6), 2.7, 2.1)
    elif kind == "sit":                             # седнало човече
        p.drawEllipse(QPointF(-2.5, -5), 2, 2)
        p.drawLine(QPointF(-2.5, -2.8), QPointF(-2.5, 2))            # гръб
        p.drawLine(QPointF(-2.5, 2), QPointF(3, 2))                  # бедро
        p.drawLine(QPointF(3, 2), QPointF(3, 7))                     # подбедрица
        p.drawLine(QPointF(-2.5, -1), QPointF(2, 0.5))               # ръка на коляното
    elif kind == "stand":                           # право човече
        p.drawEllipse(QPointF(0, -5.2), 2, 2)
        p.drawLine(QPointF(0, -3), QPointF(0, 2.5))
        p.drawLine(QPointF(-3.5, -1), QPointF(3.5, -1))
        p.drawLine(QPointF(0, 2.5), QPointF(-2.5, 7))
        p.drawLine(QPointF(0, 2.5), QPointF(2.5, 7))
    elif kind == "wave":                            # махаща длан с черти за движението
        p.drawRoundedRect(QRectF(-2.5, -0.5, 7, 7.5), 2.6, 2.6)
        for x, top in ((-1.5, -5.5), (0.8, -7), (3.1, -5.8)):
            p.drawLine(QPointF(x, -0.5), QPointF(x, top))
        p.drawLine(QPointF(-2.5, 3), QPointF(-5, 0.5))              # палец
        p.drawArc(QRectF(-8, -7.5, 6, 6), 100 * 16, 80 * 16)
        p.drawArc(QRectF(-7.5, -5.5, 3, 3), 100 * 16, 80 * 16)
    elif kind == "cheer":                           # подскача с вдигнати ръце
        p.drawEllipse(QPointF(0, -4.6), 2, 2)
        p.drawLine(QPointF(-1.2, -1.5), QPointF(-5.5, -6.5))
        p.drawLine(QPointF(1.2, -1.5), QPointF(5.5, -6.5))
        p.drawLine(QPointF(0, -2.5), QPointF(0, 2))
        p.drawLine(QPointF(0, 2), QPointF(-2.5, 5))
        p.drawLine(QPointF(0, 2), QPointF(2.5, 5))
        p.drawLine(QPointF(-3.5, 7.5), QPointF(3.5, 7.5))           # земята отдолу – значи е във въздуха
    else:
        p.setBrush(color)
        p.drawEllipse(QPointF(0, 0), 1.6, 1.6)
    p.restore()


class Menu(QMenu):
    """Менюто на Пикси: тъмно „стъкло“ със заоблени ъгли като табелката с името ѝ, с иконки, а отгоре –
    лицето, името и какво прави в момента. Рисува се изцяло с код, без сивия правоъгълник на Windows."""

    def __init__(self, parent=None, header=None, face: QPixmap | None = None, accent: QColor | None = None):
        super().__init__(parent)
        self.header = header                  # None, (име, състояние, „on“/„sleep“/„off“) или функция, която го връща
        self.notes: list[str] = []            # какво липсва (за сивите редове) – пише се най-долу
        self.notes_h = 0
        self.face = face
        self.accent = QColor(accent) if accent is not None else QColor("#E6E6F2")
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFont(QFont("Segoe UI", 10))
        self.setStyleSheet(MENU_STYLE)        # само размерите на редовете; рисуването е в paintEvent
        self.text_x = MENU_TEXT_X
        edge = MENU_PAD + MENU_IN
        self.setContentsMargins(edge, edge + (MENU_HEAD if header is not None else 0), edge, edge)
        self.setMinimumWidth(236 if header is not None else 150)
        QApplication.setEffectEnabled(Qt.UI_AnimateMenu, False)       # появява се с нашето плавно избледняване
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(120)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)

    def notes_text(self) -> str:
        return chr(10).join(self.notes)

    def set_notes(self, notes) -> None:
        """Бележки най-долу в менюто: какво липсва и какво да се направи (за сивите редове, които не работят).
        Вика се, след като редовете са добавени – височината зависи от ширината на менюто."""
        self.notes = [str(n) for n in (notes or []) if n]
        edge = MENU_PAD + MENU_IN
        top = edge + (MENU_HEAD if self.header is not None else 0)
        self.setContentsMargins(edge, top, edge, edge)
        self.notes_h = 0
        if self.notes:
            f = QFont(self.font())
            f.setPointSizeF(8.5)
            wide = max(120, self.sizeHint().width() - 2 * edge - 16)
            self.notes_h = QFontMetrics(f).boundingRect(0, 0, int(wide), 2000, Qt.TextWordWrap,
                                                        self.notes_text()).height() + 14
            self.setContentsMargins(edge, top, edge, edge + self.notes_h)

    def head(self) -> tuple[str, str, str] | None:
        """(име, състояние, вид) за горната част – взима се наново при всяко рисуване."""
        try:
            h = self.header() if callable(self.header) else self.header
            name, status, kind = h
            return str(name), str(status), str(kind)
        except Exception:
            return None

    def _plain(self) -> None:
        if self.graphicsEffect() is not None:   # системният стил слага своя сянка – рисуваме си нашата
            self.setGraphicsEffect(None)

    def event(self, e):
        done = super().event(e)
        if e.type() == QEvent.Polish:
            self._plain()
        return done

    def showEvent(self, e):
        super().showEvent(e)
        self._plain()
        up = self.parentWidget()
        if isinstance(up, Menu) and up.isVisible():      # подменю: застъпва рамката на главното, да няма дупка
            lap = 2 * MENU_PAD - 6
            if self.x() >= up.x() + up.width() - 6:
                self.move(self.x() - lap, self.y())
            elif self.x() + self.width() <= up.x() + 6:
                self.move(self.x() + lap, self.y())
        self._fade.stop()
        self.setWindowOpacity(0.0)
        self._fade.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        panel = QRectF(self.rect()).adjusted(MENU_PAD, MENU_PAD, -MENU_PAD, -MENU_PAD)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 9))
        for i in range(MENU_PAD - 2, 0, -1):      # мека сянка: слоеве, които се трупат към панела
            p.drawRoundedRect(panel.adjusted(-i, 2 - i, i, 2 + i), 14 + i, 14 + i)
        glass = QLinearGradient(panel.topLeft(), panel.bottomLeft())
        glass.setColorAt(0, QColor(36, 39, 58, 247))
        glass.setColorAt(1, QColor(18, 20, 30, 247))
        p.setBrush(QBrush(glass))
        p.setPen(QPen(_tint(self.accent, 72), 1.2))
        p.drawRoundedRect(panel.adjusted(0.6, 0.6, -0.6, -0.6), 14, 14)
        line = QPen(_tint(self.accent, 38), 1)
        head = self.head() if self.header is not None else None
        if self.header is not None:
            self._paint_head(p, QRectF(panel.left(), panel.top(), panel.width(), MENU_HEAD), head, line)
        if self.notes:                               # най-долу: какво липсва и какво да направиш
            box = QRectF(panel.left() + MENU_IN + 8, panel.bottom() - MENU_IN - self.notes_h + 8,
                         panel.width() - 2 * (MENU_IN + 8), self.notes_h - 6)
            p.setPen(line)
            p.drawLine(QPointF(box.left(), int(box.top() - 5) + 0.5), QPointF(box.right(), int(box.top() - 5) + 0.5))
            f = QFont(self.font())
            f.setPointSizeF(8.5)
            p.setFont(f)
            p.setPen(MENU_DOT["off"])
            p.drawText(box, Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop, self.notes_text())
        active = self.activeAction()
        for a in self.actions():
            r = QRectF(self.actionGeometry(a))
            if r.isEmpty():
                continue
            if a.isSeparator():
                y = int(r.center().y()) + 0.5
                p.setPen(line)
                p.drawLine(QPointF(r.left() + 8, y), QPointF(r.right() - 8, y))
                continue
            if isinstance(a, QWidgetAction):         # плъзгачът се рисува сам
                continue
            data = a.data()
            kind = data if isinstance(data, str) else ""
            pic = data if isinstance(data, MenuPic) else None
            hot, danger = a.isEnabled() and a == active, kind == "quit"
            if hot:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 120, 140, 50) if danger else _tint(self.accent, 40))
                p.drawRoundedRect(r.adjusted(0, 1, 0, -1), 8, 8)
            if not a.isEnabled():
                text = icon = _tint(self.accent, 90)
            elif danger:
                text = icon = QColor("#FFA3B1")
            else:
                text = QColor(255, 255, 255) if hot else QColor(234, 235, 244)
                icon = _tint(self.accent, 255 if hot else 185)
            if pic is not None:                      # картинка на героя: по-голяма от линейните иконки
                s = 26.0 if pic.style == "face" else r.height() - 4                # позата – колкото е редът
                cx = r.left() + (self.text_x - 8) / 2 + 2                          # по средата пред текста
                draw_menu_pic(p, pic, QRectF(cx - s / 2, r.center().y() - s / 2, s, s),
                              _tint(self.accent, 255 if hot else 185), a.isEnabled())
            elif kind:
                draw_menu_icon(p, kind, QRectF(r.left() + 13, r.center().y() - 8, 16, 16), icon)
            p.setFont(self.font())
            p.setPen(text)
            p.drawText(r.adjusted(self.text_x, 0, -10, 0), Qt.AlignLeft | Qt.AlignVCenter, a.text())
            mark = QPointF(r.right() - 13, r.center().y())
            if a.menu() is not None:                 # ред с подменю: стрелка надясно
                p.setPen(QPen(icon, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawLine(mark + QPointF(-3, -4), mark + QPointF(1, 0))
                p.drawLine(mark + QPointF(1, 0), mark + QPointF(-3, 4))
            elif a.isCheckable() and a.isChecked():  # избраното положение от група
                p.setPen(Qt.NoPen)
                p.setBrush(MENU_GOLD)
                p.drawEllipse(mark, 3.2, 3.2)

    def _paint_head(self, p: QPainter, r: QRectF, head, line: QPen) -> None:
        name, status, kind = head or ("", "", "")
        status = i18n.tr(status)
        d = 36.0
        cx, cy = r.left() + 16 + d / 2, r.top() + r.height() / 2 + 1
        circle = QPainterPath()
        circle.addEllipse(QPointF(cx, cy), d / 2, d / 2)
        p.setPen(Qt.NoPen)
        p.setBrush(_tint(self.accent, 46))
        p.drawPath(circle)
        face = face_crop(self.face)
        if face is not None:
            p.save()
            p.setClipPath(circle)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(QRectF(cx - d / 2, cy - d / 2, d, d), face, QRectF(face.rect()))
            p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(MENU_GOLD, 1.4))
        p.drawEllipse(QPointF(cx, cy), d / 2, d / 2)
        dot = MENU_DOT.get(kind, MENU_DOT["sleep"])
        p.setPen(QPen(QColor(24, 26, 38), 2))                     # точката за състоянието – долу вдясно на лицето
        p.setBrush(dot)
        p.drawEllipse(QPointF(cx + d * 0.36, cy + d * 0.36), 4.6, 4.6)
        tx = cx + d / 2 + 12
        room = max(10.0, r.right() - 12 - tx)
        f = QFont(self.font())
        f.setPointSize(11)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRectF(tx, cy - 19, room, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(f).elidedText(name, Qt.ElideRight, int(room)))
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        p.setFont(f)
        p.setPen(_tint(dot, 235))
        p.drawText(QRectF(tx, cy + 1, room, 17), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(f).elidedText(status, Qt.ElideRight, int(room)))
        p.setPen(line)
        y = int(r.bottom() - 2) + 0.5
        p.drawLine(QPointF(r.left() + MENU_IN + 8, y), QPointF(r.right() - MENU_IN - 8, y))


class AskBox(QWidget):
    """Поле за писане до Пикси – когато няма микрофон или не ти се говори. Enter праща, Esc затваря.
    За разлика от нея самата, това прозорче взема фокуса (иначе няма как да пишеш в него)."""

    sent = Signal(str)
    WIDE, TALL = 340, 46

    def __init__(self, accent: QColor | None = None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.accent = QColor(accent) if accent is not None else QColor("#E6E6F2")
        self.resize(self.WIDE + 2 * MENU_PAD, self.TALL + 2 * MENU_PAD)
        self.edit = QLineEdit(self)
        self.edit.setFont(QFont("Segoe UI", 11))
        self.edit.setMaxLength(400)
        self.edit.setPlaceholderText("Напиши ми нещо и натисни Enter")
        self.edit.setStyleSheet("QLineEdit { background: transparent; border: none; color: #F4F4FA;"
                                " selection-background-color: #5A5F80; }")
        look = self.edit.palette()
        look.setColor(QPalette.PlaceholderText, _tint(self.accent, 120))
        self.edit.setPalette(look)
        self.edit.setGeometry(MENU_PAD + 42, MENU_PAD + 8, self.WIDE - 42 - 14, self.TALL - 16)
        self.edit.returnPressed.connect(self.submit)

    def open_at(self, anchor: QPoint) -> None:
        """Показва се над главата ѝ (anchor), вътре в екрана, празно и готово за писане."""
        scr = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        g = scr.availableGeometry()
        x = max(g.left() + 4, min(anchor.x() - self.width() // 2, g.right() - self.width() - 4))
        y = max(g.top() + 4, min(anchor.y() - self.height(), g.bottom() - self.height() - 4))
        self.move(x, y)
        self.edit.clear()
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus()

    def submit(self) -> None:
        text = self.edit.text().strip()
        self.hide()
        if text:
            self.sent.emit(text)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)

    def event(self, e):
        if e.type() == QEvent.WindowDeactivate:        # цъкнеш ли другаде, се прибира
            self.hide()
        return super().event(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        panel = QRectF(self.rect()).adjusted(MENU_PAD, MENU_PAD, -MENU_PAD, -MENU_PAD)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 9))
        for i in range(MENU_PAD - 2, 0, -1):
            p.drawRoundedRect(panel.adjusted(-i, 2 - i, i, 2 + i), 14 + i, 14 + i)
        glass = QLinearGradient(panel.topLeft(), panel.bottomLeft())
        glass.setColorAt(0, QColor(36, 39, 58, 247))
        glass.setColorAt(1, QColor(18, 20, 30, 247))
        p.setBrush(QBrush(glass))
        p.setPen(QPen(_tint(self.accent, 90), 1.2))
        p.drawRoundedRect(panel.adjusted(0.6, 0.6, -0.6, -0.6), 14, 14)
        draw_menu_icon(p, "write", QRectF(panel.left() + 15, panel.center().y() - 8, 16, 16), MENU_GOLD)


def build_menu(parent, actions: list[tuple], header=None, face: QPixmap | None = None,
               accent: QColor | None = None, notes=None) -> QMenu:
    """actions: (надпис, функция) или (надпис, функция, иконка от MENU_ICONS или MenuPic); „-“ е разделител.
    header: (име, състояние, „on“/„sleep“/„off“) или функция, която го връща – показва се най-горе.
    Още по желание: (надпис, функция, иконка, причина, избрано).
    - причина: редът е сив и не работи, а причината („Липсват картинките за…“) се изписва най-долу;
    - избрано (True/False): ред от група положения – пред избраното има златна точка.
    Ако вместо функция има списък с редове, редът отваря подменю с тях, щом задържиш мишката върху него.
    notes: още бележки за най-долу."""
    m = Menu(parent, header, face, accent)
    why = [str(n) for n in (notes or []) if n]
    for label, fn, *more in actions:
        if label == "-":
            m.addSeparator()
            continue
        label = i18n.tr(label)                       # надписите – на избрания език
        if isinstance(fn, (list, tuple)):            # подменю
            sub = build_menu(m, list(fn), accent=accent)
            sub.setTitle(label)
            a = m.addMenu(sub)
        elif isinstance(fn, SliderSpec):             # плъзгач (напр. „Размер“) – рисува се сам
            a = QWidgetAction(m)
            a.setDefaultWidget(SliderRow(label, fn, str(more[0]) if more and more[0] else "",
                                         QColor(accent) if accent is not None else QColor("#E6E6F2")))
            m.addAction(a)
            continue
        else:
            a = QAction(label, m)
            # triggered подава „checked“ (False) – иначе то заема мястото на аргумента по подразбиране
            # (lambda a="sit": …) и редът не прави нищо; затова функциите от менюто се викат без аргументи
            a.triggered.connect(lambda _checked=False, f=fn: f())
            m.addAction(a)
        if more and more[0]:
            a.setData(more[0])
        if len(more) > 1 and more[1]:                # няма го нужното (напр. картинките) → сив и неактивен
            a.setEnabled(False)
            why.append(str(more[1]))
        if len(more) > 2 and more[2] is not None:
            a.setCheckable(True)
            a.setChecked(bool(more[2]))
    if any(len(row) > 2 and isinstance(row[2], MenuPic) and row[2].style == "pose" for row in actions):
        m.setStyleSheet(MENU_STYLE_POSES)            # по-високи редове – позите се различават
        m.text_x = MENU_TEXT_X_POSES
    m.set_notes([i18n.tr(w) for w in why])
    return m


class Tray(QSystemTrayIcon):
    def __init__(self, menu_builder, on_toggle, name: str = "Pixie", character: str | None = None):
        super().__init__(tray_icon(character))
        self.setToolTip(name)
        self.menu_builder = menu_builder
        self.activated.connect(lambda r: on_toggle() if r == QSystemTrayIcon.DoubleClick else None)
        menu = menu_builder()
        self._fresh = menu
        self.setContextMenu(menu)
        menu.aboutToShow.connect(self.refresh_menu)

    def show_character(self, name: str, character: str) -> None:
        """Смени героя → и иконката, и надписът при посочване."""
        self.setIcon(tray_icon(character))
        self.setToolTip(name)

    def refresh_menu(self) -> None:
        """Надписите („Спри/Пусни микрофона“) се взимат наново при всяко отваряне на менюто."""
        menu = self.contextMenu()
        try:
            new = self.menu_builder()
        except Exception:
            return
        menu.clear()
        for a in new.actions():
            menu.addAction(a)
        if hasattr(menu, "set_notes"):
            menu.set_notes(getattr(new, "notes", []))
        self._fresh = new                       # действията са на новото меню – то трябва да живее
