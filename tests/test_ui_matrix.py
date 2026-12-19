"""Матрица за екрана (pixie/ui.py) – изцяло offscreen, без нито един истински прозорец.

Какво покрива:
1. Look – анимацията във времето: мигане (честота, двойно мигане), поглед, дишане и подскачане, таймери на изражения;
2. Sprites – зареждане на кадри от папка, праговете talk_swap / blink_ok и пълната таблица на pick;
3. рисуването – draw_pixie, draw_sprite, draw_label, draw_zzz, draw_listen_waves при мащаби от 0.5 до 2;
4. Bubble – размер, място, подравняване, ръбове на екрана, опашка, вижда ли се целият текст;
5. Overlay – флагове, място, ходене, запомнено място, монитори, цял екран, разходки, състояния, мишка, време;
6. Bridge, иконата и менюто до часовника, no_activate.

Времето (pixie.ui.time) и заровете (pixie.ui.random) са подменени, за да е всичко повторяемо. Допълнителните
монитори са измислени (в offscreen има един екран). no_activate е заменена със записвачка – истинската се пробва
само с фалшив user32, за да не пипа чужди прозорци.

Случаите с xfail(strict=True) и причина „BUG: …“ са истински дефекти в pixie/ui.py. Щом дефектът се оправи, тестът
„минава неочаквано“ и маркировката трябва да се махне.
"""

from __future__ import annotations

import json
import math
import os
import random
import threading
from contextlib import contextmanager
from itertools import product
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
np = pytest.importorskip("numpy")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QImage, QKeyEvent, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from pixie import ui
from pixie.config import DATA, DEFAULTS

try:
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st
    from hypothesis.configuration import set_hypothesis_home_dir
except ImportError:                    # без hypothesis всичко друго върви – отпадат само трите свойства
    class _NoStrategies:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    st = _NoStrategies()

    def given(*args, **kwargs):
        return pytest.mark.skip(reason="няма hypothesis")

    def PROP(test):
        return test

    PROP_LONG = PROP
else:
    set_hypothesis_home_dir(DATA / "hypothesis")    # кешът му отива при тестовите данни, не в корена на проекта
    PROP = settings(max_examples=60, deadline=None, derandomize=True, database=None,
                    suppress_health_check=list(HealthCheck))
    PROP_LONG = settings(PROP, max_examples=250)    # за поредиците от събития – повече и по-дълги примери

REAL_NO_ACTIVATE = ui.no_activate      # истинската; в тестовете на нейно място стои записвачка (виж activations)
STATES = ("idle", "listening", "thinking", "talking", "sleeping")
SCALES = (0.5, 1.0, 1.5, 2.0)
TICK = 1 / 16                          # стъпка на фалшивия часовник – точна в двоичен вид, без грешки от закръгляне
DOZE = 15 * 60                         # след толкова секунди тишина задрямва
MARGIN = 60                            # празно поле около рисунката: вижда се, ако нещо излезе извън мястото си

SENTENCE = "Това е доста дълъг отговор с много думи, които трябва да се пренесат на няколко реда. "
TEXT_400 = (SENTENCE * 6)[:400]
WORDS = ("да", "не", "здравей", "времето", "навън", "е", "слънчево", "отварям", "Ютуб", "таймерът", "свърши",
         "намалих", "звука", "на", "трийсет", "процента", "статията", "разказва", "за", "черните", "дупки",
         "OK", "Discord", "и", "най-голямото", "откритие", "👂", "…")

# ---------------------------------------------------------------- причини за xfail (по една на коренна грешка)

B_WRAP = ("BUG: Bubble мери текста за ширина max_w-24 (276 px), а го рисува в width-26 (274 px): ред, широк 275–276 px, "
          "се пренася при рисуването и последният ред се отрязва (≈3% от многоредовите балончета със Segoe UI)")
B_TAIL = ("BUG: опашката на балончето се избира по половината на екрана, не по героя: щом Сора стои близо до "
          "средата на екрана, опашката сочи на ~200 px встрани от нея")
B_FOLLOW = "BUG: балончето остава на старото място, докато Сора върви (или я влачат) – опашката сочи в празното"
B_CLICK_WALK = ("BUG: клик върху Сора, докато върви, се брои за влачене (прагът се мери спрямо прозореца, не спрямо "
                "мишката): on_click не се вика, разходката спира и мястото/страната се запомнят")
B_DOZE_WANDER = "BUG: задрямалата Сора (dozing) продължава да се разхожда и да маха – wander гледа само look.state"
B_LABEL = ("BUG: табелката с името не се съкращава и не се смалява – дълго име излиза извън прозорчето и се реже "
           "от двете страни")
B_TRAY_MENU = ("BUG: Tray строи менюто веднъж в конструктора (menu_builder повече не се вика) – надписът "
               "„Спри/Пусни микрофона“ остава стар след превключване")


# ======================================================================= помощници


class Clock:
    """Фалшив часовник на мястото на модула time в pixie.ui: върви само когато тестът каже."""

    def __init__(self, start: float = 4096.0):
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Dice:
    """Нагласен зар на мястото на random в pixie.ui: random() връща все една стойност, uniform – точка между краищата."""

    def __init__(self, value: float = 0.99, frac: float = 0.5):
        self.value, self.frac = value, frac

    def random(self) -> float:
        return self.value

    def uniform(self, a: float, b: float) -> float:
        return a + (b - a) * self.frac

    def choice(self, seq):
        return seq[min(len(seq) - 1, int(self.frac * len(seq)))]


class Mon:
    """Измислен монитор – в offscreen има само един истински."""

    def __init__(self, x: int, y: int, w: int, h: int, taskbar: int = 40):
        self._g, self._bar = QRect(x, y, w, h), taskbar

    def geometry(self) -> QRect:
        return self._g

    def availableGeometry(self) -> QRect:
        return self._g.adjusted(0, 0, 0, -self._bar)


@contextmanager
def seeded(seed: int):
    """За свойствата с hypothesis: повторяем random в pixie.ui за един пример."""
    old = ui.random
    ui.random = random.Random(seed)
    try:
        yield
    finally:
        ui.random = old


def pixels(img):
    """QImage/QPixmap → масив височина × ширина × 4 (RGBA, без умножена прозрачност)."""
    if isinstance(img, QPixmap):
        img = img.toImage()
    img = img.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    raw = np.frombuffer(img.constBits(), np.uint8, img.sizeInBytes())
    return raw.reshape(h, img.bytesPerLine() // 4, 4)[:, :w].copy()


def paint(draw, scale: float = 1.0, w: float = ui.W, h: float = ui.H):
    """Рисува върху прозрачно платно с поле MARGIN от всички страни; draw получава QPainter в координатите на полето."""
    img = QImage(math.ceil((w + 2 * MARGIN) * scale), math.ceil((h + 2 * MARGIN) * scale), QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.scale(scale, scale)
    p.translate(MARGIN, MARGIN)
    draw(p)
    p.end()
    return pixels(img)


def box(a, scale: float = 1.0, alpha: int = 0):
    """Какво е нарисувано: (ляво, горе, дясно, долу) в координатите на полето, или None ако платното е празно."""
    mask = a[:, :, 3] > alpha
    if not mask.any():
        return None
    ys, xs = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    return (xs[0] / scale - MARGIN, ys[0] / scale - MARGIN, (xs[-1] + 1) / scale - MARGIN, (ys[-1] + 1) / scale - MARGIN)


def inside(b, area, slack: float = 1.5) -> bool:
    return b[0] >= area[0] - slack and b[1] >= area[1] - slack and b[2] <= area[2] + slack and b[3] <= area[3] + slack


def cut(a, area):
    """Парче от платното (при мащаб 1) по координатите на полето."""
    left, top, right, bottom = (int(v) + MARGIN for v in area)
    return a[top:bottom, left:right]


def changed(a, b, area=None) -> int:
    """Колко пиксела се различават между две рисунки – в цялото платно или само в area."""
    if area is not None:
        a, b = cut(a, area), cut(b, area)
    return int((a != b).any(axis=2).sum())


def ink(a) -> int:
    """Тъмни (текстови) пиксели: буквите в балончето са тъмни, фонът и рамката са светли."""
    lum = a[:, :, 0] * 0.299 + a[:, :, 1] * 0.587 + a[:, :, 2] * 0.114
    return int(((a[:, :, 3] > 128) & (lum < 110)).sum())


def full_text_ink(bb) -> int:
    """Колко мастило има целият текст на балончето, нарисуван на воля (без нищо да го реже)."""
    img = QImage(bb.max_w + 40, 4000, QImage.Format_ARGB32)
    img.fill(Qt.white)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setFont(bb.font_)
    p.setPen(QColor(30, 60, 90))
    p.drawText(QRectF(10, 10, bb.max_w, 3900), Qt.TextWordWrap, bb.text)
    p.end()
    return ink(pixels(img))


def tail_tip_x(bb) -> float:
    """Глобалният x на върха на опашката (най-долните пиксели на балончето)."""
    a = pixels(bb.grab())
    cols = np.flatnonzero((a[-3:, :, 3] > 60).any(axis=0))
    assert cols.size, "балончето няма опашка"
    return bb.x() + float(cols.mean())


def look_with(state="idle", t=1.0, mouth=0.0, walking=None, waving=False, happy=False, pout=False, blink=False,
              dozing=False, look_x=0.0):
    """Поглед в точно определено положение (без случайни мигания). walking: None | "left" | "right"."""
    lk = ui.Look()
    lk.t, lk.state, lk.mouth, lk.dozing = t, state, mouth, dozing
    lk.blink_at = 1e9
    lk.blink_until = t + 0.1 if blink else 0.0
    lk.wave_until = t + 1 if waving else 0.0
    lk.happy_until = t + 1 if happy else 0.0
    lk.pout_until = t + 1 if pout else 0.0
    lk.look_x = lk.look_target = look_x
    if walking:
        lk.walking, lk.walk_dir = True, (1 if walking == "right" else -1)
    return lk


def solid(w: int, h: int, color="#5b9bd5") -> QPixmap:
    pm = QPixmap(w, h)
    pm.fill(QColor(color))
    return pm


def save_frame(folder, name: str, w: int = 60, h: int = 120, body: QRect | None = None,
               shadow: QRect | None = None) -> None:
    """Записва кадър: прозрачно платно с плътен силует body (и по желание едва видима сянка)."""
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.fillRect(QRect(0, 0, w, h) if body is None else body, QColor(91, 155, 213))
    if shadow is not None:
        p.fillRect(shadow, QColor(0, 0, 0, 60))
    p.end()
    folder.mkdir(parents=True, exist_ok=True)
    assert img.save(str(folder / f"{name}.png"))


def sprites(names, talk_swap: bool = True, blink_ok: bool = True) -> ui.Sprites:
    """Sprites с кадри в паметта (без файлове) – за таблицата на pick."""
    sp = ui.Sprites(ui.ART / "няма-такъв-герой" / "frames")
    sp.frames = {n: solid(30, 60) for n in names}
    sp.talk_swap, sp.blink_ok = talk_swap, blink_ok
    return sp


def frame_name(sp: ui.Sprites, pm: QPixmap) -> str:
    return next(n for n, f in sp.frames.items() if f is pm)


def mouse(kind, ov, gpos: QPoint, button, buttons) -> QMouseEvent:
    return QMouseEvent(kind, QPointF(ov.mapFromGlobal(gpos)), QPointF(gpos), button, buttons, Qt.NoModifier)


def press(ov, gpos: QPoint, button=Qt.LeftButton) -> None:
    ov.mousePressEvent(mouse(QMouseEvent.MouseButtonPress, ov, gpos, button, button))


def drag(ov, gpos: QPoint, buttons=Qt.LeftButton) -> None:
    ov.mouseMoveEvent(mouse(QMouseEvent.MouseMove, ov, gpos, Qt.NoButton, buttons))


def release(ov, gpos: QPoint, button=Qt.LeftButton) -> None:
    ov.mouseReleaseEvent(mouse(QMouseEvent.MouseButtonRelease, ov, gpos, button, Qt.NoButton))


def click(ov, at: QPoint = QPoint(50, 60)) -> None:
    g = ov.mapToGlobal(at)
    press(ov, g)
    release(ov, g)


def run(ov, clock: Clock, seconds: float) -> None:
    """Превърта времето с тикове през 1/16 s – както би ги давал таймерът на анимацията."""
    for _ in range(round(seconds / TICK)):
        clock.advance(TICK)
        ov.tick()


def walk_until_done(ov, clock: Clock, limit: int = 2000) -> list[int]:
    """Тиктака, докато стигне целта; връща x-овете по пътя."""
    xs = [ov.x()]
    while ov.walk_target is not None and len(xs) <= limit:
        clock.advance(TICK)
        ov.tick()
        xs.append(ov.x())
    return xs


def screen_area() -> QRect:
    return QApplication.primaryScreen().availableGeometry()


def assert_in_corner(ov, g: QRect, side: str) -> None:
    """Стои в долния ъгъл на работната площ g: изцяло вътре по ширина, на педя от ръба, стъпила на долния край."""
    left_gap = ov.x() - g.left()
    right_gap = g.right() - (ov.x() + ov.width() - 1)
    assert left_gap >= 0 and right_gap >= 0, (ov.geometry(), g)
    assert 0 < (right_gap if side == "right" else left_gap) <= 30, (ov.geometry(), g)
    assert abs(ov.y() + ov.height() - 1 - g.bottom()) <= 4, (ov.geometry(), g)


def menu_labels(menu: QMenu) -> list[str]:
    return ["-" if a.isSeparator() else a.text() for a in menu.actions()]


def recorder(log: list, label):
    """Функция без аргументи (както я очаква менюто), която записва, че е извикана."""
    def fn():
        log.append(label)
    return fn


# ======================================================================= фикстури


@pytest.fixture(scope="module")
def app():
    if os.environ.get("QT_QPA_PLATFORM", "").split(":")[0] != "offscreen":
        pytest.skip("QT_QPA_PLATFORM не е offscreen – не рискуваме истински прозорци")
    a = QApplication.instance() or QApplication([])
    if QGuiApplication.platformName() != "offscreen":
        pytest.skip("Qt не работи offscreen – не показваме истински прозорци")
    return a


@pytest.fixture(autouse=True)
def activations(monkeypatch):
    """no_activate пипа прозорци през user32 – тук само записваме за кого е извикана."""
    seen = []
    monkeypatch.setattr(ui, "no_activate", seen.append)
    return seen


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(ui, "time", c)
    return c


@pytest.fixture
def rng(monkeypatch):
    r = random.Random(20261216)
    monkeypatch.setattr(ui, "random", r)
    return r


@pytest.fixture
def make(app, clock, rng):
    """Прави прозорчета на Сора (offscreen) и ги прибира след теста. Таймерите им са спрени –
    времето го движи тестът (clock.advance + ov.tick), освен ако не поиска keep_timers."""
    made = []

    def _make(cfg=None, bridge=None, on_click=None, on_menu=None, fullscreen_check=None, keep_timers=False, **over):
        if cfg is None:
            cfg = {"side": "right", "wander": False, "hide_in_fullscreen": False}
        cfg.update(over)
        ov = ui.Overlay(cfg, bridge or ui.Bridge(), on_click=on_click, on_menu=on_menu,
                        fullscreen_check=fullscreen_check)
        made.append(ov)
        if not keep_timers:
            for t in (ov.anim, ov.wander_timer, ov.fs_timer):
                t.stop()
        return ov

    yield _make
    for ov in made:
        for t in (ov.anim, ov.wander_timer, ov.fs_timer, ov.bubble.timer):
            t.stop()
        ov.bubble.close()
        ov.close()


@pytest.fixture
def bubble(app):
    b = ui.Bubble()
    yield b
    b.timer.stop()
    b.close()


@pytest.fixture(scope="module")
def real(app):
    """Истинските кадри от art/ (зареждат се веднъж); герой без кадри → тестът се прескача."""
    class Real(dict):
        def __getitem__(self, ch):
            sp = super().__getitem__(ch)
            if not sp.ok:
                pytest.skip(f"няма кадри в art/{ch}")
            return sp
    return Real({ch: ui.Sprites(ui.ART / ch / "frames") for ch in ("miko", "pixie")})


@pytest.fixture
def desk(monkeypatch):
    """Три измислени монитора: по-малък отляво, главният по средата, голям отдясно. QApplication в pixie.ui гледа
    тях, а прозорчето „е“ на този, върху който му е центърът – както прави Qt с истински екрани."""
    mons = {"left": Mon(-1280, 56, 1280, 1024), "main": Mon(0, 0, 1920, 1080), "right": Mon(1920, 0, 2560, 1440)}

    class Desk:
        @staticmethod
        def screens():
            return [mons["right"], mons["left"], mons["main"]]         # нарочно разбъркани

        @staticmethod
        def primaryScreen():
            return mons["main"]

        @staticmethod
        def screenAt(pt):
            return next((m for m in mons.values() if m.geometry().contains(pt)), None)

    monkeypatch.setattr(ui, "QApplication", Desk)
    monkeypatch.setattr(ui.Overlay, "screen", lambda self: Desk.screenAt(self.geometry().center()) or mons["main"])
    return mons


# ======================================================================= средата


def test_qt_platform_is_offscreen():
    """conftest.py слага QT_QPA_PLATFORM=offscreen преди PySide6 – тук се уверяваме, че наистина важи за този файл."""
    assert os.environ.get("QT_QPA_PLATFORM", "").split(":")[0] == "offscreen"
    a = QApplication.instance() or QApplication([])
    assert QGuiApplication.platformName() == "offscreen"
    assert a.primaryScreen() is not None and len(a.screens()) == 1


def test_constructing_shows_nothing_and_takes_no_focus(make):
    """Конструкторът не показва нищо сам (показва app.py) и никой не получава фокуса."""
    ov = make()
    assert not ov.isVisible() and not ov.bubble.isVisible()
    assert QApplication.focusWidget() is None


# ======================================================================= Look: анимацията във времето


def test_look_starts_awake_and_calm():
    lk = ui.Look()
    assert (lk.t, lk.state, lk.mouth, lk.look_x) == (0.0, "idle", 0.0, 0.0)
    assert not (lk.eyes_closed or lk.happy or lk.waving or lk.pout or lk.walking or lk.dozing)
    assert lk.walk_dir == 1 and lk.bob() == 0.0


@pytest.mark.parametrize("dt", [1 / 60, 0.05, 0.1, 0.2], ids=["60fps", "20fps", "10fps", "tick-cap"])
def test_blink_rhythm_over_twenty_minutes(rng, dt):
    """Между две мигания минават или ~0,3 s (двойно мигане), или 2,2–6 s; клепачите са затворени само за миг."""
    lk = ui.Look()
    steps = int(1200 / dt)
    starts, closed, streak, longest = [], 0, 0, 0
    last = lk.blink_until
    for _ in range(steps):
        lk.step(dt)
        if lk.blink_until != last:
            starts.append(lk.t)
            last = lk.blink_until
        if lk.eyes_closed:
            closed += 1
            streak += 1
            longest = max(longest, streak)
        else:
            streak = 0
    eps = 1e-6
    gaps = np.diff(starts)
    double = (gaps >= 0.3 - eps) & (gaps < 0.3 + dt + eps)
    single = (gaps >= 2.2 - eps) & (gaps < 6.0 + dt + eps)
    assert (double | single).all(), gaps[~(double | single)][:5]
    assert 2.0 - eps <= starts[0] < 2.0 + dt + eps            # първото мигане идва на втората секунда
    assert 10 <= len(starts) / 20 <= 30                       # мигания в минута – човешко темпо
    assert 0.08 <= double.mean() <= 0.30                      # двойното мигане е около 18%
    assert longest * dt <= 0.13 + dt + eps                    # никога не остава със затворени очи
    assert 0.01 <= closed / steps <= 0.10


def blink_moments(lk: ui.Look, count: int, dt: float = 0.05) -> list[float]:
    """Стъпва, докато мигне count пъти; връща моментите на миганията."""
    starts, last = [], lk.blink_until
    for _ in range(4000):
        lk.step(dt)
        if lk.blink_until != last:
            starts.append(lk.t)
            last = lk.blink_until
            if len(starts) == count:
                break
    return starts


def test_double_blink_comes_right_after(monkeypatch):
    monkeypatch.setattr(ui, "random", Dice(0.0))              # зарът винаги казва „двойно“
    a, b, c = blink_moments(ui.Look(), 3)
    assert 0.3 - 1e-6 <= b - a <= 0.35 + 1e-6 and 0.3 - 1e-6 <= c - b <= 0.35 + 1e-6


@pytest.mark.parametrize("frac,pause", [(0.0, 2.2), (0.5, 4.1), (1.0, 6.0)], ids=["shortest", "middle", "longest"])
def test_single_blink_pause_is_between_2_and_6_seconds(monkeypatch, frac, pause):
    monkeypatch.setattr(ui, "random", Dice(0.99, frac))       # никога двойно; паузата е на frac между краищата
    a, b = blink_moments(ui.Look(), 2)
    assert pause - 1e-6 <= b - a <= pause + 0.05 + 1e-6


def test_long_freeze_does_not_glue_eyes_shut(rng):
    """Едно огромно dt (компютърът е спал): мига веднъж и продължава нормално."""
    lk = ui.Look()
    lk.step(3600.0)
    assert lk.eyes_closed and lk.blink_at > lk.t
    lk.step(0.2)
    assert not lk.eyes_closed


def test_zero_dt_changes_nothing(rng):
    lk = ui.Look()
    lk.look_target = 1.0
    before = dict(vars(lk))
    for _ in range(200):
        lk.step(0.0)
    assert vars(lk) == before


@PROP
@given(dts=st.lists(st.floats(min_value=0.0, max_value=5.0, allow_nan=False), min_size=1, max_size=150),
       seed=st.integers(0, 2 ** 32 - 1), walking=st.booleans(), state=st.sampled_from(STATES))
def test_look_invariants_for_any_timing(dts, seed, walking, state):
    """Каквито и да са стъпките: времето върви напред, погледът е в [-1, 1], следващото мигане е в бъдещето."""
    with seeded(seed):
        lk = ui.Look()
        lk.walking, lk.state = walking, state
        total = 0.0
        for dt in dts:
            lk.step(dt)
            total += dt
            assert lk.t == pytest.approx(total)
            assert -1.0 <= lk.look_x <= 1.0 and lk.look_target in (-1.0, 0.0, 1.0)
            assert lk.blink_at > lk.t and lk.blink_until <= lk.t + 0.13 + 1e-9
            assert (lk.state == "sleeping") <= lk.eyes_closed          # спи → очите са затворени
            if walking:
                assert lk.look_target == 0.0 and -5.0 <= lk.bob() <= 0.0
            else:
                assert abs(lk.bob()) <= 2.2 + 1e-9


def test_gaze_glides_to_target_without_overshoot(monkeypatch):
    monkeypatch.setattr(ui, "random", Dice(0.99))             # погледът не си сменя целта сам
    lk = ui.Look()
    lk.look_target = 1.0
    xs = []
    for _ in range(40):
        lk.step(0.05)
        xs.append(lk.look_x)
    assert all(b >= a for a, b in zip(xs, xs[1:])) and max(xs) <= 1.0
    assert 0.2 < xs[0] < 0.4 and xs[-1] > 0.99                # плавно, но за секунда-две е там
    lk.look_target = -1.0
    lk.step(5.0)                                              # огромна стъпка → точно в целта, без прескачане
    assert lk.look_x == pytest.approx(-1.0)


def test_gaze_wanders_only_while_standing(rng):
    """Оглежда се само когато стои; докато върви, гледа напред."""
    walking, standing = ui.Look(), ui.Look()
    walking.walking = True
    seen = set()
    for _ in range(4000):                                     # 200 секунди
        walking.step(0.05)
        standing.step(0.05)
        seen.add(standing.look_target)
        assert walking.look_target == 0.0 and abs(standing.look_x) <= 1.0
    assert seen == {-1.0, 0.0, 1.0}


@pytest.mark.parametrize("state,dozing,per_minute", [
    ("idle", False, 19), ("listening", False, 19), ("thinking", False, 19), ("talking", False, 19),
], ids=["idle", "listening", "thinking", "talking"])
def test_breathing_bob_range_and_tempo(state, dozing, per_minute):
    """Будна диша с ±2,2 px, около 19 пъти в минута (заспала стои неподвижно – виж теста за съня)."""
    lk = ui.Look()
    lk.state, lk.dozing = state, dozing
    ys = []
    for i in range(6000):
        lk.t = i * 0.01
        ys.append(lk.bob())
    ys = np.array(ys)
    assert ys.max() == pytest.approx(2.2, abs=0.01) and ys.min() == pytest.approx(-2.2, abs=0.01)
    breaths = int(((ys[:-1] < 0) & (ys[1:] >= 0)).sum())
    assert abs(breaths - per_minute) <= 1


@pytest.mark.parametrize("state,direction", [("idle", 1), ("idle", -1), ("talking", 1), ("sleeping", -1)],
                         ids=["right", "left", "talking", "sleeping"])
def test_walking_bob_is_a_hop(state, direction):
    """Докато върви, подскача: само нагоре (до 5 px), около три пъти в секунда – в която и посока да е."""
    lk = ui.Look()
    lk.state, lk.walking, lk.walk_dir = state, True, direction
    ys = []
    for i in range(2000):                                     # 10 секунди
        lk.t = i * 0.005
        ys.append(lk.bob())
    ys = np.array(ys)
    assert ys.max() <= 1e-9 and ys.min() == pytest.approx(-5.0, abs=0.01)
    landings = int(((ys[1:-1] > ys[:-2]) & (ys[1:-1] >= ys[2:])).sum())
    assert 26 <= landings <= 31


@pytest.mark.parametrize("state,dozing,blink_left,closed", [
    ("idle", False, 0.0, False), ("idle", False, 0.1, True), ("listening", False, 0.0, False),
    ("talking", False, 0.05, True), ("sleeping", False, 0.0, True), ("idle", True, 0.0, True),
], ids=["awake", "blinking", "listening", "talking-blink", "sleeping", "dozing"])
def test_eyes_closed_truth_table(state, dozing, blink_left, closed):
    lk = ui.Look()
    lk.t, lk.state, lk.dozing = 10.0, state, dozing
    lk.blink_until = lk.t + blink_left
    assert lk.eyes_closed is closed


@pytest.mark.parametrize("until,flag", [("wave_until", "waving"), ("happy_until", "happy"), ("pout_until", "pout")])
def test_expression_timer_runs_out(monkeypatch, until, flag):
    """Изражението важи до крайния миг (без него) и не закача другите две."""
    monkeypatch.setattr(ui, "random", Dice(0.99))
    lk = ui.Look()
    lk.t = 5.0
    assert getattr(lk, flag) is False
    setattr(lk, until, lk.t + 1.0)
    for _ in range(15):
        lk.step(1 / 16)
    assert getattr(lk, flag) is True                           # 0,94 s – още важи
    assert [getattr(lk, f) for f in ("waving", "happy", "pout") if f != flag] == [False, False]
    lk.step(1 / 16)
    assert getattr(lk, flag) is False                          # точно на секундата – край


@pytest.mark.parametrize("how", ["sleeping", "dozing"])
def test_asleep_eyes_stay_closed_between_blinks(rng, how):
    lk = ui.Look()
    lk.state, lk.dozing = ("sleeping", False) if how == "sleeping" else ("idle", True)
    for _ in range(600):                                      # 30 секунди
        lk.step(0.05)
        assert lk.eyes_closed


# ======================================================================= Sprites: кои кадри има и кой се показва

ALL = list(ui.Sprites.NAMES)
FRAMESETS = {
    "all": ALL,
    "only_idle": ["idle"],
    "no_walk": [n for n in ALL if not n.startswith("walk")],
    "no_listen": [n for n in ALL if n != "listen"],
    "no_pout": [n for n in ALL if n != "pout"],
    "miko": ["idle", "blink", "talk", "pout", "think", "happy"],        # шест кадъра от основния лист
    "idle_blink": ["idle", "blink"],
    "two_walk": ["idle", "walk_0", "walk_2"],
}
T, F = True, False
PICK = [
    # (случай, състояние, особености, налични кадри, talk_swap, blink_ok, очакван кадър, обърнат ли е)
    ("idle", "idle", {}, "all", T, T, "idle", F),
    ("idle-single-frame", "idle", {}, "only_idle", F, F, "idle", F),
    # мигане – само ако кадърът е в същата поза (blink_ok)
    ("blink", "idle", {"blink": T}, "all", T, T, "blink", F),
    ("blink-pose-differs", "idle", {"blink": T}, "all", T, F, "idle", F),
    ("blink-no-frame", "idle", {"blink": T}, "only_idle", F, F, "idle", F),
    # радост и махане
    ("happy", "idle", {"happy": T}, "all", T, T, "happy", F),
    ("wave", "idle", {"waving": T}, "all", T, T, "wave_2", F),
    ("happy-beats-blink", "idle", {"happy": T, "blink": T}, "all", T, T, "happy", F),
    ("happy-no-frame", "idle", {"happy": T}, "only_idle", F, F, "idle", F),
    ("wave-no-frame-still-blinks", "idle", {"waving": T, "blink": T}, "idle_blink", F, T, "blink", F),
    # намусена – над всичко, освен сън и ходене
    ("pout", "idle", {"pout": T}, "all", T, T, "pout", F),
    ("pout-beats-happy", "idle", {"pout": T, "happy": T, "waving": T}, "all", T, T, "pout", F),
    ("pout-beats-talk", "talking", {"pout": T, "mouth": 0.9}, "all", T, T, "pout", F),
    ("pout-beats-listen", "listening", {"pout": T}, "all", T, T, "pout", F),
    ("pout-beats-think", "thinking", {"pout": T}, "all", T, T, "pout", F),
    ("pout-no-frame", "idle", {"pout": T}, "no_pout", T, T, "idle", F),
    ("pout-no-frame-happy", "idle", {"pout": T, "happy": T}, "no_pout", T, T, "happy", F),
    ("pout-no-frame-talk", "talking", {"pout": T, "mouth": 0.9}, "no_pout", T, T, "talk", F),
    # слуша
    ("listen", "listening", {}, "all", T, T, "listen", F),
    ("listen-beats-happy", "listening", {"happy": T}, "all", T, T, "listen", F),
    ("listen-eyes-closed", "listening", {"blink": T}, "all", T, T, "listen_blink", F),
    ("listen-no-frame", "listening", {}, "no_listen", T, T, "idle", F),
    ("listen-no-frame-happy", "listening", {"happy": T}, "no_listen", T, T, "happy", F),
    ("listen-no-frame-blink", "listening", {"blink": T}, "no_listen", T, T, "blink", F),
    ("listen-miko", "listening", {}, "miko", F, F, "idle", F),
    # мисли
    ("think", "thinking", {}, "all", T, T, "think", F),
    ("think-beats-happy", "thinking", {"happy": T}, "all", T, T, "think", F),
    ("think-eyes-closed", "thinking", {"blink": T}, "all", T, T, "think", F),
    ("think-no-frame", "thinking", {}, "only_idle", F, F, "idle", F),
    # говори – устата се редува с idle само при еднаква поза (talk_swap), иначе държи позата
    ("talk-open", "talking", {"mouth": 0.9}, "all", T, T, "talk", F),
    ("talk-closed", "talking", {"mouth": 0.0}, "all", T, T, "idle", F),
    ("talk-at-threshold", "talking", {"mouth": 0.3}, "all", T, T, "idle", F),
    ("talk-just-over", "talking", {"mouth": 0.31}, "all", T, T, "talk", F),
    ("talk-held-closed", "talking", {"mouth": 0.0}, "all", F, T, "talk", F),
    ("talk-held-open", "talking", {"mouth": 0.9}, "all", F, T, "talk", F),
    ("talk-no-frame", "talking", {"mouth": 0.9}, "only_idle", F, F, "idle", F),
    ("talk-beats-happy", "talking", {"mouth": 0.9, "happy": T}, "all", T, T, "talk", F),
    ("talk-closed-no-blink", "talking", {"mouth": 0.0, "blink": T}, "all", T, T, "idle", F),
    # спи (или е задрямала): sleep → blink → idle
    ("sleep", "sleeping", {}, "all", T, T, "sleep", F),
    ("sleep-miko", "sleeping", {}, "miko", F, F, "blink", F),
    ("sleep-single-frame", "sleeping", {}, "only_idle", F, F, "idle", F),
    ("doze", "idle", {"dozing": T}, "all", T, T, "sleep", F),
    ("doze-miko", "idle", {"dozing": T}, "miko", F, F, "blink", F),
    ("sleep-beats-pout", "sleeping", {"pout": T}, "all", T, T, "sleep", F),
    ("sleep-beats-happy", "sleeping", {"happy": T, "waving": T}, "all", T, T, "sleep", F),
    ("sleep-ignores-mouth", "sleeping", {"mouth": 0.9}, "all", T, T, "sleep", F),
    # върви – кадрите гледат наляво, надясно се обръщат; 8 кадъра в секунда
    ("walk-right", "idle", {"walking": "right", "t": 0.0}, "all", T, T, "walk_0", T),
    ("walk-left", "idle", {"walking": "left", "t": 0.0}, "all", T, T, "walk_0", F),
    ("walk-step-1", "idle", {"walking": "left", "t": 0.13}, "all", T, T, "walk_1", F),
    ("walk-step-2", "idle", {"walking": "left", "t": 0.26}, "all", T, T, "walk_2", F),
    ("walk-step-3", "idle", {"walking": "right", "t": 0.38}, "all", T, T, "walk_3", T),
    ("walk-cycle", "idle", {"walking": "right", "t": 0.51}, "all", T, T, "walk_0", T),
    ("walk-two-frames-a", "idle", {"walking": "left", "t": 0.13}, "two_walk", F, F, "walk_2", F),
    ("walk-two-frames-b", "idle", {"walking": "left", "t": 0.26}, "two_walk", F, F, "walk_0", F),
    ("walk-no-frames-right", "idle", {"walking": "right"}, "no_walk", T, T, "idle", T),
    ("walk-no-frames-left", "idle", {"walking": "left"}, "no_walk", T, T, "idle", F),
    ("walk-beats-talk", "talking", {"walking": "right", "mouth": 0.9, "t": 0.0}, "all", T, T, "walk_0", T),
    ("walk-beats-sleep", "sleeping", {"walking": "left", "t": 0.0}, "all", T, T, "walk_0", F),
    ("walk-beats-pout", "idle", {"walking": "left", "pout": T, "t": 0.0}, "all", T, T, "walk_0", F),
    ("walk-miko-talking", "talking", {"walking": "right", "mouth": 0.9}, "miko", F, F, "idle", T),
]


@pytest.mark.parametrize("state,flags,have,swap,blink_ok,want,flip", [c[1:] for c in PICK], ids=[c[0] for c in PICK])
def test_pick_truth_table(app, state, flags, have, swap, blink_ok, want, flip):
    sp = sprites(FRAMESETS[have], swap, blink_ok)
    pm, flipped = sp.pick(look_with(state, **flags))
    assert frame_name(sp, pm) == want and flipped is flip


def test_pick_every_combination_obeys_priorities(app):
    """Цялото декартово произведение (над 50 000 положения): pick винаги връща зареден кадър, обръща само при ходене
    надясно и спазва реда ходене > сън > намусена > говори > слуша > мисли > радост > мигане > покой."""
    checked = 0
    yes_no = (True, False)
    for names in FRAMESETS.values():
        sp = sprites(names)
        f = sp.frames
        name_of = {id(pm): n for n, pm in f.items()}
        has_walk = any(n.startswith("walk") for n in f)
        for swap, blink_ok in product(yes_no, yes_no):
            sp.talk_swap, sp.blink_ok = swap, blink_ok
            for state, walking, waving, happy, pout, blink, dozing, mouth in product(
                    STATES, (None, "left", "right"), yes_no, yes_no, yes_no, yes_no, yes_no, (0.0, 0.3, 0.31, 1.0)):
                lk = look_with(state, t=0.4, mouth=mouth, walking=walking, waving=waving, happy=happy, pout=pout,
                               blink=blink, dozing=dozing)
                pm, flip = sp.pick(lk)
                name = name_of[id(pm)]
                checked += 1
                assert flip is (walking == "right")
                if walking:
                    assert name.startswith("walk") if has_walk else name == "idle"
                elif state == "sleeping" or dozing:
                    assert name == next(n for n in ("sleep", "blink", "idle") if n in f)
                elif pout and "pout" in f:
                    assert name == "pout"
                elif state == "talking":
                    assert name == ("talk" if "talk" in f and (mouth > 0.3 or not swap) else "idle")
                elif state == "listening" and "listen" in f:
                    assert name == ("listen_blink" if blink and "listen_blink" in f else "listen")
                elif state == "thinking" and "think" in f:
                    assert name == "think"
                elif waving and "wave_2" in f:
                    assert name == "wave_2"            # t = 0,4 → третият кадър на махането
                elif (happy or waving) and "happy" in f:
                    assert name == "happy"
                elif blink and blink_ok and "blink" in f:
                    assert name == "blink"
                else:
                    assert name == "idle"
    assert checked == len(FRAMESETS) * 4 * len(STATES) * 3 * 32 * 4


def test_no_frames_means_drawn_with_code(app, tmp_path):
    for folder in (tmp_path, tmp_path / "няма-такава-папка"):
        sp = ui.Sprites(folder)
        assert not sp.ok and sp.frames == {} and sp.base_h == 1
        assert sp.talk_swap is False and sp.blink_ok is False


def test_only_known_frame_names_are_loaded(app, tmp_path):
    for n in ui.Sprites.NAMES:
        save_frame(tmp_path, n)
    for junk in ("icon", "walk_4", "idle_old", "sheet"):
        save_frame(tmp_path, junk)
    (tmp_path / "notes.txt").write_text("не е картинка", encoding="utf-8")
    sp = ui.Sprites(tmp_path)
    assert sp.ok and set(sp.frames) == set(ui.Sprites.NAMES)
    assert sp.base_h == 120 and sp.talk_swap and sp.blink_ok      # еднакви силуети → редува уста и мига


@pytest.mark.parametrize("junk", ["empty", "text", "half", "no-tail"])
def test_broken_idle_file_falls_back_to_code_drawing(app, tmp_path, junk):
    """Повреден idle.png (прекъснато рязане, грешен файл) не чупи нищо – просто няма кадри и се рисува с код."""
    save_frame(tmp_path, "talk")
    good = (tmp_path / "talk.png").read_bytes()
    data = {"empty": b"", "text": b"not a png", "half": good[: len(good) // 2], "no-tail": good[:-12]}[junk]
    (tmp_path / "idle.png").write_bytes(data)
    sp = ui.Sprites(tmp_path)
    assert not sp.ok and "idle" not in sp.frames and sp.base_h == 1 and sp.talk_swap is False
    assert "talk" in sp.frames                                 # здравите файлове си се зареждат


def test_overlay_draws_with_code_when_character_has_no_idle(make, monkeypatch, tmp_path):
    save_frame(tmp_path / "ghost" / "frames", "talk")           # има кадри, но не и основния
    monkeypatch.setattr(ui, "ART", tmp_path)
    ov = make(character="ghost", show_name=False)
    assert not ov.sprites.ok
    a = pixels(ov.grab())
    assert (a[:, :, 3] > 0).sum() > 8000                       # нарисуваната с код Сора


@pytest.mark.parametrize("shared,same_pose", [(100, True), (99, True), (94, True), (92, False), (50, False), (0, False)],
                         ids=["identical", "99pct", "94pct", "92pct", "half", "nothing"])
def test_talk_swap_needs_93_percent_overlap(app, tmp_path, shared, same_pose):
    """Устата се редува с idle само ако силуетите съвпадат поне 93% – иначе героят би „подскачал“ при говорене."""
    save_frame(tmp_path, "idle", 300, 60)
    save_frame(tmp_path, "talk", 300, 60, QRect(0, 0, 3 * shared, 60))
    sp = ui.Sprites(tmp_path)
    assert sp.ok and sp.talk_swap is same_pose
    assert sp.blink_ok is False                                # няма кадър за мигане


@pytest.mark.parametrize("shared,same_pose", [(96, True), (90, False)], ids=["96pct", "90pct"])
def test_blink_ok_needs_93_percent_overlap(app, tmp_path, shared, same_pose):
    save_frame(tmp_path, "idle", 300, 60)
    save_frame(tmp_path, "blink", 300, 60, QRect(0, 0, 3 * shared, 60))
    sp = ui.Sprites(tmp_path)
    assert sp.blink_ok is same_pose and sp.talk_swap is False


def test_overlap_is_judged_separately_for_talk_and_blink(app, tmp_path):
    save_frame(tmp_path, "idle", 300, 60)
    save_frame(tmp_path, "talk", 300, 60, QRect(0, 0, 294, 60))     # почти същата поза
    save_frame(tmp_path, "blink", 300, 60, QRect(60, 0, 240, 60))   # изместена
    sp = ui.Sprites(tmp_path)
    assert sp.talk_swap is True and sp.blink_ok is False


def test_different_canvas_size_never_swaps(app, tmp_path):
    save_frame(tmp_path, "idle", 300, 60)
    save_frame(tmp_path, "talk", 150, 60)
    save_frame(tmp_path, "blink", 300, 120)
    sp = ui.Sprites(tmp_path)
    assert sp.talk_swap is False and sp.blink_ok is False


def test_faint_shadow_is_not_part_of_the_silhouette(app, tmp_path):
    """Полупрозрачна сянка (алфа под 50%) не се брои – иначе всяка сянка би минала за „друга поза“."""
    save_frame(tmp_path, "idle", 300, 60, QRect(0, 0, 150, 60))
    save_frame(tmp_path, "talk", 300, 60, QRect(0, 0, 150, 60), shadow=QRect(150, 0, 150, 60))
    sp = ui.Sprites(tmp_path)
    assert sp.talk_swap is True


def test_fully_transparent_frames_do_not_swap(app, tmp_path):
    save_frame(tmp_path, "idle", 90, 60, QRect(0, 0, 0, 0))
    save_frame(tmp_path, "talk", 90, 60, QRect(0, 0, 0, 0))
    sp = ui.Sprites(tmp_path)
    assert sp.ok and sp.talk_swap is False                     # няма силует → няма какво да съвпада


@pytest.mark.parametrize("character,extra", [("miko", "pout"), ("pixie", "listen")])
def test_real_frames_load_on_one_canvas(real, character, extra):
    sp = real[character]
    assert sp.ok, f"липсват кадрите в art/{character}/frames"
    assert {"idle", "blink", "talk", "think", "happy", extra} <= set(sp.frames) <= set(ui.Sprites.NAMES)
    assert len({(pm.width(), pm.height()) for pm in sp.frames.values()}) == 1     # едно платно → нищо не подскача
    assert 0.85 * sp.frames["idle"].height() <= sp.base_h <= sp.frames["idle"].height()   # над главата: място за подскок
    assert all(pm.hasAlphaChannel() for pm in sp.frames.values())
    figure = (pixels(sp.frames["idle"])[:, :, 3] > 128).mean()
    assert 0.2 < figure < 0.9                                  # изрязана фигура, не плътен правоъгълник


@pytest.mark.parametrize("character", ["miko", "pixie"])
def test_real_frames_talk_and_blink_without_jumping(real, character):
    sp = real[character]
    idle = sp.frames["idle"]
    talking = [frame_name(sp, sp.pick(look_with("talking", mouth=m))[0]) for m in (0.0, 0.31, 1.0)]
    if sp.talk_swap:
        assert talking == ["idle", "talk", "talk"] and ui._iou(idle, sp.frames["talk"]) >= 0.93
    else:                                                      # друга поза → държи я, докато говори
        assert talking == ["talk", "talk", "talk"] and ui._iou(idle, sp.frames["talk"]) < 0.93
    blinking = frame_name(sp, sp.pick(look_with("idle", blink=True))[0])
    assert blinking == ("blink" if sp.blink_ok else "idle")
    assert sp.blink_ok is (ui._iou(idle, sp.frames["blink"]) >= 0.93)


@pytest.mark.parametrize("character,listening", [("miko", "listen"), ("pixie", "listen")])
def test_real_frames_per_state(real, character, listening):
    sp = real[character]
    seen = {state: frame_name(sp, sp.pick(look_with(state))[0]) for state in ("idle", "listening", "thinking", "sleeping")}
    asleep = seen.pop("sleeping")
    assert seen == {"idle": "idle", "listening": listening, "thinking": "think"}
    assert asleep == ("sleep" if "sleep" in sp.frames else "blink")
    assert sp.pick(look_with("idle", happy=True))[0] is sp.frames["happy"]
    pout = frame_name(sp, sp.pick(look_with("idle", pout=True))[0])
    assert pout == ("pout" if "pout" in sp.frames else "idle")
    pm, flip = sp.pick(look_with("idle", walking="right"))
    if any(k.startswith("walk") for k in sp.frames):            # има кадри за ходене (гледат наляво) → обръща тях
        assert frame_name(sp, pm).startswith("walk") and flip is True
    else:                                                       # няма → обръща основния
        assert pm is sp.frames["idle"] and flip is True


@pytest.mark.parametrize("character", ["miko", "pixie"])
def test_real_frames_stay_inside_the_field(real, character):
    """Истинските кадри не опират в ръбовете на полето W×H – нито в покой, нито като подскача при ходене."""
    sp = real[character]
    for walking in (None, "left", "right"):
        for k in range(30):
            lk = look_with("idle", t=k * 0.117, walking=walking)
            pm, flip = sp.pick(lk)
            b = box(paint(lambda p: ui.draw_sprite(p, pm, flip, lk, sp.base_h)), alpha=40)
            assert b is not None and inside(b, (0, 0, ui.W, ui.H), slack=0.5), (walking, k, b)


# ======================================================================= рисуването


def draw(what: str, p: QPainter, lk: ui.Look) -> None:
    if what == "pixie":
        ui.draw_pixie(p, lk)
    elif what == "sprite":
        ui.draw_sprite(p, solid(100, 200), False, lk, 200)
    elif what == "label":
        ui.draw_label(p, "Сора", ui.W, QColor("#E6E6F2"))
    elif what == "zzz":
        ui.draw_zzz(p, lk)
    else:
        ui.draw_listen_waves(p, lk)


AREAS = {   # къде е редно да попадне нарисуваното, в координатите на полето: (ляво, горе, дясно, долу)
    "pixie": (0, 0, ui.W, ui.H),
    "sprite": (0, 0, ui.W, ui.H),
    "label": (0, 0, ui.W, ui.LABEL_H),
    "zzz": (ui.W / 2, -8, ui.W, 45),               # горе вдясно над главата
    "waves": (ui.W / 2 + 40, 30, ui.W, 95),        # до ухото
}
ENOUGH = {"pixie": 10000, "sprite": 15000, "label": 1000, "zzz": 60, "waves": 120}      # пиксели при мащаб 1
DRAWERS = list(AREAS)


@pytest.mark.parametrize("scale", SCALES)
@pytest.mark.parametrize("what", DRAWERS)
def test_drawing_paints_something_in_its_place(app, what, scale):
    lk = look_with("listening" if what == "waves" else "idle", t=0.7)
    a = paint(lambda p: draw(what, p, lk), scale)
    b = box(a, scale)
    assert b is not None, "нищо не е нарисувано"
    assert int((a[:, :, 3] > 0).sum()) >= ENOUGH[what] * scale * scale
    assert inside(b, AREAS[what], slack=1.5 / scale + 0.5), b


@pytest.mark.parametrize("what", DRAWERS)
def test_drawing_follows_the_painter_scale(app, what):
    """Рисунките са в координатите на полето: при двойно по-голям мащаб – четири пъти повече пиксели."""
    lk = look_with("listening" if what == "waves" else "idle", t=0.7)
    counts = [int((paint(lambda p: draw(what, p, lk), s)[:, :, 3] > 0).sum()) for s in SCALES]
    assert counts == sorted(counts)
    assert counts[3] == pytest.approx(16 * counts[0], rel=0.25) and counts[3] == pytest.approx(4 * counts[1], rel=0.15)


def pixie_picture(**flags):
    return paint(lambda p: ui.draw_pixie(p, look_with(**flags)))


EYES, MOUTH, FACE = (50, 58, 120, 95), (70, 90, 100, 115), (50, 58, 120, 115)
EXPRESSIONS = [
    # (случай, как изглежда преди, как изглежда след, къде трябва да е разликата, поне колко пиксела)
    ("blink", {}, {"blink": True}, EYES, 400),
    ("happy", {}, {"happy": True}, FACE, 400),
    ("mouth-opens", {"state": "talking"}, {"state": "talking", "mouth": 0.8}, MOUTH, 100),
    ("mouth-half-open", {"state": "talking"}, {"state": "talking", "mouth": 0.2}, MOUTH, 60),
    ("mouth-wider", {"state": "talking", "mouth": 0.2}, {"state": "talking", "mouth": 1.0}, MOUTH, 50),
    ("listening-waves", {}, {"state": "listening"}, (128, 45, 165, 95), 150),
    ("thinking-dots", {}, {"state": "thinking"}, (112, 0, 158, 30), 150),
    ("waving-arm", {}, {"waving": True}, (98, 85, 148, 155), 500),
]


@pytest.mark.parametrize("before,after,area,least", [c[1:] for c in EXPRESSIONS], ids=[c[0] for c in EXPRESSIONS])
def test_drawn_pixie_expression_changes_only_its_part(app, before, after, area, least):
    a, b = pixie_picture(**before), pixie_picture(**after)
    assert changed(a, b, area) >= least                        # изражението се вижда...
    assert changed(a, b) == changed(a, b, area)                # ...и нищо друго не мърда


def test_drawn_pixie_gaze_moves_the_eyes(app):
    left, right = pixie_picture(look_x=-1.0), pixie_picture(look_x=1.0)
    assert changed(left, right, EYES) >= 300

    def pupils_x(a):                                           # средата на двете тъмносини зеници (#164E78)
        eyes = cut(a, EYES).astype(int)
        dark = (abs(eyes[:, :, 0] - 22) < 9) & (abs(eyes[:, :, 1] - 78) < 9) & (abs(eyes[:, :, 2] - 120) < 9)
        return float(np.nonzero(dark)[1].mean())
    assert pupils_x(right) - pupils_x(left) >= 4               # зениците отиват накъдето гледа


def test_drawn_pixie_waving_raises_the_hand(app):
    def skin_above_shoulder(a):                                # дланта (#FFE9DE) вдясно над рамото, пред косата
        part = cut(a, (131, 70, 155, 112)).astype(int)
        return int(((abs(part[:, :, 0] - 255) < 6) & (abs(part[:, :, 1] - 233) < 8) & (abs(part[:, :, 2] - 222) < 8)
                    & (part[:, :, 3] > 250)).sum())
    assert skin_above_shoulder(pixie_picture(t=1.0)) == 0
    assert skin_above_shoulder(pixie_picture(t=1.0, waving=True)) >= 30


@pytest.mark.parametrize("flags_a,flags_b", [
    ({}, {"state": "talking", "mouth": 0.05}),                 # устата едва помръдва → още е затворена
    ({"state": "sleeping"}, {"dozing": True}),                 # задрямала = заспала
], ids=["quiet-mouth-is-closed", "dozing-looks-asleep"])
def test_drawn_pixie_same_picture(app, flags_a, flags_b):
    assert changed(pixie_picture(**flags_a), pixie_picture(**flags_b)) == 0


def test_drawn_pixie_asleep_has_closed_eyes_and_zzz(app):
    awake, asleep = pixie_picture(), pixie_picture(state="sleeping")
    assert changed(awake, asleep, EYES) >= 300
    zzz = cut(asleep, (115, -12, 162, 34))[:, :, 3] > 0
    assert zzz.sum() - (cut(awake, (115, -12, 162, 34))[:, :, 3] > 0).sum() >= 60


def test_drawn_pixie_walking_mirrors_by_direction(app):
    standing, left, right = pixie_picture(), pixie_picture(walking="left"), pixie_picture(walking="right")
    assert changed(left, right) > 2000                         # гледа накъдето върви
    mirrored = right[:, ::-1]
    off = (np.abs(left.astype(int) - mirrored.astype(int)).max(axis=2) > 40).sum()
    assert off <= 0.02 * (left[:, :, 3] > 0).sum()             # едната е огледален образ на другата
    assert changed(standing, left) > 2000                      # и не е същата като застаналата

    def hair_cloud(a):                                         # бялото облаче в косата: (откъм дясно, откъм ляво)
        white = (a[:, :, :3].min(axis=2) > 250) & (a[:, :, 3] > 250)
        return int(cut(white, (100, 8, 145, 50)).sum()), int(cut(white, (25, 8, 70, 50)).sum())

    for picture, on_the_right in ((standing, True), (left, True), (right, False)):
        at_right, at_left = hair_cloud(picture)                # наляво върви както си стои; надясно се обръща
        assert (at_right > 80 and at_left == 0) if on_the_right else (at_left > 80 and at_right == 0)


def test_drawn_pixie_never_leaves_her_field(app):
    """Във всяко състояние и миг нарисуваната Сора остава в полето (ефектите над главата може да стърчат малко нагоре)."""
    variants = [{"state": s} for s in STATES] + [{"walking": "left"}, {"walking": "right"}, {"waving": True},
                                                {"happy": True}, {"dozing": True}, {"state": "talking", "mouth": 1.0}]
    for flags in variants:
        for k in range(12):
            b = box(pixie_picture(t=k * 0.37, **flags))
            assert b is not None and inside(b, (0, -12, ui.W, ui.H), slack=0.5), (flags, k, b)


def test_sprite_stands_on_the_ground_centred(app):
    lk = look_with(t=0.0)                                      # без дишане и поклащане
    left, top, right, bottom = box(paint(lambda p: ui.draw_sprite(p, solid(100, 200), False, lk, 200)))
    assert bottom == pytest.approx(ui.H - 4, abs=1) and top == pytest.approx(4, abs=1)
    assert (left + right) / 2 == pytest.approx(ui.W / 2, abs=1)
    assert right - left == pytest.approx(100 * (ui.H - 8) / 200, abs=1.5)


@pytest.mark.parametrize("frame_h,base_h,height", [(200, 200, 207.0), (100, 200, 103.5), (100, None, 207.0),
                                                   (240, 200, 248.4)], ids=["same", "shorter", "own-height", "taller"])
def test_sprite_scale_comes_from_idle_height(app, frame_h, base_h, height):
    """Всички кадри се мащабират по височината на idle – по-нисък кадър остава по-нисък, не се разтяга."""
    lk = look_with(t=0.0)
    left, top, right, bottom = box(paint(lambda p: ui.draw_sprite(p, solid(100, frame_h), False, lk, base_h)))
    assert bottom - top == pytest.approx(height, abs=1.5) and bottom == pytest.approx(ui.H - 4, abs=1)


def test_sprite_flip_mirrors_left_and_right(app):
    pm = QPixmap(100, 200)
    pm.fill(QColor(220, 30, 30))
    p = QPainter(pm)
    p.fillRect(QRect(50, 0, 50, 200), QColor(30, 30, 220))     # лявата половина червена, дясната синя
    p.end()
    lk = look_with(t=0.0)
    plain = paint(lambda q: ui.draw_sprite(q, pm, False, lk, 200))
    flipped = paint(lambda q: ui.draw_sprite(q, pm, True, lk, 200))
    y, xl, xr = MARGIN + 100, MARGIN + 50, MARGIN + 120
    assert plain[y, xl, 0] > 180 and plain[y, xr, 2] > 180
    assert flipped[y, xl, 2] > 180 and flipped[y, xr, 0] > 180
    assert box(plain) == box(flipped)


def test_sprite_breathes_and_bobs(app):
    pm = solid(100, 200)
    boxes = [box(paint(lambda p: ui.draw_sprite(p, pm, False, look_with(t=t), 200), 4.0), 4.0)     # едро – за точност
             for t in (math.pi / 4, 3 * math.pi / 4)]
    (_, top_in, _, bottom_in), (_, top_out, _, bottom_out) = boxes
    assert bottom_in - bottom_out == pytest.approx(4.4, abs=0.6)                       # поклаща се ±2,2 px
    assert (bottom_in - top_in) - (bottom_out - top_out) == pytest.approx(3.3, abs=0.6)  # и „диша“ с ~1,6%


def test_sprite_hops_up_when_walking(app):
    pm = solid(100, 200)
    bottoms = [box(paint(lambda p: ui.draw_sprite(p, pm, True, look_with(t=k * 0.03, walking="right"), 200)))[3]
               for k in range(24)]
    assert max(bottoms) <= ui.H - 4 + 1 and min(bottoms) <= ui.H - 4 - 3.5    # краката не потъват под „земята“


LABEL_NAMES = [
    pytest.param("Сора", id="cyrillic"),
    pytest.param("Miko", id="latin"),
    pytest.param("Сора ☁️", id="emoji-suffix"),
    pytest.param("👂", id="emoji-only"),
    pytest.param("Ая", id="two-letters"),
    pytest.param("Моята помощничка Сора", id="long"),
]


@pytest.mark.parametrize("name", LABEL_NAMES)
def test_label_stays_inside_widget_and_centred(app, name):
    b = box(paint(lambda p: ui.draw_label(p, name, ui.W, QColor("#E6E6F2")), h=ui.LABEL_H))
    assert b is not None
    assert abs((b[0] + b[2]) / 2 - ui.W / 2) <= 1.5            # центрирана над героя
    assert inside(b, (0, 0, ui.W, ui.LABEL_H), slack=0.5), b   # и цялата е в прозорчето


@pytest.mark.parametrize("name", ["", None], ids=["empty", "none"])
def test_label_without_name_paints_nothing(app, name):
    assert box(paint(lambda p: ui.draw_label(p, name, ui.W, QColor("white")), h=ui.LABEL_H)) is None


def test_label_grows_with_the_name(app):
    widths = []
    for name in ("Ая", "Сора", "Принцеса"):
        b = box(paint(lambda p: ui.draw_label(p, name, ui.W, QColor("white")), h=ui.LABEL_H))
        widths.append(b[2] - b[0])
    assert widths[0] < widths[1] < widths[2]


def test_label_outline_uses_accent_colour(app):
    def reddish(colour):
        a = paint(lambda p: ui.draw_label(p, "Сора", ui.W, QColor(colour)), h=ui.LABEL_H)
        return int(((a[:, :, 0] > 170) & (a[:, :, 1] < 90) & (a[:, :, 2] < 90) & (a[:, :, 3] > 120)).sum())
    assert reddish("#ff0000") > 40 and reddish("#00c800") == 0


# ======================================================================= Bubble: балончето


@pytest.mark.parametrize("right", [True, False], ids=["right-aligned", "left-aligned"])
def test_bubble_one_word(app, bubble, right):
    g = screen_area()
    anchor = QPoint(g.center().x() + (150 if right else -150), g.center().y())
    bubble.show_text("Да?", "me", anchor, right)
    fm = QFontMetrics(bubble.font_)
    assert bubble.isVisible() and bubble.text == "Да?" and bubble.who == "me"
    assert fm.horizontalAdvance("Да?") + 20 <= bubble.width() < bubble.max_w / 2     # тясно, колкото думата
    assert fm.height() + 20 <= bubble.height() < 2 * fm.height() + 40                  # един ред
    assert bubble.y() + bubble.height() == anchor.y()                                  # точно над главата
    left, right_edge = bubble.x(), bubble.x() + bubble.width()
    assert left < anchor.x() < right_edge
    assert 0 < (right_edge - anchor.x() if right else anchor.x() - left) <= 60         # закачено за нея откъм страната ѝ


@pytest.mark.parametrize("right", [True, False], ids=["right-aligned", "left-aligned"])
def test_bubble_400_characters(app, bubble, right):
    g = screen_area()
    assert len(TEXT_400) == 400
    anchor = QPoint(g.center().x() + (250 if right else -250), g.bottom() - 60)
    bubble.show_text(TEXT_400, "me", anchor, right)
    fm = QFontMetrics(bubble.font_)
    assert bubble.text == TEXT_400                             # точно 400 знака не се режат
    assert bubble.width() == bubble.max_w and bubble.height() > 4 * fm.lineSpacing()
    assert g.contains(bubble.geometry())                       # цялото е на екрана
    assert bubble.y() + bubble.height() == anchor.y()
    centre = bubble.x() + bubble.width() / 2
    assert centre < anchor.x() if right else centre > anchor.x()       # расте настрани от нея, към средата
    assert ink(pixels(bubble.grab())) == pytest.approx(full_text_ink(bubble), rel=0.03)    # и целият текст се вижда


@pytest.mark.parametrize("length", [401, 1000, 20000])
def test_bubble_cuts_overlong_text_with_ellipsis(app, bubble, length):
    text = (SENTENCE * (length // len(SENTENCE) + 1))[:length]
    bubble.show_text(text, "me", QPoint(600, 700), True)
    assert len(bubble.text) <= 400 and bubble.text.endswith("…") and text.startswith(bubble.text[:-1])
    assert bubble.height() < screen_area().height()


def test_bubble_grows_with_the_text(app, bubble):
    sizes = []
    for text in ("Да?", "Отварям Ютуб.", SENTENCE.strip(), TEXT_400):
        bubble.show_text(text, "me", QPoint(600, 700), True)
        sizes.append((bubble.width(), bubble.height()))
    widths, heights = [s[0] for s in sizes], [s[1] for s in sizes]
    assert widths == sorted(widths) and max(widths) <= bubble.max_w
    assert heights == sorted(heights) and heights[0] < heights[2] < heights[3]


def test_bubble_look_differs_by_speaker(app, bubble):
    shots = {}
    for who in ("me", "you"):
        bubble.show_text("Колко е часът?", who, QPoint(600, 600), True)
        assert bubble.font_.italic() is (who == "you")         # твоите думи са в курсив
        shots[who] = pixels(bubble.grab())
        assert shots[who][0, 0, 3] == 0 and ink(shots[who]) > 0        # заоблени ъгли и текст вътре

    def edge(a):                                               # пиксел от лявата рамка
        return a[a.shape[0] // 2 - 6, 1].astype(int)
    assert edge(shots["me"])[2] - edge(shots["me"])[0] > 100   # нейната рамка е синя
    assert edge(shots["you"])[2] - edge(shots["you"])[0] < 60  # твоята е сива


@pytest.mark.parametrize("text", [
    "Да?",
    "Това е отговор, който се пренася на няколко реда в балончето и свършва точно тук.",
    "Първо\nвторо\n\nчетвърто",
    "YouTube: lofi hip hop radio 📻 – beats to relax/study to",
], ids=["one-word", "wrapped", "own-line-breaks", "latin-and-emoji"])
def test_bubble_shows_the_whole_text(app, bubble, text):
    bubble.show_text(text, "me", QPoint(600, 700), True)
    assert bubble.text == text
    assert ink(pixels(bubble.grab())) == pytest.approx(full_text_ink(bubble), rel=0.03)


def line_as_wide_as_the_wrap(bb) -> str | None:
    """Две думи на един ред, широк точно колкото мястото за текст (max_w - 24) или с пиксел по-малко."""
    fm = QFontMetrics(bb.font_)
    room = bb.max_w - 24
    for a, b, dots in product(range(4, 40), range(4, 40), range(6)):
        text = "а" * a + " " + "б" * b + "." * dots
        r = fm.boundingRect(0, 0, room, 1000, Qt.TextWordWrap, text)
        if r.height() < 2 * fm.height() and room - 1 <= r.width() <= room:
            return text
    return None


def test_bubble_does_not_clip_a_line_as_wide_as_the_wrap(app, bubble):
    """В offscreen буквите са квадратчета по 13 px и ред не може да стане точно 275–276 px; с 12 px шрифт може.
    С истинския Segoe UI това се случва при около 3% от многоредовите балончета (мерено отделно с 3000 изречения)."""
    bubble.font_.setPixelSize(12)
    text = line_as_wide_as_the_wrap(bubble)
    if text is None:
        pytest.skip("с този шрифт не може да се нагласи ред, широк точно колкото мястото")
    bubble.show_text(text, "me", QPoint(600, 700), True)
    assert ink(pixels(bubble.grab())) == pytest.approx(full_text_ink(bubble), rel=0.03)     # втората дума се губи


def test_bubble_stays_at_least_three_and_a_half_seconds(app, bubble):
    bubble.show_text("Да.", "me", QPoint(600, 600), True)
    assert bubble.timer.isActive() and bubble.timer.isSingleShot()
    assert 3500 <= bubble.timer.interval() <= 6000


def test_bubble_stays_longer_for_longer_text(app, bubble):
    intervals = []
    for n in (60, 200, 400):
        bubble.show_text(TEXT_400[:n], "me", QPoint(600, 700), True)
        intervals.append(bubble.timer.interval())
    assert intervals == sorted(intervals) and intervals[1] > intervals[0]
    assert 20_000 <= intervals[2] <= 45_000                    # 400 знака се четат за половин минута


def test_bubble_hides_itself_when_time_is_up(app, bubble):
    bubble.show_text("Готово!", "me", QPoint(600, 600), True)
    assert bubble.isVisible()
    bubble.timer.timeout.emit()
    assert not bubble.isVisible()


def test_new_bubble_replaces_the_old_one(app, bubble):
    bubble.show_text(TEXT_400, "me", QPoint(600, 700), True)
    long_wait, tall = bubble.timer.interval(), bubble.height()
    bubble.show_text("пусни музика", "you", QPoint(600, 700), True)
    assert bubble.isVisible() and (bubble.text, bubble.who) == ("пусни музика", "you")
    assert bubble.timer.isActive() and bubble.timer.interval() < long_wait and bubble.height() < tall


EDGES = [
    # (случай, къде е главата ѝ като дял от екрана, подравняване вдясно)
    ("left-edge-right-aligned", (0.0, 0.6), True),
    ("right-edge-left-aligned", (1.0, 0.6), False),
    ("top-left-corner", (0.0, 0.0), True),
    ("top-right-corner", (1.0, 0.0), False),
    ("top-middle", (0.5, 0.02), True),
    ("bottom-right-corner", (1.0, 1.0), True),
    ("off-screen", (-0.5, -0.5), False),
]


@pytest.mark.parametrize("where,right", [c[1:] for c in EDGES], ids=[c[0] for c in EDGES])
def test_bubble_near_screen_edges_stays_on_screen(app, bubble, where, right):
    g = screen_area()
    anchor = QPoint(int(g.left() + where[0] * (g.width() - 1)), int(g.top() + where[1] * (g.height() - 1)))
    bubble.show_text(SENTENCE.strip(), "me", anchor, right)
    assert g.left() <= bubble.x() and bubble.x() + bubble.width() - 1 <= g.right()
    assert bubble.y() >= g.top()
    assert bubble.y() + bubble.height() - 1 <= max(g.bottom(), g.top() + bubble.height() + 8)


@PROP
@given(fx=st.floats(-0.3, 1.3), fy=st.floats(-0.3, 1.0), words=st.lists(st.sampled_from(WORDS), min_size=1, max_size=45),
       right=st.booleans(), who=st.sampled_from(["me", "you"]))
def test_bubble_lands_on_screen_for_any_text_and_place(app, fx, fy, words, right, who):
    g = screen_area()
    bb = ui.Bubble()
    try:
        anchor = QPoint(int(g.left() + fx * g.width()), int(g.top() + fy * g.height()))
        bb.show_text(" ".join(words), who, anchor, right)
        assert bb.isVisible() and 28 <= bb.width() <= bb.max_w
        assert g.left() <= bb.x() and bb.x() + bb.width() - 1 <= g.right() and bb.y() >= g.top()
        if anchor.y() - bb.height() >= g.top() + 4:
            assert bb.y() + bb.height() == anchor.y()          # има място → стои точно над главата
        assert bb.timer.isActive() and bb.timer.interval() >= 3500
    finally:
        bb.timer.stop()
        bb.close()


BUBBLE_FLAGS = [("transparent-for-input", Qt.WindowTransparentForInput), ("no-focus", Qt.WindowDoesNotAcceptFocus),
                ("on-top", Qt.WindowStaysOnTopHint), ("frameless", Qt.FramelessWindowHint)]


@pytest.mark.parametrize("flag", [c[1] for c in BUBBLE_FLAGS], ids=[c[0] for c in BUBBLE_FLAGS])
def test_bubble_window_flag(app, bubble, flag):
    assert bubble.windowFlags() & flag
    bubble.show_text("Здравей!", "me", QPoint(600, 600), True)
    bubble.hide()
    bubble.show_text("Пак съм тук.", "you", QPoint(200, 600), False)
    assert bubble.windowFlags() & flag                         # и след показване/скриване


def test_bubble_never_takes_focus(app, bubble, activations):
    assert bubble.windowType() == Qt.Tool                      # без бутон в лентата със задачи
    assert bubble.testAttribute(Qt.WA_ShowWithoutActivating) and bubble.testAttribute(Qt.WA_TranslucentBackground)
    assert bubble.focusPolicy() == Qt.NoFocus
    bubble.show_text("Здравей!", "me", QPoint(600, 600), True)
    assert QApplication.focusWidget() is None
    assert activations == [bubble]                             # при всяко показване иска WS_EX_NOACTIVATE


TAILS = [
    pytest.param(200, True, "Да?", id="right-side"),
    pytest.param(-200, False, "Да?", id="left-side"),
    pytest.param(200, True, TEXT_400, id="right-side-wide"),
    pytest.param(-200, False, TEXT_400, id="left-side-wide"),
    pytest.param(30, True, TEXT_400, id="just-right-of-centre"),
]


@pytest.mark.parametrize("offset,right,text", TAILS)
def test_bubble_tail_points_at_her(app, bubble, offset, right, text):
    g = screen_area()
    anchor = QPoint(g.center().x() + offset, g.bottom() - 60)
    bubble.show_text(text, "me", anchor, right)
    assert abs(tail_tip_x(bubble) - anchor.x()) <= 15


# ======================================================================= Overlay: устройство и вид


def test_overlay_minimal_config(make):
    cfg = {}
    ov = make(cfg=cfg, keep_timers=True)
    assert cfg["side"] == "right"                              # попълва страната по подразбиране
    assert ov.scale == 1.0 and ov.label_h == ui.LABEL_H and ov.sprites.ok
    assert ov.sprites.ok and "idle" in ov.sprites.frames        # героят по подразбиране (Сора) е с кадри
    assert ov.anim.isActive() and ov.anim.interval() == 50     # 20 кадъра в секунда
    assert ov.wander_timer.isActive() and ov.wander_timer.isSingleShot()
    assert 45_000 <= ov.wander_timer.interval() <= 150_000
    assert not ov.fs_timer.isActive()                          # няма кой да каже има ли игра на цял екран
    assert not ov.isVisible()


def test_overlay_with_shipped_defaults(make):
    cfg = dict(DEFAULTS)
    ov = make(cfg=cfg)
    assert ov.sprites.ok and {"idle", "talk"} <= set(ov.sprites.frames)
    assert ov.accent == QColor(DEFAULTS["accent"]) and ov.label_h == ui.LABEL_H
    assert json.loads(json.dumps(cfg, ensure_ascii=False)) == cfg      # настройките остават годни за запис
    assert_in_corner(ov, ov._geom(), DEFAULTS["side"])


OVERLAY_FLAGS = [("frameless", Qt.FramelessWindowHint, True), ("on-top", Qt.WindowStaysOnTopHint, True),
                 ("no-focus", Qt.WindowDoesNotAcceptFocus, True), ("clickable", Qt.WindowTransparentForInput, False)]


@pytest.mark.parametrize("flag,wanted", [c[1:] for c in OVERLAY_FLAGS], ids=[c[0] for c in OVERLAY_FLAGS])
def test_overlay_window_flag(make, flag, wanted):
    ov = make()
    assert bool(ov.windowFlags() & flag) is wanted
    ov.show()
    ov.set_user_visible(False)
    ov.set_user_visible(True)
    ov.set_state("listening")
    assert bool(ov.windowFlags() & flag) is wanted             # и след криене и показване


def test_overlay_never_takes_focus(make):
    ov = make()
    assert ov.windowType() == Qt.Tool                          # без бутон в лентата със задачи
    assert ov.testAttribute(Qt.WA_ShowWithoutActivating) and ov.testAttribute(Qt.WA_TranslucentBackground)
    assert ov.focusPolicy() == Qt.NoFocus
    ov.show()
    ov.say("Здрасти", "me")
    click(ov)
    assert QApplication.focusWidget() is None


def test_windows_ask_not_to_be_activated_on_every_show(make, activations):
    ov = make()
    ov.show()
    assert activations == [ov]
    ov.say("Здрасти", "me")
    assert activations[-1] is ov.bubble
    ov.set_user_visible(False)
    ov.set_user_visible(True)
    assert activations.count(ov) >= 2


@pytest.mark.parametrize("show_name", [True, False], ids=["label", "no-label"])
@pytest.mark.parametrize("scale", SCALES + (1.3,))             # 1.3 е примерът от README
def test_overlay_size_follows_scale_and_label(make, scale, show_name):
    ov = make(scale=scale, show_name=show_name)
    label = ui.LABEL_H if show_name else 0
    assert (ov.width(), ov.height()) == (int(ui.W * scale), int((ui.H + label) * scale))
    assert ov.minimumSize() == ov.maximumSize() == ov.size()   # не може да се разтяга
    twin = make(scale=scale, show_name=not show_name)
    assert abs(abs(ov.height() - twin.height()) - ui.LABEL_H * scale) <= 1     # табелката добавя своята височина
    assert_in_corner(ov, ov._geom(), "right")


@pytest.mark.parametrize("scale", SCALES)
@pytest.mark.parametrize("character", ["pixie", "нарисувана"], ids=["pixie", "code-drawn"])
def test_overlay_paints_character_and_label(make, character, scale):
    ov = make(character=character, scale=scale, name="Сора")
    assert ov.sprites.ok is (character != "нарисувана")
    a = pixels(ov.grab())
    assert a.shape[:2] == (ov.height(), ov.width())
    split = int(ui.LABEL_H * scale)
    assert (a[split:, :, 3] > 0).sum() > 6000 * scale * scale  # героят
    assert (a[:split, :, 3] > 0).sum() > 800 * scale * scale   # и табелката над него
    lowest = np.flatnonzero((a[:, :, 3] > 40).any(axis=1))[-1]
    assert ov.height() - lowest <= 14 * scale                  # стъпила е на долния край (под табелката, не върху нея)
    assert ov.frames_drawn == 1


def test_overlay_without_label_starts_at_the_top(make):
    with_label, without = make(name="Сора"), make(name="Сора", show_name=False)
    a, b = pixels(with_label.grab()), pixels(without.grab())
    dark_pill = lambda rows: int(((rows[:, :, 3] > 150) & (rows[:, :, :3].max(axis=2) < 60)).sum())
    assert dark_pill(a[2:20]) > 500 and dark_pill(b[2:20]) < 50        # тъмната табелка я има само в първото
    assert a.shape[0] - b.shape[0] == ui.LABEL_H


def test_overlay_label_shows_current_name(make):
    ov = make(name="Сора")
    before = pixels(ov.grab())[: ui.LABEL_H]
    ov.cfg["name"] = "Ая"                                      # името се чете при всяко рисуване
    after = pixels(ov.grab())[: ui.LABEL_H]
    assert (after[:, :, 3] > 0).sum() < (before[:, :, 3] > 0).sum()


@pytest.mark.parametrize("character,state,dozing,effect", [
    ("pixie", "idle", False, None), ("pixie", "talking", False, None), ("pixie", "thinking", False, None),
    ("pixie", "listening", False, "waves"), ("pixie", "sleeping", False, "zzz"), ("pixie", "idle", True, "zzz"),
], ids=["idle", "talking", "thinking", "listening", "sleeping", "dozing"])
def test_overlay_effects_over_sprites(make, monkeypatch, character, state, dozing, effect):
    """Вълничките се рисуват винаги, когато слуша (и с кадър „слуша“); z-z-z – когато спи или е задрямала."""
    drawn = []
    monkeypatch.setattr(ui, "draw_zzz", lambda p, lk: drawn.append("zzz"))
    monkeypatch.setattr(ui, "draw_listen_waves", lambda p, lk: drawn.append("waves"))
    ov = make(character=character)
    ov.look.state, ov.look.dozing = state, dozing
    ov.grab()
    assert drawn == ([effect] if effect else [])


def test_overlay_draws_frames_when_present_else_code(make, monkeypatch):
    calls = []
    monkeypatch.setattr(ui, "draw_sprite", lambda p, pm, flip, lk, base_h=None: calls.append(("sprite", base_h)))
    monkeypatch.setattr(ui, "draw_pixie", lambda p, lk: calls.append(("code", None)))
    with_art, without = make(character="pixie"), make(character="нарисувана")
    with_art.grab()
    without.grab()
    assert calls == [("sprite", with_art.sprites.base_h), ("code", None)]


def test_overlay_repaints_only_while_visible(app, make, clock):
    ov = make()
    ov.tick()
    app.processEvents()
    assert ov.frames_drawn == 0                                # скрита → не хаби време за рисуване
    ov.show()
    app.processEvents()
    app.processEvents()
    shown = ov.frames_drawn
    assert shown >= 1
    clock.advance(TICK)
    ov.tick()
    app.processEvents()
    assert ov.frames_drawn == shown + 1
    ov.set_user_visible(False)
    ov.tick()
    app.processEvents()
    assert ov.frames_drawn == shown + 1


# ======================================================================= Overlay: място и ходене


@pytest.mark.parametrize("side,scale", [("left", 1.0), ("right", 1.0), ("left", 2.0), ("right", 0.5)])
def test_place_puts_her_in_the_bottom_corner(make, side, scale):
    ov = make(side="left" if side == "right" else "right", scale=scale)
    ov.place(side)
    assert ov.cfg["side"] == side and ov.home_x == ov.x()
    assert_in_corner(ov, ov._geom(), side)


@pytest.mark.parametrize("side,expected", [("left", "left"), ("right", "right"), (None, "right")],
                         ids=["left", "right", "not-set"])
def test_constructor_honours_configured_side(make, side, expected):
    cfg = {"wander": False}
    if side:
        cfg["side"] = side
    ov = make(cfg=cfg)
    assert cfg["side"] == expected
    assert_in_corner(ov, ov._geom(), expected)


@pytest.mark.parametrize("start,order,end", [
    ("right", "left", "left"), ("left", "right", "right"), ("right", "other", "left"), ("left", "other", "right"),
    ("right", "right", "right"), ("left", "left", "left"),
], ids=["to-left", "to-right", "other-from-right", "other-from-left", "already-right", "already-left"])
def test_go_side_walks_to_that_corner(make, clock, start, order, end):
    ov = make(side=start)
    x0, y0 = ov.x(), ov.y()
    ov.go_side(order)
    assert ov.cfg["side"] == end                               # страната се знае веднага
    if end != start:
        assert ov.look.walking and ov.look.walk_dir == (1 if end == "right" else -1)
    xs = walk_until_done(ov, clock)
    assert ov.walk_target is None and not ov.look.walking
    assert_in_corner(ov, ov._geom(), end)
    assert ov.y() == y0 and ov.home_x == ov.x()                # върви по земята и това става новият ѝ дом
    assert ov.pos() == make(side=end).pos()                    # точно където би я сложил place()
    if end == start:
        assert ov.x() == x0 and len(xs) <= 2                   # вече е там – не тръгва никъде


def test_go_side_other_twice_comes_back(make, clock):
    ov = make(side="right")
    home = ov.pos()
    for expected in ("left", "right"):
        ov.go_side("other")
        walk_until_done(ov, clock)
        assert ov.cfg["side"] == expected
    assert ov.pos() == home


def test_go_side_can_be_reversed_mid_walk(make, clock):
    ov = make(side="right")
    home = ov.pos()
    ov.go_side("left")
    run(ov, clock, 1.0)
    assert ov.x() < home.x() - 80
    ov.go_side("right")                                        # „а, не – върни се“
    assert ov.look.walk_dir == 1 and ov.cfg["side"] == "right"
    walk_until_done(ov, clock)
    assert ov.pos() == home


@pytest.mark.parametrize("dx", [-300, -5, 0, 5, 300])
def test_walk_to_arrives_exactly(make, clock, dx):
    ov = make()
    ov.move(350, ov.y())
    target = 350 + dx
    ov.walk_to(target)
    assert ov.look.walking and ov.walk_target == target
    if dx:
        assert ov.look.walk_dir == (1 if dx > 0 else -1)
    xs = walk_until_done(ov, clock)
    assert xs[-1] == target and ov.walk_target is None and not ov.look.walking
    steps = np.diff(xs)
    assert (steps >= 0).all() if dx >= 0 else (steps <= 0).all()       # не се връща назад
    assert np.abs(steps).max() <= 140 * TICK + 1                       # без скокове (≈140 px/s)
    assert len(steps) <= abs(dx) / (140 * TICK - 1) + 2                # и без мотаене


def test_walking_shows_as_walking_and_stops(make, clock):
    ov = make(side="right")
    ov.go_side("left")
    run(ov, clock, 0.5)
    assert ov.look.walking and ov.look.bob() <= 0              # подскача, докато върви
    walk_until_done(ov, clock)
    run(ov, clock, 0.5)
    assert not ov.look.walking and ov.walk_target is None and ov.cfg["side"] == "left"


def test_tick_after_long_freeze_does_not_teleport(make, clock):
    """Голямо dt (компютърът е спал, главната нишка е била заета): анимацията и ходенето не прескачат напред."""
    ov = make(side="right")
    ov.go_side("left")
    x0, t0 = ov.x(), ov.look.t
    clock.advance(3600)
    ov.tick()
    assert ov.look.t - t0 == pytest.approx(0.2)                # най-много една пета секунда наведнъж
    assert 0 < x0 - ov.x() <= 28 and ov.walk_target is not None


def test_tick_without_time_passing_changes_nothing(make, clock):
    ov = make(side="right")
    ov.go_side("left")
    x0, t0 = ov.x(), ov.look.t
    for _ in range(5):
        ov.tick()
    assert (ov.x(), ov.look.t) == (x0, t0) and ov.walk_target is not None


def test_restore_pos_puts_her_back(make):
    ov = make(pos=[200, 300])
    assert (ov.x(), ov.y(), ov.home_x) == (200, 300, 200)


@pytest.mark.parametrize("pos", [[5000, 300], [-5000, 300], [300, 5000], [300, -5000]],
                         ids=["far-right", "far-left", "far-below", "far-above"])
def test_restore_pos_ignores_places_outside_any_screen(make, pos):
    """Запомненото място е на монитор, който вече го няма → стои си в ъгъла."""
    ov, home = make(pos=pos), make()
    assert ov.pos() == home.pos() and ov.home_x == home.home_x


@pytest.mark.parametrize("pos", [None, "200,300", [], [200], [1, 2, 3], {"x": 1, "y": 2}],
                         ids=["none", "text", "empty", "one-number", "three-numbers", "dict"])
def test_restore_pos_ignores_malformed_setting(make, pos):
    ov, home = make(pos=pos), make()
    assert ov.pos() == home.pos()


def test_restore_pos_accepts_tuple_and_fractions(make):
    ov = make(pos=(200.7, 300.2))
    assert (ov.x(), ov.y()) == (200, 300)


def test_restore_pos_judges_by_her_centre(make):
    probe = make()
    g = QApplication.primaryScreen().geometry()
    half = probe.width() // 2
    barely_in = make(pos=[g.right() - half, 300])              # центърът е на последния пиксел от екрана
    barely_out = make(pos=[g.right() - half + 1, 300])
    hanging_left = make(pos=[g.left() - half + 5, 300])        # наполовина извън екрана, но центърът е вътре
    assert barely_in.x() == g.right() - half
    assert barely_out.pos() == probe.pos()
    assert hanging_left.x() == g.left() - half + 5


@PROP
@given(x=st.integers(-2500, 2500), y=st.integers(-2500, 2500))
def test_restore_pos_any_point(make, x, y):
    """Каквото и да е запомнено: ако центърът ѝ е върху екран – връща се точно там, иначе си стои в ъгъла."""
    ov = make(pos=[x, y])
    centre = QPoint(x + ov.width() // 2, y + ov.height() // 2)
    if QApplication.screenAt(centre) is not None:
        assert (ov.x(), ov.y(), ov.home_x) == (x, y, x)
    else:
        home = make()
        assert ov.pos() == home.pos() and ov.home_x == home.home_x
    assert ov.cfg["pos"] == [x, y]                             # самата настройка не се пипа


@pytest.mark.parametrize("share,side", [(0.1, "left"), (0.45, "left"), (0.55, "right"), (0.9, "right")])
def test_remember_pos_records_place_and_half(make, share, side):
    ov = make(side="left" if side == "right" else "right")
    g = ov._geom()
    ov.move(int(g.left() + share * g.width() - ov.width() / 2), 123)
    ov.remember_pos()
    assert ov.cfg["pos"] == [ov.x(), 123] and all(type(v) is int for v in ov.cfg["pos"])
    assert ov.cfg["side"] == side                              # страната е половината на екрана, в която е


def test_remembered_place_survives_restart(make):
    ov = make()
    g0 = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g0)
    drag(ov, g0 - QPoint(260, 140))
    release(ov, g0 - QPoint(260, 140))
    saved = json.loads(json.dumps(ov.cfg))                     # както го пази settings.json
    again = make(cfg=saved)
    assert again.pos() == ov.pos() and again.home_x == ov.x() and saved["side"] == ov.cfg["side"]


# ======================================================================= Overlay: монитори


@pytest.mark.parametrize("which", ["next", "prev", "2", "3", "0", "-1", "abc", "", "None", "1.5"],
                         ids=["next", "prev", "2", "3", "0", "minus-1", "abc", "empty", "None", "fraction"])
def test_go_monitor_with_one_screen_stays_put(make, which):
    """С един монитор няма къде да иде: нищо не се мести, не се запомня и разходката не се прекъсва."""
    ov = make()
    ov.move(300, 200)
    ov.walk_to(100)
    before = (ov.pos(), dict(ov.cfg), ov.walk_target, ov.look.walking)
    ov.go_monitor(which)
    assert (ov.pos(), dict(ov.cfg), ov.walk_target, ov.look.walking) == before
    assert not ov.look.waving and not ov.look.happy


@pytest.mark.parametrize("which", ["1", "main"])
@pytest.mark.parametrize("side", ["left", "right"])
def test_go_monitor_first_or_main_returns_to_her_corner(make, which, side):
    ov = make(side=side)
    ov.move(300, 200)
    ov.walk_to(100)
    ov.go_monitor(which)
    assert_in_corner(ov, ov._geom(), side)
    assert ov.walk_target is None and not ov.look.walking      # пристигнала е – не върви повече
    assert ov.cfg["pos"] == [ov.x(), ov.y()] and ov.cfg["side"] == side and ov.home_x == ov.x()
    assert ov.look.waving and ov.look.happy                    # маха от новото място


def test_screens_are_ordered_left_to_right(desk, make):
    ov = make()
    assert ov.screens() == [desk["left"], desk["main"], desk["right"]]


HOPS = [
    # (откъде, команда, къде трябва да се озове)
    ("main", "next", "right"), ("right", "next", "left"), ("left", "next", "main"),
    ("main", "prev", "left"), ("left", "prev", "right"),
    ("right", "main", "main"), ("left", "main", "main"),
    ("main", "1", "left"), ("left", "2", "main"), ("main", "3", "right"),
    ("main", "9", "right"), ("right", "0", "left"),
]


@pytest.mark.parametrize("start,which,end", HOPS, ids=[f"{a}-{w}" for a, w, _ in HOPS])
def test_go_monitor_between_three_screens(desk, make, start, which, end):
    ov = make(side="right")
    g0 = desk[start].availableGeometry()
    ov.move(g0.right() - ov.width() - 12, g0.bottom() - ov.height() + 2)
    ov.walk_to(ov.x() - 50)
    ov.go_monitor(which)
    assert_in_corner(ov, desk[end].availableGeometry(), "right")
    assert ov.walk_target is None and not ov.look.walking
    assert ov.cfg["pos"] == [ov.x(), ov.y()] and ov.cfg["side"] == "right" and ov.home_x == ov.x()
    assert ov.look.waving and ov.look.happy


@pytest.mark.parametrize("which", ["abc", "", "1.5", "втория"], ids=["abc", "empty", "fraction", "word"])
def test_go_monitor_garbage_is_ignored_with_several_screens(desk, make, which):
    ov = make(side="right")
    before = (ov.pos(), dict(ov.cfg))
    ov.go_monitor(which)
    assert (ov.pos(), dict(ov.cfg)) == before and not ov.look.waving


def test_go_monitor_keeps_her_on_the_left_side(desk, make):
    ov = make(side="left")
    ov.go_monitor("next")
    assert_in_corner(ov, desk["right"].availableGeometry(), "left")
    assert ov.cfg["side"] == "left"


def test_restore_pos_on_a_second_monitor(desk, make):
    on_right = make(pos=[3000, 700])
    assert (on_right.x(), on_right.y(), on_right.home_x) == (3000, 700, 3000)
    in_the_gap = make(pos=[-700, -400])                        # над левия монитор няма нищо
    assert_in_corner(in_the_gap, desk["main"].availableGeometry(), "right")


def test_bubble_appears_on_her_monitor(desk, make):
    ov = make(pos=[-700, 500])
    ov.show()
    ov.say("Здравей от левия монитор!", "me")
    assert desk["left"].availableGeometry().contains(ov.bubble.geometry())
    assert ov.bubble.y() + ov.bubble.height() <= ov.y() + ui.LABEL_H


def test_go_side_stays_on_her_monitor(desk, make, clock):
    ov = make(side="right")
    ov.go_monitor("next")                                      # на десния монитор
    ov.go_side("left")
    walk_until_done(ov, clock, limit=5000)
    assert_in_corner(ov, desk["right"].availableGeometry(), "left")


def test_wander_stays_on_her_monitor(desk, make, monkeypatch):
    ov = make(side="left", wander=True)
    ov.go_monitor("next")
    ov.show()
    g = desk["right"].availableGeometry()
    for frac in (0.0, 0.5, 1.0):
        monkeypatch.setattr(ui, "random", Dice(0.1, frac))
        ov.walk_target, ov.look.walking = None, False
        ov.wander()
        assert g.left() <= ov.walk_target and ov.walk_target + ov.width() - 1 <= g.right()


# ======================================================================= Overlay: цял екран и скриване


@pytest.mark.parametrize("check", ["no", "yes", "raises"])
@pytest.mark.parametrize("was_auto_hidden", [False, True], ids=["was-shown", "was-auto-hidden"])
@pytest.mark.parametrize("user_hidden", [False, True], ids=["user-shows", "user-hides"])
def test_fullscreen_matrix(make, user_hidden, was_auto_hidden, check):
    """Вижда се само ако потребителят не я е скрил И няма игра на цял екран. Проверка, която гърми, значи „няма игра“."""
    answer = {"value": was_auto_hidden}

    def checker(hwnd):
        if answer["value"] == "raises":
            raise OSError("няма достъп до прозореца")
        return answer["value"]

    ov = make(hide_in_fullscreen=True, fullscreen_check=checker)
    ov.show()
    ov.check_fullscreen()
    assert ov.auto_hidden is was_auto_hidden
    ov.set_user_visible(not user_hidden)
    answer["value"] = {"no": False, "yes": True, "raises": "raises"}[check]
    ov.check_fullscreen()
    fullscreen = check == "yes"
    assert ov.auto_hidden is fullscreen and ov.user_hidden is user_hidden
    assert ov.isVisible() is (not user_hidden and not fullscreen)


def test_user_hide_outlives_the_game(make):
    game = {"on": True}
    ov = make(hide_in_fullscreen=True, fullscreen_check=lambda hwnd: game["on"])
    ov.show()
    ov.check_fullscreen()
    ov.set_user_visible(False)
    game["on"] = False
    ov.check_fullscreen()
    assert not ov.isVisible()                                  # играта свърши, но потребителят я беше скрил
    ov.set_user_visible(True)
    assert ov.isVisible()


def test_show_request_during_game_waits_for_it_to_end(make):
    game = {"on": True}
    ov = make(hide_in_fullscreen=True, fullscreen_check=lambda hwnd: game["on"])
    ov.show()
    ov.set_user_visible(False)
    ov.check_fullscreen()
    ov.set_user_visible(True)                                  # „покажи се“ по време на игра
    assert not ov.isVisible()
    game["on"] = False
    ov.check_fullscreen()
    assert ov.isVisible()


def test_bubble_leaves_with_her_and_does_not_pop_back(make):
    game = {"on": False}
    ov = make(hide_in_fullscreen=True, fullscreen_check=lambda hwnd: game["on"])
    ov.show()
    ov.say("Нещо важно", "me")
    assert ov.bubble.isVisible()
    game["on"] = True
    ov.check_fullscreen()
    assert not ov.isVisible() and not ov.bubble.isVisible()
    game["on"] = False
    ov.check_fullscreen()
    assert ov.isVisible() and not ov.bubble.isVisible()


@pytest.mark.parametrize("state", ["listening", "thinking", "talking"])
@pytest.mark.parametrize("cause", ["user", "fullscreen"])
def test_hidden_stays_hidden_whatever_she_does(make, cause, state):
    ov = make(hide_in_fullscreen=True, fullscreen_check=lambda hwnd: cause == "fullscreen")
    ov.show()
    ov.set_user_visible(cause != "user")
    ov.check_fullscreen()
    ov.set_state(state)
    ov.set_mouth(0.6)
    ov.say("Тук ли си?", "me")
    ov.go_side("other")
    ov.set_state("pout")
    assert not ov.isVisible() and not ov.bubble.isVisible()


def test_fullscreen_answer_can_be_any_truthy_value(make):
    answer = {}
    ov = make(hide_in_fullscreen=True, fullscreen_check=lambda hwnd: answer["value"])
    ov.show()
    for value, hidden in ((1, True), (0, False), ("да", True), ("", False), ([0], True), (None, False)):
        answer["value"] = value
        ov.check_fullscreen()
        assert ov.auto_hidden is hidden and ov.isVisible() is (not hidden), repr(value)


def test_fullscreen_check_gets_her_window_id(make):
    seen = []
    ov = make(hide_in_fullscreen=True, fullscreen_check=lambda hwnd: seen.append(hwnd))
    ov.show()
    ov.check_fullscreen()
    assert len(seen) == 1 and type(seen[0]) is int and seen[0] == int(ov.winId())
    assert ov.isVisible()


def test_check_fullscreen_without_checker_is_harmless(make):
    ov = make(hide_in_fullscreen=True)
    ov.show()
    ov.check_fullscreen()
    assert ov.isVisible() and ov.auto_hidden is False


@pytest.mark.parametrize("wanted,checker,runs", [(True, True, True), (None, True, True), (True, False, False),
                                                 (False, True, False), (False, False, False)],
                         ids=["on", "default-on", "no-checker", "switched-off", "nothing"])
def test_fullscreen_timer_runs_only_when_wanted_and_possible(make, wanted, checker, runs):
    cfg = {"side": "right", "wander": False}
    if wanted is not None:
        cfg["hide_in_fullscreen"] = wanted
    ov = make(cfg=cfg, fullscreen_check=(lambda hwnd: False) if checker else None, keep_timers=True)
    assert ov.fs_timer.isActive() is runs
    if runs:
        assert 500 <= ov.fs_timer.interval() <= 3000           # поглежда през секунда-две


# ======================================================================= Overlay: разходки


@pytest.mark.parametrize("why", ["listening", "thinking", "talking", "sleeping", "user-hidden", "fullscreen",
                                 "never-shown", "switched-off", "already-walking"])
def test_wander_does_nothing_when(make, monkeypatch, why):
    """Разхожда се само когато е в покой и се вижда (и не върви вече нанякъде)."""
    ov = make(wander=why != "switched-off", hide_in_fullscreen=True, fullscreen_check=lambda hwnd: why == "fullscreen")
    if why != "never-shown":
        ov.show()
    if why in STATES:
        ov.set_state(why)
    if why == "user-hidden":
        ov.set_user_visible(False)
    if why == "fullscreen":
        ov.check_fullscreen()
    if why == "already-walking":
        ov.walk_to(ov.x() - 100)
    target = ov.walk_target
    for roll in (0.1, 0.5, 0.9):                               # и трите ѝ хрумвания: разходка, махане, оглеждане
        monkeypatch.setattr(ui, "random", Dice(roll))
        ov.look.look_target = 0.0
        ov.wander()
        assert ov.walk_target == target and ov.look.look_target == 0.0
        assert not ov.look.waving and not ov.look.happy
    assert ov.wander_timer.isActive()                          # но пак ще ѝ хрумне по-късно


@pytest.mark.parametrize("roll,idea", [(0.1, "walk"), (0.5, "wave"), (0.9, "look")])
def test_wander_picks_one_idea(make, monkeypatch, roll, idea):
    ov = make(wander=True)
    ov.show()
    monkeypatch.setattr(ui, "random", Dice(roll))
    ov.wander()
    assert (ov.walk_target is not None) is (idea == "walk") and ov.look.walking is (idea == "walk")
    assert ov.look.waving is (idea == "wave") and ov.look.happy is (idea == "wave")
    assert (ov.look.look_target != 0.0) is (idea == "look")
    assert ov.wander_timer.isActive() and 45_000 <= ov.wander_timer.interval() <= 150_000


def test_wander_is_on_unless_switched_off(make, monkeypatch):
    ov = make(cfg={"side": "right"})                           # без ключ "wander" в настройките
    ov.show()
    monkeypatch.setattr(ui, "random", Dice(0.1))
    ov.wander()
    assert ov.walk_target is not None


def test_wander_walks_stay_near_home_and_on_screen(make, rng):
    ov = make(wander=True)
    ov.show()
    g, home, targets = ov._geom(), ov.home_x, []
    for _ in range(400):
        ov.walk_target, ov.look.walking = None, False
        ov.look.act_until = 0.0                                # седнала не тръгва – тук приемаме, че вече е станала
        ov.wander()
        if ov.walk_target is not None:
            targets.append(ov.walk_target)
    assert 100 <= len(targets) <= 220                          # около 40% от хрумванията са разходки
    assert all(abs(t - home) <= 220 for t in targets)          # не се отдалечава от дома
    assert all(g.left() <= t and t + ov.width() - 1 <= g.right() for t in targets)
    assert len(set(targets)) > 20                              # и не ходи все на едно място


@pytest.mark.parametrize("frac,offset", [(0.0, -220), (1.0, 220)], ids=["farthest-left", "farthest-right"])
def test_wander_goes_at_most_220_px_from_home(make, monkeypatch, frac, offset):
    ov = make(wander=True)
    ov.show()
    ov.move(300, ov.y())                                       # домът ѝ е по средата – има място и в двете посоки
    ov.home_x = 300
    monkeypatch.setattr(ui, "random", Dice(0.1, frac))
    ov.wander()
    assert ov.walk_target == 300 + offset


def test_wander_walks_back_home_when_away(make, monkeypatch):
    ov = make(wander=True)
    ov.show()
    home = ov.home_x
    ov.move(home - 150, ov.y())                                # отишла е на разходка
    monkeypatch.setattr(ui, "random", Dice(0.1))
    ov.wander()
    assert ov.walk_target == home and ov.look.walk_dir == 1


def test_dozing_blank_does_not_sleepwalk(make, clock, monkeypatch):
    ov = make(wander=True)
    ov.show()
    clock.advance(DOZE + 1)
    ov.tick()
    assert ov.look.dozing and ov.look.eyes_closed
    for roll in (0.1, 0.5):                                    # разходка, после махане
        monkeypatch.setattr(ui, "random", Dice(roll))
        ov.wander()
    assert ov.walk_target is None and not ov.look.walking and not ov.look.waving


# ======================================================================= Overlay: състояния, уста, балонче


@pytest.mark.parametrize("state,shows", [("listening", True), ("thinking", True), ("talking", True),
                                         ("idle", False), ("sleeping", False)])
def test_set_state_stores_it_and_shows_her_when_active(make, state, shows):
    ov = make()
    ov.set_state(state)
    assert ov.look.state == state and ov.isVisible() is shows


@pytest.mark.parametrize("state", STATES)
def test_pout_is_an_expression_on_top_of_any_state(make, clock, state):
    ov = make()
    ov.look.state = state
    visible = ov.isVisible()
    ov.set_state("pout")
    assert ov.look.state == state and ov.look.pout             # състоянието си остава
    assert ov.isVisible() is visible                           # и не я показва, ако е скрита
    run(ov, clock, 2.5)
    assert ov.look.pout
    run(ov, clock, 1.0)
    assert not ov.look.pout                                    # минава ѝ за около 3 секунди


@pytest.mark.parametrize("before,glad", [("thinking", True), ("listening", False), ("idle", False),
                                         ("sleeping", False), ("talking", False)])
def test_answering_after_thinking_makes_her_glad(make, before, glad):
    ov = make()
    ov.set_state(before)
    ov.set_state("talking")
    assert ov.look.state == "talking" and ov.look.happy is glad


def test_every_state_transition(make, clock):
    """Всичките 25 прехода: новото състояние се записва; радва се само от „мисля“ към „говоря“; всичко освен
    „покой“ се брои за случка; намусването е отделно и не се губи при смяна на състоянието."""
    for before, after in product(STATES, STATES):
        ov = make()
        ov.set_state(before)
        ov.set_state("pout")
        quiet_since = ov.last_activity
        clock.advance(1.0)
        ov.set_state(after)
        assert ov.look.state == after, (before, after)
        assert ov.look.happy is (before == "thinking" and after == "talking"), (before, after)
        assert ov.look.pout, (before, after)
        assert ov.last_activity == quiet_since + (0.0 if after == "idle" else 1.0), (before, after)
        assert ov.isVisible() is (before in STATES[1:4] or after in STATES[1:4]), (before, after)


def test_unknown_state_does_not_break_painting(make, clock):
    ov = make(character="нарисувана")
    ov.set_state("dancing")
    run(ov, clock, 0.5)
    assert (pixels(ov.grab())[:, :, 3] > 0).sum() > 8000
    ov.set_state("idle")
    assert ov.look.state == "idle"


def trigger_click(ov, monkeypatch):
    click(ov)


def trigger_answer(ov, monkeypatch):
    ov.set_state("thinking")
    ov.set_state("talking")


def trigger_monitor(ov, monkeypatch):
    ov.go_monitor("main")


def trigger_wander_wave(ov, monkeypatch):
    monkeypatch.setattr(ui, "random", Dice(0.5))
    ov.wander()


def trigger_pout(ov, monkeypatch):
    ov.set_state("pout")


MOODS = [
    # (случай, какво го предизвиква, кои изражения, колко секунди трае)
    ("click", trigger_click, ("happy",), 0.6),
    ("answer", trigger_answer, ("happy",), 0.8),
    ("new-monitor", trigger_monitor, ("happy", "waving"), 1.5),
    ("wander-wave", trigger_wander_wave, ("happy", "waving"), 1.6),
    ("pout", trigger_pout, ("pout",), 3.0),
]


@pytest.mark.parametrize("trigger,flags,seconds", [c[1:] for c in MOODS], ids=[c[0] for c in MOODS])
def test_expression_lasts_as_long_as_it_should(make, clock, monkeypatch, trigger, flags, seconds):
    ov = make(wander=True, on_click=lambda: None)
    ov.show()
    trigger(ov, monkeypatch)
    assert all(getattr(ov.look, f) for f in flags)
    run(ov, clock, seconds - 2 * TICK)
    assert all(getattr(ov.look, f) for f in flags)             # малко преди края още важи
    run(ov, clock, 4 * TICK)
    assert not any(getattr(ov.look, f) for f in flags)         # малко след края – вече не


@pytest.mark.parametrize("before,level,after", [
    ("idle", 0.0, "idle"), ("idle", 0.02, "idle"), ("idle", 0.3, "talking"), ("listening", 0.7, "talking"),
    ("thinking", 1.0, "talking"), ("talking", 0.0, "talking"), ("sleeping", 0.4, "talking"),
], ids=["silence", "noise", "speech", "while-listening", "while-thinking", "pause-in-speech", "talks-in-sleep"])
def test_set_mouth(make, before, level, after):
    """Нивото на звука движи устата; щом има говор, тя „говори“, каквото и да е правила преди."""
    ov = make()
    ov.look.state = before
    ov.set_mouth(level)
    assert ov.look.mouth == level and ov.look.state == after


@pytest.mark.parametrize("why", ["never-shown", "user-hidden", "fullscreen"])
def test_say_when_hidden_shows_no_bubble(make, clock, why):
    ov = make(hide_in_fullscreen=True, fullscreen_check=lambda hwnd: True)
    if why != "never-shown":
        ov.show()
    if why == "user-hidden":
        ov.set_user_visible(False)
    if why == "fullscreen":
        ov.check_fullscreen()
    quiet_since = ov.last_activity
    clock.advance(5)
    ov.say("Има ли някой?", "me")
    assert not ov.bubble.isVisible() and ov.bubble.text == ""
    assert ov.last_activity == quiet_since + 5                 # но се брои, че нещо се е случило (не задрямва)


@pytest.mark.parametrize("scale", [0.5, 1.0, 2.0])
@pytest.mark.parametrize("side", ["right", "left"])
def test_say_puts_bubble_above_her_head_on_her_side(make, side, scale):
    ov = make(side=side, scale=scale)
    ov.show()
    ov.say("Здравей! Аз съм Сора.", "you")
    bb = ov.bubble
    assert bb.isVisible() and (bb.text, bb.who) == ("Здравей! Аз съм Сора.", "you")
    head_x = ov.x() + ov.width() // 2
    assert bb.x() < head_x < bb.x() + bb.width()               # над главата ѝ
    assert ov.y() <= bb.y() + bb.height() <= ov.y() + ui.LABEL_H * scale       # опашката опира в горния ѝ край
    centre = bb.x() + bb.width() / 2
    assert centre < head_x if side == "right" else centre > head_x             # расте към средата на екрана
    assert screen_area().contains(bb.geometry())


def test_bubble_follows_her_while_she_walks(make, clock):
    """„Иди вляво“ → казва „Отивам!“ и тръгва: балончето трябва да върви с нея (или да се скрие)."""
    ov = make(side="right")
    ov.show()
    start = ov.x()
    ov.go_side("left")
    ov.say("Отивам!", "me")
    offset = ov.bubble.x() - ov.x()
    run(ov, clock, 2.0)
    assert ov.x() < start - 200 and ov.bubble.timer.isActive()         # тя е далеч, а балончето още „важи“
    assert not ov.bubble.isVisible() or abs((ov.bubble.x() - ov.x()) - offset) <= 60


# ======================================================================= Overlay: мишка


@pytest.mark.parametrize("dx,dy,is_drag", [(0, 0, False), (1, 1, False), (3, 0, False), (0, -3, False),
                                           (4, 0, True), (0, -4, True), (10, -10, True), (-120, -60, True)])
def test_click_or_drag_threshold(make, dx, dy, is_drag):
    """Както в Windows: трепване под 4 px е клик, от 4 px нагоре е влачене."""
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    start = ov.pos()
    g0 = ov.mapToGlobal(QPoint(50, 60))
    g1 = g0 + QPoint(dx, dy)
    press(ov, g0)
    if (dx, dy) != (0, 0):
        drag(ov, g1)
    release(ov, g1)
    if is_drag:
        assert clicks == [] and ov.pos() == start + QPoint(dx, dy)
        assert ov.cfg["pos"] == [ov.x(), ov.y()] and ov.home_x == ov.x()       # новото място се запомня
    else:
        assert clicks == [1] and ov.pos() == start and "pos" not in ov.cfg


def test_drag_in_many_small_steps_follows_the_cursor(make):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    start = ov.pos()
    g0 = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g0)
    for i in range(1, 201):                                    # 200 px наляво и 100 нагоре, пиксел по пиксел
        drag(ov, g0 + QPoint(-i, -(i // 2)))
    release(ov, g0 + QPoint(-200, -100))
    moved = ov.pos() - start
    assert abs(moved.x() + 200) <= 3 and abs(moved.y() + 100) <= 3     # изостава най-много с трепването
    assert clicks == [] and ov.cfg["pos"] == [ov.x(), ov.y()]


@pytest.mark.parametrize("to_x_share,side", [(0.15, "left"), (0.85, "right")])
def test_drag_to_a_half_sets_her_side(make, to_x_share, side):
    ov = make(side="left" if side == "right" else "right")
    g = ov._geom()
    g0 = ov.mapToGlobal(QPoint(ov.width() // 2, 60))
    g1 = QPoint(int(g.left() + to_x_share * g.width()), g0.y() - 80)
    press(ov, g0)
    drag(ov, g1)
    release(ov, g1)
    assert ov.cfg["side"] == side
    ov.show()
    ov.say("Тук ми харесва.", "me")
    centre = ov.bubble.x() + ov.bubble.width() / 2
    head_x = ov.x() + ov.width() // 2
    assert centre < head_x if side == "right" else centre > head_x     # балончето вече расте към средата


def test_drag_cancels_a_walk(make, clock):
    ov = make(side="right")
    ov.go_side("left")
    run(ov, clock, 0.5)
    g0 = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g0)
    drag(ov, g0 + QPoint(0, -200))
    assert ov.walk_target is None and not ov.look.walking      # хваната е – не върви
    release(ov, g0 + QPoint(0, -200))
    x = ov.x()
    run(ov, clock, 1.0)
    assert ov.x() == x and ov.home_x == x                      # и остава където е пусната


def test_click_after_a_drag_is_a_click_again(make):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    g0 = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g0)
    drag(ov, g0 + QPoint(-100, 0))
    release(ov, g0 + QPoint(-100, 0))
    click(ov)
    assert clicks == [1]


def test_click_makes_her_glad_and_calls_back_once(make):
    clicks = []
    ov = make(on_click=lambda: clicks.append(ov.look.happy))
    click(ov)
    assert clicks == [True]                                    # зарадва се, преди да започне да слуша


def test_double_click_does_not_move_her(app, make):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    ov.show()
    start = ov.pos()
    g0 = ov.mapToGlobal(QPoint(50, 60))
    for kind, held in ((QEvent.MouseButtonPress, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton),
                       (QEvent.MouseButtonDblClick, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton)):
        QApplication.sendEvent(ov, mouse(kind, ov, g0, Qt.LeftButton, held))
    assert clicks in ([1], [1, 1]) and ov.pos() == start and "pos" not in ov.cfg


def test_click_without_handler_is_harmless(make):
    ov = make()
    start = ov.pos()
    click(ov)
    assert ov.pos() == start and not ov.look.happy and "pos" not in ov.cfg


def test_right_click_opens_menu_at_the_cursor(make):
    menus, clicks = [], []
    ov = make(on_menu=menus.append, on_click=lambda: clicks.append(1))
    start = ov.pos()
    g0 = ov.mapToGlobal(QPoint(30, 90))
    press(ov, g0, Qt.RightButton)
    drag(ov, g0 + QPoint(80, 40), Qt.RightButton)
    release(ov, g0 + QPoint(80, 40), Qt.RightButton)
    assert menus == [g0] and type(menus[0]) is QPoint
    assert clicks == [] and ov.pos() == start and "pos" not in ov.cfg  # десният бутон не е клик и не влачи


@pytest.mark.parametrize("button,has_menu", [(Qt.RightButton, False), (Qt.MiddleButton, False), (Qt.MiddleButton, True)],
                         ids=["right-no-menu", "middle-no-menu", "middle-with-menu"])
def test_other_buttons_do_nothing(make, button, has_menu):
    """Десен бутон без меню и среден бутон (със или без меню) не правят нищо."""
    clicks, menus = [], []
    ov = make(on_click=lambda: clicks.append(1), on_menu=menus.append if has_menu else None)
    start = ov.pos()
    g0 = ov.mapToGlobal(QPoint(30, 90))
    press(ov, g0, button)
    drag(ov, g0 + QPoint(50, 50), button)
    release(ov, g0 + QPoint(50, 50), button)
    assert clicks == [] and menus == [] and ov.pos() == start


def test_mouse_move_without_holding_her_does_nothing(make):
    ov = make()
    start = ov.pos()
    g0 = ov.mapToGlobal(QPoint(50, 60))
    drag(ov, g0 + QPoint(100, 0))                              # никой не я е хванал
    press(ov, g0)
    drag(ov, g0 + QPoint(100, 0), Qt.NoButton)                 # бутонът вече не е натиснат
    assert ov.pos() == start


def test_stray_move_after_a_finished_click_does_not_drag(make):
    """Натискане, „изядено“ от затварящо се меню, не стига до нея – следващото мърдане не бива да я влачи
    със старото хващане."""
    ov = make(on_click=lambda: None)
    start = ov.pos()
    click(ov)
    drag(ov, ov.mapToGlobal(QPoint(50, 60)) + QPoint(150, -80))
    assert ov.pos() == start and "pos" not in ov.cfg


def test_click_while_walking_is_still_a_click(make, clock):
    clicks = []
    ov = make(side="right", on_click=lambda: clicks.append(1))
    ov.show()
    ov.go_side("left")
    g0 = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g0)
    run(ov, clock, 3 * TICK)                                   # докато трае кликът, тя е изминала двайсетина пиксела
    drag(ov, g0 + QPoint(1, 0))                                # ръката трепва с 1 px – това не е влачене
    release(ov, g0 + QPoint(1, 0))
    assert clicks == [1]
    assert "pos" not in ov.cfg and ov.cfg["side"] == "left"    # и не е „пусната“ на ново място


# ======================================================================= Overlay: дрямка


def test_dozes_after_fifteen_minutes_of_silence(make, clock):
    ov = make()
    ov.show()
    clock.advance(DOZE - 1)
    ov.tick()
    assert not ov.look.dozing and not ov.look.eyes_closed
    clock.advance(2)
    ov.tick()
    assert ov.look.dozing and ov.look.eyes_closed and ov.look.state == "idle"


@pytest.mark.parametrize("state", ["listening", "thinking", "talking", "sleeping"])
def test_no_doze_while_busy(make, clock, state):
    ov = make()
    ov.set_state(state)
    clock.advance(DOZE + 60)
    ov.tick()
    assert not ov.look.dozing
    assert ov.look.eyes_closed is (state == "sleeping")


@pytest.mark.parametrize("how", ["say", "listening", "thinking", "talking"])
def test_activity_wakes_her_and_restarts_the_clock(make, clock, how):
    ov = make()
    ov.show()
    clock.advance(DOZE + 1)
    ov.tick()
    assert ov.look.dozing
    if how == "say":
        ov.say("Ехо?", "you")
    else:
        ov.set_state(how)
        ov.set_state("idle")                                   # асистентът свърши и се върна в покой
    clock.advance(TICK)
    ov.tick()
    assert not ov.look.dozing
    clock.advance(DOZE + 1)
    ov.tick()
    assert ov.look.dozing                                      # и пак задрямва след нова тишина


def test_idle_signal_is_not_activity(make, clock):
    """Асистентът праща „idle“ след всяка чута фраза без името – това не бива да я държи будна."""
    ov = make()
    for _ in range(10):
        clock.advance(DOZE / 9)
        ov.set_state("idle")
        ov.tick()
    assert ov.look.dozing


def test_dozing_breathes_slowly_and_shows_zzz(make, clock, monkeypatch):
    drawn = []
    monkeypatch.setattr(ui, "draw_zzz", lambda p, lk: drawn.append(lk.dozing))
    ov = make()
    clock.advance(DOZE + 1)
    ov.tick()
    ov.grab()
    assert drawn == [True]
    asleep = ui.Look()
    asleep.state, asleep.t = "sleeping", ov.look.t
    assert ov.look.bob() == asleep.bob()                       # диша като заспала


# ======================================================================= Overlay: каквото и да ѝ се случи

EVENTS = st.one_of(
    st.tuples(st.just("state"), st.sampled_from(STATES + ("pout",))),
    st.tuples(st.just("mouth"), st.sampled_from([0.0, 0.03, 0.6])),
    st.tuples(st.just("say"), st.sampled_from(["me", "you"])),
    st.tuples(st.just("side"), st.sampled_from(["left", "right", "other"])),
    st.tuples(st.just("visible"), st.booleans()),
    st.tuples(st.just("game"), st.sampled_from([True, False, "broken"])),
    st.tuples(st.just("tick"), st.sampled_from([TICK, 1.0, 1000.0])),
    st.tuples(st.just("wander"), st.sampled_from([0.1, 0.5, 0.9])),
    st.tuples(st.just("monitor"), st.sampled_from(["next", "1", "main", "x"])),
    st.tuples(st.just("click"), st.none()),
    st.tuples(st.just("drag"), st.sampled_from([(-40, 0), (25, -30), (2, 1)])),
)


@PROP_LONG
@given(events=st.lists(EVENTS, min_size=8, max_size=40))
def test_overlay_invariants_under_any_sequence_of_events(make, clock, events):
    """Произволна поредица от сигнали, тикове, клик/влачене, игра на цял екран: вижда се точно когато не е скрита,
    балончето не виси без нея, страната е лява или дясна, „върви“ значи „има цел“, фокусът не е у нея."""
    game = {"on": False}

    def checker(hwnd):
        if game["on"] == "broken":
            raise OSError("няма достъп до прозореца")
        return game["on"]

    ov = make(wander=True, hide_in_fullscreen=True, fullscreen_check=checker, on_click=lambda: None)
    ov.show()
    flags = ov.windowFlags()
    for step, (what, arg) in enumerate(events):
        if what == "state":
            ov.set_state(arg)
        elif what == "mouth":
            ov.set_mouth(arg)
        elif what == "say":
            ov.say("Здрасти!", arg)
        elif what == "side":
            ov.go_side(arg)
        elif what == "visible":
            ov.set_user_visible(arg)
        elif what == "game":
            game["on"] = arg
            ov.check_fullscreen()
        elif what == "tick":
            clock.advance(arg)
            ov.tick()
            assert not ov.look.dozing or ov.look.state == "idle", (step, what, arg)
        elif what == "wander":
            usual, ui.random = ui.random, Dice(arg)
            try:
                ov.wander()
            finally:
                ui.random = usual
        elif what == "monitor":
            ov.go_monitor(arg)
        elif what == "click":
            click(ov)
        else:
            g0 = ov.mapToGlobal(QPoint(50, 60))
            press(ov, g0)
            drag(ov, g0 + QPoint(*arg))
            release(ov, g0 + QPoint(*arg))
        where = (step, what, arg)
        assert ov.isVisible() is not (ov.user_hidden or ov.auto_hidden), where
        assert ov.isVisible() or not ov.bubble.isVisible(), where
        assert ov.cfg["side"] in ("left", "right"), where
        assert (ov.walk_target is None) is (not ov.look.walking), where
        assert ov.look.state in STATES, where
        assert QApplication.focusWidget() is None and ov.windowFlags() == flags, where
        json.dumps(ov.cfg)                                     # настройките остават годни за запис по всяко време


# ======================================================================= Bridge: от нишките към екрана

BRIDGE = [
    # (метод, аргументи, сигнал)
    ("state", ("listening",), "sig_state"),
    ("bubble", ("Здрасти", "me"), "sig_bubble"),
    ("side", ("left",), "sig_side"),
    ("visible", (False,), "sig_visible"),
    ("quit", (), "sig_quit"),
    ("mouth", (0.5,), "sig_mouth"),
    ("level", (0.25,), "sig_level"),
    ("monitor", ("next",), "sig_monitor"),
]


@pytest.mark.parametrize("method,args,signal", BRIDGE, ids=[c[0] for c in BRIDGE])
def test_bridge_method_emits_its_signal(app, method, args, signal):
    b = ui.Bridge()
    got = []
    getattr(b, signal).connect(lambda *a: got.append(a))
    getattr(b, method)(*args)
    assert got == [args]


def test_bridge_has_the_interface_the_assistant_expects(app):
    b = ui.Bridge()
    for name in ("state", "bubble", "side", "visible", "quit", "monitor", "mouth", "level"):
        assert callable(getattr(b, name)), name


def test_bridge_monitor_number_becomes_text(app):
    b = ui.Bridge()
    got = []
    b.sig_monitor.connect(got.append)
    b.monitor(2)
    assert got == ["2"]


def test_bridge_mouth_accepts_numpy_numbers(app):
    """Говорителят смята нивото с numpy – мостът трябва да го приеме, както и обикновено число."""
    b = ui.Bridge()
    got = []
    b.sig_mouth.connect(got.append)
    for value in (np.float32(0.75), np.float64(0.5), 1):
        b.mouth(value)
    assert got == [0.75, 0.5, 1.0] and all(type(v) is float for v in got)


def slot_state(b, ov):
    b.state("thinking")
    assert ov.look.state == "thinking" and ov.isVisible()


def slot_bubble(b, ov):
    ov.show()
    b.bubble("Здрасти", "you")
    assert ov.bubble.isVisible() and (ov.bubble.text, ov.bubble.who) == ("Здрасти", "you")


def slot_side(b, ov):
    b.side("left")
    assert ov.cfg["side"] == "left" and ov.look.walking and ov.walk_target < ov.x()


def slot_visible(b, ov):
    ov.show()
    b.visible(False)
    assert not ov.isVisible() and ov.user_hidden
    b.visible(True)
    assert ov.isVisible() and not ov.user_hidden


def slot_mouth(b, ov):
    b.mouth(0.7)
    assert ov.look.mouth == pytest.approx(0.7) and ov.look.state == "talking"


def slot_monitor(b, ov):
    ov.move(300, 200)
    b.monitor("main")
    assert ov.look.waving and ov.cfg["pos"] == [ov.x(), ov.y()] and ov.x() != 300


@pytest.mark.parametrize("check", [slot_state, slot_bubble, slot_side, slot_visible, slot_mouth, slot_monitor],
                         ids=["state", "bubble", "side", "visible", "mouth", "monitor"])
def test_bridge_signal_reaches_overlay_slot(make, check):
    b = ui.Bridge()
    ov = make(bridge=b, side="right")
    check(b, ov)


def test_bridge_from_worker_thread_is_delivered_in_gui_thread(app, make):
    """Асистентът вика моста от своята нишка: нищо не се изпълнява там – чака реда си в главната нишка."""
    b = ui.Bridge()
    ov = make(bridge=b)
    ov.show()

    def worker():
        b.state("thinking")
        b.bubble("от друга нишка", "me")
        b.side("left")

    t = threading.Thread(target=worker)
    t.start()
    t.join(5)
    assert not t.is_alive()
    assert ov.look.state == "idle" and ov.bubble.text == "" and ov.walk_target is None     # още чакат на опашката
    app.processEvents()
    assert ov.look.state == "thinking" and ov.bubble.text == "от друга нишка" and ov.cfg["side"] == "left"


# ======================================================================= иконата и менюто до часовника


def test_tray_icon_is_a_round_badge(app):
    icon = ui.tray_icon()
    assert not icon.isNull()
    a = pixels(icon.pixmap(64, 64))
    assert a.shape[:2] == (64, 64)
    assert a[32, 32, 3] == 255 and a[0, 0, 3] == 0 and a[63, 63, 3] == 0        # кръгче върху прозрачно
    assert 0.5 < (a[:, :, 3] > 0).mean() < 0.9


def test_tray_icon_prefers_a_picture_when_there_is_one(app, tmp_path, monkeypatch):
    (tmp_path / "frames").mkdir()
    img = QImage(32, 32, QImage.Format_ARGB32)
    img.fill(QColor(230, 20, 20))
    assert img.save(str(tmp_path / "frames" / "icon.png"))
    monkeypatch.setattr(ui, "ART", tmp_path)
    a = pixels(ui.tray_icon().pixmap(32, 32))
    assert tuple(a[0, 0]) == (230, 20, 20, 255) and tuple(a[16, 16]) == (230, 20, 20, 255)


MENUS = [
    ("plain", ["Едно", "Две"]),
    ("like-the-app", ["Слушай ме сега", "Спри микрофона", "-", "Иди вляво", "Иди вдясно", "Скрий се", "Покажи се",
                      "-", "Изход"]),
    ("separators-at-the-ends", ["-", "Само това", "-"]),
    ("double-separator", ["А", "-", "-", "Б"]),
    ("empty", []),
]


@pytest.mark.parametrize("labels", [c[1] for c in MENUS], ids=[c[0] for c in MENUS])
def test_build_menu_keeps_order_and_separators(app, labels):
    called = []
    menu = ui.build_menu(None, [(text, None if text == "-" else recorder(called, text)) for text in labels])
    assert isinstance(menu, QMenu) and menu_labels(menu) == labels
    assert called == [] and not menu.isVisible()               # нищо не се вика и не се показва само
    for action in menu.actions():
        if not action.isSeparator():
            action.trigger()
    assert called == [text for text in labels if text != "-"]  # всяко действие вика само своята функция, по веднъж


def test_build_menu_belongs_to_its_parent(make):
    ov = make()
    menu = ui.build_menu(ov, [("Изход", lambda: None)])
    assert menu.parentWidget() is ov and not menu.isVisible()
    assert ui.build_menu(None, []).parent() is None


# ----------------------------------------------------------------------- как изглежда менюто

MENU_APP = [("Слушай ме сега", "listen"), ("Заспи (затвори микрофона)", "sleep"), ("Спри микрофона", "mic_off"),
            ("-", None), ("Иди вляво", "left"), ("Скрий се", "hide"), ("-", None), ("Изход", "quit")]


def app_menu(header=("Сора", "Слуша те", "on"), face=None):
    rows = [(text, None) if text == "-" else (text, lambda: None, icon) for text, icon in MENU_APP]
    menu = ui.build_menu(None, rows, header=header, face=face)
    menu.resize(menu.sizeHint())
    return menu


def icon_pixels(kind: str):
    img = QImage(48, 48, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    ui.draw_menu_icon(p, kind, QRectF(16, 16, 16, 16), QColor(255, 255, 255))
    p.end()
    return pixels(img)[:, :, 3]


def test_menu_is_her_own_rounded_dark_panel(app):
    menu = app_menu()
    assert isinstance(menu, ui.Menu) and menu_labels(menu) == [text for text, _ in MENU_APP]
    assert [a.data() for a in menu.actions() if not a.isSeparator()] == [icon for _, icon in MENU_APP if icon]
    assert menu.testAttribute(Qt.WA_TranslucentBackground) and not menu.isVisible()
    a = pixels(menu.grab())
    h, w = a.shape[:2]
    assert a[0, 0, 3] == 0 and a[h - 1, w - 1, 3] == 0            # ъглите са прозрачни – няма сив правоъгълник
    glass = a[h // 2, ui.MENU_PAD + 3]                            # между ръба на панела и редовете: чисто „стъкло“
    assert glass[3] > 230 and max(int(c) for c in glass[:3]) < 70


def test_menu_rows_leave_room_for_her_face_and_name(app):
    with_head, plain = app_menu(), app_menu(header=None)
    top = with_head.actionGeometry(with_head.actions()[0]).top()
    assert top >= ui.MENU_PAD + ui.MENU_HEAD                      # първият ред е под лицето и името
    assert top - plain.actionGeometry(plain.actions()[0]).top() == ui.MENU_HEAD
    for menu in (with_head, plain):
        rows = [menu.actionGeometry(a) for a in menu.actions()]
        assert all(r.left() >= ui.MENU_PAD and r.right() <= menu.width() - ui.MENU_PAD for r in rows)
        assert rows[-1].bottom() <= menu.height() - ui.MENU_PAD   # всичко е вътре в панела, не в сянката
        assert all(x.bottom() < y.top() for x, y in zip(rows, rows[1:]))


def test_menu_header_is_read_again_on_every_paint(app):
    now = {"head": ("Сора", "Слуша те", "on")}
    menu = app_menu(header=lambda: now["head"])
    assert menu.head() == ("Сора", "Слуша те", "on")
    before = pixels(menu.grab())
    now["head"] = ("Сора", "Спи – кликни я", "sleep")          # заспала е, докато менюто още живее (иконката долу)
    assert menu.head() == ("Сора", "Спи – кликни я", "sleep")
    after = pixels(menu.grab())
    cut = ui.MENU_PAD + ui.MENU_HEAD
    assert (before[:cut] != after[:cut]).any() and (before[cut:] == after[cut:]).all()


@pytest.mark.parametrize("bad", [lambda: 1 / 0, lambda: None, lambda: ("само едно",), "не е тройка", 5],
                         ids=["raises", "none", "too-short", "text", "number"])
def test_menu_survives_a_broken_header(app, bad):
    menu = app_menu(header=bad)
    assert menu.head() is None
    assert pixels(menu.grab())[:, :, 3].any()                     # рисува се, само без име и състояние


@pytest.mark.parametrize("kind", list(ui.MENU_ICONS) + ["непозната"])
def test_every_menu_icon_stays_inside_its_box(app, kind):
    ys, xs = np.nonzero(icon_pixels(kind) > 40)
    assert len(xs) and xs.min() >= 14 and xs.max() <= 33 and ys.min() >= 14 and ys.max() <= 33


def test_menu_icons_are_all_different_and_all_used(app):
    drawn = {kind: icon_pixels(kind).tobytes() for kind in ui.MENU_ICONS}
    assert len(set(drawn.values())) == len(ui.MENU_ICONS)
    source = (ui.ART.parent / "pixie" / "app.py").read_text(encoding="utf-8")
    assert [kind for kind in ui.MENU_ICONS if '"%s"' % kind not in source] == []     # менюто в app.py ползва всяка


def test_menu_hover_lights_only_that_row(app):
    menu = app_menu()
    before = pixels(menu.grab())
    row = menu.actions()[4]
    menu.setActiveAction(row)
    after = pixels(menu.grab())
    r = menu.actionGeometry(row)
    changed = np.nonzero((before != after).any(axis=2).any(axis=1))[0]
    assert len(changed) and changed.min() >= r.top() and changed.max() <= r.bottom()


def test_menu_fades_in_and_ends_fully_visible(app):
    menu = app_menu()
    try:
        menu.popup(QPoint(0, 0))
        assert menu.windowOpacity() < 0.5                          # тръгва прозрачно…
        menu._fade.setCurrentTime(menu._fade.duration())
        assert menu.windowOpacity() == pytest.approx(1.0, abs=0.01)   # …и свършва напълно видимо
    finally:
        menu.close()


def test_face_crop_is_a_square_with_her_head(app, real):
    idle = real["pixie"].frames["idle"]
    face = ui.face_crop(idle)
    assert face.width() == face.height() and 0 < face.width() <= idle.width()
    assert ui.face_crop(idle) is face                              # смята се веднъж
    assert ui.face_crop(None) is None and ui.face_crop(QPixmap()) is None
    assert (pixels(face)[:, :, 3] > 128).mean() > 0.5              # вътре е главата, не празно място


# ----------------------------------------------------------------------- рамката около бутона, който натиска

def test_pointer_frames_the_button_and_goes_away(app, clock):
    ptr, room = ui.Pointer(), ui.Pointer.ROOM
    try:
        ptr.show_at(QRect(100, 200, 80, 30))
        assert ptr.isVisible() and ptr.geometry() == QRect(100 - room, 200 - room, 80 + 2 * room, 30 + 2 * room)
        assert ptr.testAttribute(Qt.WA_ShowWithoutActivating)                 # не краде фокуса…
        assert bool(ptr.windowFlags() & Qt.WindowTransparentForInput)        # …и кликовете минават през нея
        assert pixels(ptr.grab())[:, :, 3].any()
        clock.advance(ui.Pointer.LIFE + 0.1)
        ptr.tick()
        assert not ptr.isVisible() and not ptr.timer.isActive()
    finally:
        ptr.timer.stop()
        ptr.close()


def test_bridge_point_shows_the_frame_where_she_clicks(make):
    bridge = ui.Bridge()
    ov = make(bridge=bridge)
    try:
        bridge.point(300, 300, 400, 340)
        assert ov.pointer.isVisible() and ov.pointer.geometry().contains(QRect(300, 300, 100, 40))
    finally:
        ov.pointer.timer.stop()
        ov.pointer.close()


def test_to_logical_is_the_same_at_100_percent_and_survives_off_screen(app):
    assert ui.to_logical(10, 20, 110, 60) == QRect(10, 20, 100, 40)
    assert ui.to_logical(-90000, -90000, -89900, -89960) == QRect(-90000, -90000, 100, 40)


# ----------------------------------------------------------------------- движенията от новите листове

def moves(look=None, **over):
    lk = look or ui.Look()
    for k, v in over.items():
        setattr(lk, k, v)
    return lk


def test_look_act_runs_for_its_time_only():
    lk = ui.Look()
    assert lk.acting == ""
    lk.t = 10.0
    lk.start("dance", 8.0)
    assert lk.acting == "dance" and lk.act_t0 == 10.0
    lk.t = 17.9
    assert lk.acting == "dance"
    lk.t = 18.0
    assert lk.acting == ""


def test_real_pixie_has_every_new_move(real):
    sp = real["pixie"]
    wanted = {"sleep", "sleep_1", "listen", "listen_blink", "peek", "peek_blink"} | {
        f"{a}_{i}" for a in ("dance", "sit", "wave", "cheer") for i in range(4)}
    assert wanted <= set(sp.frames)
    assert sp.base_h < sp.frames["idle"].height()              # над главата има място за подскока
    ground = {n: int(np.nonzero((pixels(pm)[:, :, 3] > 60).any(axis=1))[0].max()) for n, pm in sp.frames.items()}
    floor = sp.frames["idle"].height() - 1
    in_the_air = {n for n, y in ground.items() if floor - y > 6}
    assert in_the_air and in_the_air <= {"dance_3", "cheer_1", "cheer_2"}     # само подскоците са над земята


def test_dance_wave_and_cheer_cycle_through_their_frames(real):
    sp = real["pixie"]
    for act, expect in (("dance", {"dance_0", "dance_1", "dance_2", "dance_3"}),
                        ("wave", {"wave_0", "wave_1", "wave_2", "wave_3"}),
                        ("cheer", {"cheer_0", "cheer_1", "cheer_2", "cheer_3"})):
        lk = ui.Look()
        lk.start(act, 5.0)
        seen = set()
        for k in range(60):
            lk.t = k * 0.05
            seen.add(frame_name(sp, sp.pick(lk)[0]))
        assert seen == expect, act
        lk.t = 5.1                                             # времето му мина → пак стои
        assert frame_name(sp, sp.pick(lk)[0]) == "idle"


def test_sitting_down_blinking_and_getting_up(real):
    sp = real["pixie"]
    lk = ui.Look()
    lk.blink_at = 1e9
    lk.start("sit", 100.0)
    names = {}
    for t in (0.1, 1.0, 99.9):
        lk.t = t
        names[t] = frame_name(sp, sp.pick(lk)[0])
    assert names == {0.1: "sit_0", 1.0: "sit_1", 99.9: "sit_0"}          # сяда → седи → става
    lk.t, lk.blink_until = 2.0, 2.1
    assert frame_name(sp, sp.pick(lk)[0]) == "sit_2"
    lk.blink_until, lk.happy_until = 0.0, 3.0
    assert frame_name(sp, sp.pick(lk)[0]) == "sit_3"
    lk.state = "talking"                                                 # заговори ли, показва се кадърът за говорене
    assert frame_name(sp, sp.pick(lk)[0]) in ("talk", "idle")


def test_peeking_uses_its_own_pose_and_mirrors_on_the_left(real):
    sp = real["pixie"]
    lk = moves(peek="right", blink_at=1e9)
    pm, flip = sp.pick(lk)
    assert frame_name(sp, pm) == "peek" and flip is False
    lk.peek = "left"
    pm, flip = sp.pick(lk)
    assert frame_name(sp, pm) == "peek" and flip is True
    lk.blink_until = 1.0
    assert frame_name(sp, sp.pick(lk)[0]) == "peek_blink"
    lk.state = "talking"
    assert not frame_name(sp, sp.pick(lk)[0]).startswith("peek")


def test_sleeping_she_stays_perfectly_still(real):
    sp = real["pixie"]
    shots = []
    for k in range(12):
        lk = look_with("sleeping", t=k * 0.9)
        pm, flip = sp.pick(lk)
        assert frame_name(sp, pm) == "sleep" and lk.bob() == 0.0          # един кадър, без поклащане
        shots.append(paint(lambda p: ui.draw_sprite(p, pm, flip, lk, sp.base_h)).tobytes())
    assert len(set(shots)) == 1                                           # всеки път се рисува едно и също
    dozing = look_with("idle", t=3.3)
    dozing.dozing = True
    assert dozing.bob() == 0.0 and look_with("idle", t=0.8).bob() != 0.0  # будна диша, задрямала – не


def test_overlay_act_starts_stops_and_walking_cancels_it(make):
    bridge = ui.Bridge()
    ov = make(bridge=bridge)
    bridge.act("dance")
    assert ov.look.acting == "dance" and ov.walk_target is None
    bridge.act("stand")
    assert ov.look.acting == ""
    bridge.act("sit")
    assert ov.look.acting == "sit"
    bridge.act("stand")                                         # става с кадъра за ставане, после е права
    assert 0 < ov.look.act_until - ov.look.t <= 0.25
    bridge.act("sit")
    ov.walk_to(ov.x() + 80)
    assert ov.look.acting == "" and ov.look.walking
    bridge.act("нещо непознато")
    assert ov.look.acting == ""


def test_peek_state_reaches_the_look_on_the_next_tick(make):
    ov = make()
    ov.peeking = "left"
    ov.tick()
    assert ov.look.peek == "left"
    ov.peeking = None
    ov.tick()
    assert ov.look.peek == ""


# ----------------------------------------------------------------------- смяна на героя на живо

def test_set_character_swaps_frames_and_keeps_her_feet_in_place(make):
    if not (ui.ART / "miko" / "frames" / "idle.png").exists():
        pytest.skip("тук има само един герой с кадри")
    ov = make(character="miko")
    feet, center = ov.y() + ov.height(), ov.x() + ov.width() // 2
    before = ov.sprites.frames["idle"].toImage()
    assert ov.set_character("pixie") is True
    mine = QImage(str(ui.ART / "pixie" / "frames" / "idle.png"))
    assert ov.cfg["character"] == "pixie" and ov.sprites.ok
    assert ov.sprites.frames["idle"].size() == mine.size() and ov.sprites.frames["idle"].toImage() != before
    assert ov.y() + ov.height() == feet and abs(ov.x() + ov.width() // 2 - center) <= 1
    assert ov.set_character("няма такъв герой") is False and ov.cfg["character"] == "pixie"


def test_zoom_from_layout_makes_her_bigger_on_screen(make, tmp_path, monkeypatch):
    src = ui.ART / "pixie" / "frames"
    dst = tmp_path / "tall" / "frames"
    dst.mkdir(parents=True)
    for f in src.glob("*.png"):
        (dst / f.name).write_bytes(f.read_bytes())
    (tmp_path / "tall" / "layout.json").write_text(json.dumps({"zoom": 1.5}), encoding="utf-8")
    assert ui.Sprites(dst).zoom == 1.5 and ui.Sprites(src).zoom == 1.0
    monkeypatch.setattr(ui, "ART", tmp_path)
    ov = make(character="tall")
    assert ov.width() == int(ui.W * 1.5) and ov.height() == int((ui.H + ov.label_h) * 1.5)
    bridge = ui.Bridge()
    other = make(bridge=bridge, character="tall")
    monkeypatch.setattr(ui, "ART", src.parent.parent)
    bridge.character("pixie")                                    # през моста, както го вика асистентът
    assert other.cfg["character"] == "pixie" and other.width() == ui.W


# ----------------------------------------------------------------------- писане вместо говорене

@pytest.fixture
def ask(app):
    box = ui.AskBox()
    yield box
    box.close()


def test_ask_box_sends_trimmed_text_on_enter_and_hides(ask):
    got = []
    ask.sent.connect(got.append)
    ask.open_at(QPoint(400, 400))
    assert ask.isVisible() and ask.edit.text() == ""
    ask.edit.setText("  отвори ютуб  ")
    ask.edit.returnPressed.emit()
    assert got == ["отвори ютуб"] and not ask.isVisible()
    ask.open_at(QPoint(400, 400))
    assert ask.edit.text() == ""                               # всеки път започва празно
    ask.edit.setText("   ")
    ask.submit()
    assert got == ["отвори ютуб"] and not ask.isVisible()      # празното не се праща


def test_ask_box_can_take_focus_unlike_the_overlay(ask, make):
    assert not (ask.windowFlags() & Qt.WindowDoesNotAcceptFocus)
    assert make().windowFlags() & Qt.WindowDoesNotAcceptFocus
    assert ask.edit.maxLength() == 400 and "Enter" in ask.edit.placeholderText()


def test_ask_box_escape_closes_without_sending(ask):
    got = []
    ask.sent.connect(got.append)
    ask.open_at(QPoint(300, 300))
    ask.edit.setText("нещо")
    QApplication.sendEvent(ask, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert not ask.isVisible() and got == []


@pytest.mark.parametrize("anchor", [QPoint(-500, -500), QPoint(5, 5), QPoint(400, 300), QPoint(99999, 99999)])
def test_ask_box_stays_on_the_screen(ask, anchor):
    ask.open_at(anchor)
    g = (QApplication.screenAt(anchor) or QApplication.primaryScreen()).availableGeometry()
    assert g.contains(ask.geometry())


def test_ask_box_is_drawn_in_her_style(ask):
    a = pixels(ask.grab())
    h, w = a.shape[:2]
    assert a[0, 0, 3] == 0 and a[h - 1, w - 1, 3] == 0           # заоблен панел, не правоъгълник
    glass = a[h // 2, ui.MENU_PAD + 4]
    assert glass[3] > 230 and max(int(c) for c in glass[:3]) < 70


def test_overlay_opens_the_ask_box_above_her(make):
    ov = make()
    try:
        ov.open_ask()
        assert ov.ask.isVisible() and ov.ask.geometry().bottom() <= ov.geometry().bottom()
    finally:
        ov.ask.close()


# ----------------------------------------------------------------------- хващане с мишката: виси, люлее се, пада

def carry(ov, dx, dy, steps=6):
    """Хваща я за главата и я носи с dx, dy на няколко стъпки, с тик след всяка (както на живо)."""
    start = ov.pos() + QPoint(ov.width() // 2, 30)
    grab_at(ov, start)
    for k in range(1, steps + 1):
        pull_to(ov, start + QPoint(dx * k // steps, dy * k // steps))
        ov._last -= 0.016
        ov.tick()
    return start + QPoint(dx, dy)


def grab_at(ov, at):
    QApplication.sendEvent(ov, QMouseEvent(QEvent.MouseButtonPress, QPointF(at - ov.pos()), QPointF(at),
                                           Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


def pull_to(ov, at):
    QApplication.sendEvent(ov, QMouseEvent(QEvent.MouseMove, QPointF(at - ov.pos()), QPointF(at),
                                           Qt.NoButton, Qt.LeftButton, Qt.NoModifier))


def let_go(ov, at):
    QApplication.sendEvent(ov, QMouseEvent(QEvent.MouseButtonRelease, QPointF(at - ov.pos()), QPointF(at),
                                           Qt.LeftButton, Qt.NoButton, Qt.NoModifier))


def settle(ov, seconds=4.0):
    for _ in range(int(seconds / 0.016)):
        ov._last -= 0.016
        ov.tick()


def test_carried_sideways_she_swings_against_the_motion_and_hangs(make):
    ov = make()
    carry(ov, -240, -200)
    # носиш наляво → тялото изостава надясно (завъртяна обратно на часовника, т.е. наклонът е отрицателен)
    assert ov.held() and ov.swing < -2.0 and abs(ov.swing) <= ov.SWING_MAX
    assert ov.look.held and frame_name(ov.sprites, ov.sprites.pick(ov.look)[0]) == "hang"   # кадърът за висене
    still = pixels(ov.grab())
    ov.swing = 0.0
    assert (pixels(ov.grab()) != still).any()                                   # наклонът наистина се рисува


def flick(ov, ax, seconds=0.3, hold=2.0):
    """Хваща я и я дърпа с постоянно ускорение ax (px/s²) толкова секунди, после държи ръката неподвижно.
    Връща наклона на всеки тик (60 в секунда) и къде е ръката накрая."""
    start = ov.pos() + QPoint(ov.width() // 2, 40)
    grab_at(ov, start)
    at, seen = QPoint(start), []
    for i in range(int((seconds + hold) / 0.016)):
        t = i * 0.016
        if t < seconds:
            at = start + QPoint(int(ax * t * t / 2), 0)
        pull_to(ov, at)
        ov._last -= 0.016
        ov.tick()
        seen.append(ov.swing)
    return seen, at


def test_pulling_right_the_body_lags_left_then_swings_back_and_calms(make):
    ov = make()
    seen, at = flick(ov, 3000.0, seconds=0.3, hold=3.0)
    n = int(0.3 / 0.016)
    assert max(seen[:n]) > 15.0                                 # ускорява надясно → тялото изостава наляво (+)
    assert min(seen[n:n + 60]) < -10.0                          # ръката спря → по инерция тялото отива надясно
    first, last = max(abs(s) for s in seen[n:n + 60]), max(abs(s) for s in seen[-60:])
    assert last < first * 0.5                                   # и заглъхва като истинско махало
    assert max(abs(s) for s in seen) <= ov.SWING_MAX
    let_go(ov, at)


def test_a_harder_pull_tilts_her_more(make):
    soft = max(flick(make(), 1000.0, seconds=0.2, hold=0.1)[0])
    hard = max(flick(make(), 4000.0, seconds=0.2, hold=0.1)[0])
    assert hard > soft * 1.8                                    # наклонът идва от ускорението на мишката


def test_window_widens_while_carried_and_comes_back_where_she_was_left(make):
    ov = make()
    base_w = ov.width()
    seen, at = flick(ov, -3000.0, seconds=0.25, hold=0.3)
    assert ov.width() == base_w + 2 * ov._pad_px() and ov._pad > 0          # място встрани за наклона
    there = ov.content_pos()
    let_go(ov, at)
    assert ov.cfg["pos"] == [there.x(), there.y()]              # запомня се самата тя, не разширеното прозорче
    settle(ov, 5.0)
    assert ov._pad == 0 and ov.width() == base_w and ov.swing == 0.0
    assert ov.x() == there.x() and ov.anim.interval() == 50     # на същото място; пак 20 кадъра/с


def test_held_still_she_keeps_swaying_like_something_hanging(make):
    ov = make()
    at = carry(ov, -60, -150)
    seen = []
    for _ in range(120):                                        # държиш я на място две секунди
        ov._last -= 0.016
        ov.tick()
        seen.append(ov.swing)
    assert max(seen) > 2.0 and min(seen) < -2.0                 # люлее се и в двете посоки, не стои права
    assert max(abs(s) for s in seen) <= ov.SWING_MAX
    let_go(ov, at)


def test_dropped_in_the_air_she_falls_only_a_little_and_calms_down(make):
    ov = make()
    floor, x0 = ov.floor_y(), ov.x()
    at = carry(ov, -240, -300)
    y_drop = ov.y()
    let_go(ov, at)
    assert ov.falling and ov.y() == y_drop
    ov._last -= 0.016
    ov.tick()
    assert ov.look.falling and y_drop < ov.y() < floor
    settle(ov)
    assert not ov.falling and ov.y() == y_drop + int(ov.DROP * ov.scale) and ov.y() < floor      # не чак до пода
    assert ov.x() == x0 - 240 and ov.swing == 0.0 and ov.swing_v == 0.0 and not ov.look.falling
    assert ov.y() in ov.cfg["pos"]                              # запомнено е мястото, където е спряла


def test_dropped_just_above_the_floor_she_lands_on_it(make):
    ov = make()
    floor = ov.floor_y()
    at = carry(ov, -100, -20)
    let_go(ov, at)
    settle(ov, 1.0)
    assert ov.y() == floor and not ov.falling


@pytest.mark.parametrize("how", ["sleeping", "dozing"])
def test_grabbed_while_asleep_she_wakes_up_grumpy(make, how):
    told = []
    ov = make()
    ov.on_grab = told.append
    if how == "sleeping":
        ov.look.state = "sleeping"
    else:
        ov.look.dozing = True
        ov.last_activity -= 3600
    at = carry(ov, -40, -80)
    assert told == [True] and ov.look.pout and not ov.look.dozing          # събудена и сърдита; казано е навън
    let_go(ov, at)
    assert ov.look.pout_until - ov.look.t > 3.0                            # цупи се още малко и след като я пуснеш


def test_grabbed_while_awake_is_reported_but_nobody_is_grumpy(make):
    told = []
    ov = make()
    ov.on_grab = told.append
    ov.do_act("sit")
    at = carry(ov, -40, -80)
    assert told == [False] and not ov.look.pout and ov.look.acting == ""   # става от седнало, но не се сърди
    let_go(ov, at)


def test_hang_frames_are_used_when_the_art_has_them(app, tmp_path, real):
    src = ui.ART / "pixie" / "frames"
    for name in ("idle", "pout", "blink"):                     # „цупи се“ – който и да е друг кадър
        (tmp_path / f"{name}.png").write_bytes((src / f"{'think' if name == 'pout' else name}.png").read_bytes())
    lk = ui.Look()
    lk.held, lk.blink_at = True, 1e9
    without = ui.Sprites(tmp_path)
    assert frame_name(without, without.pick(lk)[0]) == "pout"
    (tmp_path / "hang.png").write_bytes((src / "idle.png").read_bytes())
    (tmp_path / "hang_blink.png").write_bytes((src / "blink.png").read_bytes())
    with_hang = ui.Sprites(tmp_path)
    assert frame_name(with_hang, with_hang.pick(lk)[0]) == "hang"
    lk.blink_until = 1.0
    assert frame_name(with_hang, with_hang.pick(lk)[0]) == "hang_blink"


def test_poked_awake_she_complains_and_listens_again():
    from test_assistant import make as make_a
    a, sp, _ = make_a()
    a.sleeping = True
    a.poked()
    assert a.sleeping is False and sp.said and sp.said[-1][-1] in ".!"
    assert ("state", "pout") in a.ui.events and ("state", "idle") in a.ui.events


def test_dropped_below_the_floor_she_steps_back_up(make):
    ov = make()
    floor = ov.floor_y()
    at = carry(ov, -100, 60)
    let_go(ov, at)
    settle(ov, 1.0)
    assert ov.y() == floor and not ov.falling


def test_without_gravity_she_stays_where_she_is_dropped(make):
    ov = make(gravity=False)
    at = carry(ov, -150, -180)
    y = ov.y()
    let_go(ov, at)
    settle(ov, 1.0)
    assert not ov.falling and ov.y() == y


def test_a_click_without_moving_never_starts_a_fall(make):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    at = ov.pos() + QPoint(40, 40)
    grab_at(ov, at)
    let_go(ov, at)
    assert clicks == [1] and not ov.falling and ov.swing == 0.0


def test_holding_her_without_moving_is_a_grab_not_a_click(make, clock):
    clicks, told = [], []
    ov = make(on_click=lambda: clicks.append(1))
    ov.on_grab = told.append
    y0 = ov.y()
    at = ov.pos() + QPoint(ov.width() // 2, 30)
    grab_at(ov, at)
    ov.tick()
    assert not ov.held()                                       # още е само натискане
    clock.advance(ov.HOLD + 0.05)
    ov.tick()
    assert ov.held() and told == [False] and ov.look.held      # задържа се → вдигната е и виси
    let_go(ov, at)
    assert clicks == [] and not ov.falling and ov.y() == y0    # не е клик (говорът ѝ не спира) и не пада – не е местена


def test_a_quick_click_is_still_a_click(make, clock):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    at = ov.pos() + QPoint(40, 40)
    grab_at(ov, at)
    clock.advance(0.08)
    ov.tick()
    let_go(ov, at)
    assert clicks == [1] and not ov.held()


def test_tray_is_built_but_not_shown(app):
    toggles = []
    tray = ui.Tray(lambda: ui.build_menu(None, [("Скрий се", lambda: None), ("-", None), ("Изход", lambda: None)]),
                   on_toggle=lambda: toggles.append(1))
    assert not tray.isVisible()                                # показва я app.py – в тестовете няма иконка до часовника
    assert tray.toolTip().strip() and not tray.icon().isNull()
    assert menu_labels(tray.contextMenu()) == ["Скрий се", "-", "Изход"]
    assert toggles == []


@pytest.mark.parametrize("reason,toggles", [("DoubleClick", 1), ("Trigger", 0), ("Context", 0), ("MiddleClick", 0),
                                            ("Unknown", 0)])
def test_tray_toggles_only_on_double_click(app, reason, toggles):
    got = []
    tray = ui.Tray(lambda: ui.build_menu(None, []), on_toggle=lambda: got.append(1))
    tray.activated.emit(getattr(QSystemTrayIcon.ActivationReason, reason))
    assert len(got) == toggles


def test_tray_menu_is_fresh_every_time_it_opens(app):
    mic = {"on": True}

    def builder():
        return ui.build_menu(None, [("Спри микрофона" if mic["on"] else "Пусни микрофона", lambda: None)])

    tray = ui.Tray(builder, on_toggle=lambda: None)
    assert menu_labels(tray.contextMenu()) == ["Спри микрофона"]
    mic["on"] = False                                          # потребителят е спрял микрофона
    tray.activated.emit(QSystemTrayIcon.ActivationReason.Context)      # десен клик върху иконката…
    tray.contextMenu().aboutToShow.emit()                              # …и менюто се отваря
    assert menu_labels(tray.contextMenu()) == ["Пусни микрофона"]


# ======================================================================= no_activate (с фалшив user32)

NOACTIVATE, TOOLWINDOW, TOPMOST = 0x08000000, 0x00000080, 0x00000008


def fake_windows(style: int = 0, pointer_api: bool = True, fail: bool = False):
    """Фалшиви ctypes/os за pixie.ui: записва какво е поискано от user32, без да пипа истински прозорец."""
    calls = []

    def get(hwnd, index):
        if fail:
            raise OSError("няма такъв прозорец")
        calls.append(("get", hwnd, index))
        return style

    def set_(hwnd, index, value):
        calls.append(("set", hwnd, index, value))
        return style

    names = ("GetWindowLongPtrW", "SetWindowLongPtrW") if pointer_api else ("GetWindowLongW", "SetWindowLongW")
    user32 = SimpleNamespace(**{names[0]: get, names[1]: set_})
    return SimpleNamespace(windll=SimpleNamespace(user32=user32), c_ssize_t=int, c_void_p=int, c_int=int), calls


@pytest.mark.parametrize("style,pointer_api", [
    (0, True), (0x100, True), (NOACTIVATE | TOOLWINDOW | TOPMOST | 0x20, True), (0x100, False),
], ids=["bare", "keeps-other-bits", "already-set", "32-bit-api"])
def test_no_activate_adds_three_styles_and_keeps_the_rest(monkeypatch, style, pointer_api):
    ctypes_, calls = fake_windows(style, pointer_api)
    monkeypatch.setattr(ui, "ctypes", ctypes_)
    monkeypatch.setattr(ui, "os", SimpleNamespace(name="nt"))
    REAL_NO_ACTIVATE(SimpleNamespace(winId=lambda: 0x51234))
    assert calls == [("get", 0x51234, -20), ("set", 0x51234, -20, style | NOACTIVATE | TOOLWINDOW | TOPMOST)]


@pytest.mark.parametrize("broken", ["user32", "widget"])
def test_no_activate_swallows_failures(monkeypatch, broken):
    ctypes_, calls = fake_windows(fail=broken == "user32")
    monkeypatch.setattr(ui, "ctypes", ctypes_)
    monkeypatch.setattr(ui, "os", SimpleNamespace(name="nt"))

    def win_id():
        if broken == "widget":
            raise RuntimeError("прозорецът вече е изтрит")
        return 0x51234

    REAL_NO_ACTIVATE(SimpleNamespace(winId=win_id))            # не гърми – показването не бива да се чупи заради стил
    assert [c for c in calls if c[0] == "set"] == []


def test_no_activate_does_nothing_off_windows(monkeypatch):
    ctypes_, calls = fake_windows()
    monkeypatch.setattr(ui, "ctypes", ctypes_)
    monkeypatch.setattr(ui, "os", SimpleNamespace(name="posix"))
    asked = []
    REAL_NO_ACTIVATE(SimpleNamespace(winId=lambda: asked.append(1) or 1))
    assert calls == [] and asked == []
