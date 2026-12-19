"""Екранът (без истински прозорци – offscreen): рисуване, състояния, балонче, мишка, цял екран."""

import os

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication

from pixie import ui
from pixie.config import DATA


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def render(look: ui.Look, scale: float = 2.0) -> QImage:
    img = QImage(int(ui.W * scale), int(ui.H * scale), QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.scale(scale, scale)
    ui.draw_pixie(p, look)
    p.end()
    return img


def opaque_pixels(img: QImage) -> int:
    n = 0
    for y in range(0, img.height(), 3):
        for x in range(0, img.width(), 3):
            if img.pixelColor(x, y).alpha() > 200:
                n += 1
    return n


def test_draw_every_state_and_save_previews(app):
    out = DATA / "previews"
    out.mkdir(parents=True, exist_ok=True)
    counts = {}
    for state in ("idle", "listening", "thinking", "talking", "sleeping"):
        look = ui.Look()
        look.state = state
        look.mouth = 0.8 if state == "talking" else 0.0
        look.t = 1.0
        look.blink_at = 99
        img = render(look)
        img.save(str(out / f"pixie_{state}.png"))
        counts[state] = opaque_pixels(img)
    assert all(c > 500 for c in counts.values()), counts


def test_walk_frames_flip(app):
    look = ui.Look()
    look.walking = True
    look.walk_dir = 1
    a = render(look)
    look.walk_dir = -1
    b = render(look)
    assert a != b
    a.save(str(DATA / "previews" / "pixie_walk.png"))


def test_look_blinks_and_moves():
    look = ui.Look()
    closed = 0
    for _ in range(600):           # 30 секунди по 50 ms
        look.step(0.05)
        closed += look.eyes_closed
    assert 3 <= closed <= 120      # мига понякога, но не постоянно
    bobs = set()
    for _ in range(40):
        look.step(0.05)
        bobs.add(round(look.bob(), 1))
    assert len(bobs) > 5


def test_overlay_states_and_bubble(app):
    cfg = {"side": "right", "scale": 1.0, "wander": False, "hide_in_fullscreen": False}
    b = ui.Bridge()
    ov = ui.Overlay(cfg, b)
    ov.show()
    for s in ("listening", "thinking", "talking", "idle"):
        b.state(s)
        app.processEvents()
        assert ov.look.state == s
    b.bubble("Здравей! Аз съм Сора.", "me")
    app.processEvents()
    assert ov.bubble.isVisible() and "Сора" in ov.bubble.text
    b.mouth(0.7)
    app.processEvents()
    assert ov.look.state == "talking" and ov.look.mouth == 0.7
    ov.tick()
    img = ov.grab().toImage()
    assert opaque_pixels(img) > 100
    ov.close()
    ov.bubble.close()


def test_overlay_window_flags_never_take_focus(app):
    ov = ui.Overlay({"side": "left", "wander": False, "hide_in_fullscreen": False}, ui.Bridge())
    f = ov.windowFlags()
    assert f & Qt.WindowStaysOnTopHint and f & Qt.WindowDoesNotAcceptFocus and f & Qt.FramelessWindowHint
    assert f & Qt.Tool                       # без бутон в лентата
    assert ov.testAttribute(Qt.WA_ShowWithoutActivating)
    assert ov.testAttribute(Qt.WA_TranslucentBackground)
    bf = ov.bubble.windowFlags()
    assert bf & Qt.WindowTransparentForInput and bf & Qt.WindowDoesNotAcceptFocus
    ov.close()


def test_place_left_and_right(app):
    cfg = {"side": "right", "wander": False, "hide_in_fullscreen": False}
    ov = ui.Overlay(cfg, ui.Bridge())
    g = ov._geom()
    assert ov.x() > g.center().x()
    ov.place("left")
    assert ov.x() < g.center().x() and cfg["side"] == "left"
    ov.go_side("other")
    assert ov.walk_target is not None and cfg["side"] == "right"
    for _ in range(400):
        ov.look.t += 0.05
        ov._last -= 0.05
        ov.tick()
        if ov.walk_target is None:
            break
    assert ov.walk_target is None and ov.x() > g.center().x()
    ov.close()


def test_click_calls_listen(app):
    clicks = []
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False}, ui.Bridge(),
                    on_click=lambda: clicks.append(1))
    pos = QPointF(50, 50)
    gpos = QPointF(ov.mapToGlobal(QPoint(50, 50)))
    ov.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, pos, gpos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    ov.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, pos, gpos, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert clicks == [1]
    ov.close()


def test_drag_moves_and_does_not_click(app):
    clicks = []
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False}, ui.Bridge(),
                    on_click=lambda: clicks.append(1))
    start = ov.pos()
    p0 = QPointF(50, 50)
    g0 = QPointF(ov.mapToGlobal(QPoint(50, 50)))
    g1 = g0 - QPointF(300, 100)
    ov.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, p0, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    ov.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, p0, g1, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    ov.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, p0, g1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert clicks == [] and ov.pos() != start
    ov.close()


def test_cursor_is_a_closed_hand_only_while_she_is_held(app):
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False}, ui.Bridge(), on_click=lambda: None)
    p0 = QPointF(50, 50)
    g0 = QPointF(ov.mapToGlobal(QPoint(50, 50)))
    shape = lambda: QApplication.overrideCursor().shape() if QApplication.overrideCursor() else None   # noqa: E731
    before = shape()
    ov.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, p0, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    assert shape() == before                                   # само натискане (може да е клик) – мишката е същата
    ov.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, p0, g0 + QPointF(40, 0), Qt.NoButton, Qt.LeftButton,
                                  Qt.NoModifier))
    assert shape() == Qt.ClosedHandCursor                      # хваната е
    ov.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, p0, g0 + QPointF(90, 0), Qt.NoButton, Qt.LeftButton,
                                  Qt.NoModifier))
    ov.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, p0, g0 + QPointF(90, 0), Qt.LeftButton,
                                     Qt.NoButton, Qt.NoModifier))
    assert shape() == before                                   # пусната – мишката е пак обикновена
    ov.close()


def test_menu_rows_keep_their_own_arguments(app):
    got = []
    m = ui.build_menu(None, [
        ("Танцувай", lambda a="dance": got.append(a), "dance"),
        ("Анимации", [("Седни", lambda a="sit": got.append(a), "sit"),
                      ("Подскочи", lambda a="cheer": got.append(a), "cheer", "")]),
        ("Герой", [("Miko", lambda c="miko": got.append(c), "", "", False)]),
        ("Изход", lambda: got.append("quit"), "quit"),
    ])

    def rows(menu):
        for a in menu.actions():
            if a.menu() is not None:
                yield from rows(a.menu())
            elif not a.isSeparator():
                yield a
    for a in rows(m):
        a.trigger()                                   # като клик: Qt подава и „checked“
    assert got == ["dance", "sit", "cheer", "miko", "quit"]


def test_size_slider_grows_her_in_place_and_saves(app):
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False, "scale": 1.0}, ui.Bridge())
    ov.show()
    ov.move(200, 300)
    feet, w0 = ov.y() + ov.height(), ov.width()
    saved = []
    m = ui.build_menu(None, [("Размер", ui.SliderSpec(1.0, ov.SIZE_MIN, ov.SIZE_MAX, ov.set_size, saved.append),
                              "scale")])
    row = next(a for a in m.actions() if isinstance(a, ui.QWidgetAction)).defaultWidget()
    row.slider.setValue(150)                                   # като с клавиш/клик – веднага се и записва
    assert ov.cfg["scale"] == 1.5 and ov.width() == int(ui.W * 1.5) and ov.width() > w0
    assert ov.y() + ov.height() == feet                        # расте нагоре – краката ѝ остават на пода
    assert saved == [1.5]
    row.slider.setValue(10)                                    # под най-малкото → най-малкото
    assert ov.cfg["scale"] == ov.SIZE_MIN
    ov.set_size(9)
    assert ov.cfg["scale"] == ov.SIZE_MAX
    assert not m.grab().isNull()
    ov.close()


def test_size_keeps_the_big_version_zoom(app):
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False, "scale": 1.0,
                     "character": "miko_big"}, ui.Bridge())
    if ov.sprites.zoom == 1.0:
        pytest.skip("няма голяма версия")
    ov.set_size(2.0)
    assert abs(ov.scale - 2.0 * ov.sprites.zoom) < 1e-9       # голямата си остава по-голяма от малката
    ov.close()


def test_menu_pictures_faces_and_taller_pose_rows(app):
    from PySide6.QtGui import QPixmap
    from pixie.config import ART
    pm = QPixmap(str(ART / "miko" / "frames" / "idle.png"))
    if pm.isNull():
        pytest.skip("няма кадри")
    faces = ui.build_menu(None, [("Сора", lambda: None, ui.MenuPic(pm, "face"), "", True),
                                 ("Изход", lambda: None, "quit")])
    poses = ui.build_menu(None, [("Танцувай", lambda: None, ui.MenuPic(pm, "pose")),
                                 ("Изход", lambda: None, "quit")])
    assert faces.text_x == ui.MENU_TEXT_X and poses.text_x == ui.MENU_TEXT_X_POSES
    assert poses.sizeHint().height() > faces.sizeHint().height()          # позите са на по-високи редове
    for m in (faces, poses):
        assert not m.grab().isNull()                                       # рисува се без грешка
    crop = ui.pose_crop(pm)
    assert crop.height() <= pm.height() and crop.width() <= pm.width()


def test_ordered_sit_shows_even_while_listening_or_thinking(app):
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False, "character": "miko"}, ui.Bridge())
    if "sit_1" not in ov.sprites.frames:
        pytest.skip("няма кадри за сядане")
    ov.do_act("sit")                                  # „Седни“ от менюто – често веднага след разговор
    ov.look.t += 1.0                                  # вече е седнала (след кадъра „сяда“)
    sitting = {ov.sprites.frames[k].cacheKey() for k in ("sit_1", "sit_2", "sit_3") if k in ov.sprites.frames}
    for state in ("listening", "thinking", "idle"):
        ov.look.state = state
        assert ov.sprites.pick(ov.look)[0].cacheKey() in sitting, state
    ov.look.state = "talking"                         # докато говори – кадърът за говорене (устата се вижда)
    assert ov.sprites.pick(ov.look)[0].cacheKey() not in sitting
    ov.do_act("stand")
    ov.look.t += 1.0
    ov.look.state = "listening"
    assert ov.sprites.pick(ov.look)[0].cacheKey() not in sitting      # станала е → пак „слуша“
    ov.close()


def test_wandering_does_not_get_her_up_while_she_sits(app):
    ov = ui.Overlay({"side": "right", "wander": True, "hide_in_fullscreen": False, "character": "miko"}, ui.Bridge())
    ov.show()
    ov.do_act("sit")
    for _ in range(50):
        ov.wander()
    assert ov.walk_target is None and ov.look.acting == "sit"
    ov.close()


def test_lost_release_still_gives_the_cursor_back(app):
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False}, ui.Bridge())
    before = QApplication.overrideCursor()
    ov.grab_cursor(True)
    ov.grab_cursor(True)                                       # два пъти – пак само едно „хващане“
    ov._press = None                                           # пускането не е стигнало до нея
    ov.physics(0.016)
    assert QApplication.overrideCursor() is before
    ov.close()


def test_fullscreen_hides_and_returns(app):
    fs = {"on": False}
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": True}, ui.Bridge(),
                    fullscreen_check=lambda hwnd: fs["on"])
    ov.show()
    fs["on"] = True
    ov.check_fullscreen()
    assert not ov.isVisible()
    fs["on"] = False
    ov.check_fullscreen()
    assert ov.isVisible()
    ov.set_user_visible(False)
    assert not ov.isVisible()
    ov.check_fullscreen()
    assert not ov.isVisible()          # потребителят я е скрил – не се показва сама
    ov.close()


def test_wander_only_when_idle(app):
    ov = ui.Overlay({"side": "right", "wander": True, "hide_in_fullscreen": False}, ui.Bridge())
    ov.show()
    ov.look.state = "talking"
    ov.wander()
    assert ov.walk_target is None and not ov.look.waving
    ov.look.state = "idle"
    for _ in range(30):
        ov.wander()
        if ov.walk_target is not None or ov.look.waving or ov.look.acting:
            break
    # разходка, махане, поглед встрани или сядане (тогава седи и не тръгва никъде, докато не стане)
    assert ov.walk_target is not None or ov.look.waving or ov.look.look_target != 0 or ov.look.acting == "sit"
    ov.close()


def test_sprites_used_when_present(app, tmp_path):
    from PySide6.QtGui import QColor
    img = QImage(100, 200, QImage.Format_ARGB32)
    img.fill(QColor(143, 211, 244))
    for n in ("idle", "blink", "talk"):
        img.save(str(tmp_path / f"{n}.png"))
    sp = ui.Sprites(tmp_path)
    assert sp.ok
    look = ui.Look()
    look.state = "talking"
    look.mouth = 0.9
    pm, flip = sp.pick(look)
    assert pm.width() == 100 and not flip


def test_tray_icon(app):
    assert not ui.tray_icon().isNull()


def test_name_label_and_size(app):
    cfg = {"side": "right", "wander": False, "hide_in_fullscreen": False, "name": "Сора", "character": "miko"}
    ov = ui.Overlay(cfg, ui.Bridge())
    assert ov.height() == int((ui.H + ui.LABEL_H) * ov.scale)
    img = ov.grab().toImage()
    top = sum(img.pixelColor(x, 10).alpha() > 100 for x in range(img.width()))
    assert top > 20                                   # табелката с името е нарисувана горе
    cfg2 = dict(cfg, show_name=False)
    ov2 = ui.Overlay(cfg2, ui.Bridge())
    assert ov2.height() == int(ui.H * ov2.scale)
    ov.close()
    ov2.close()


def test_second_character_sprites_loaded_and_talk_held(app):
    sp = ui.Sprites(ui.ART / "miko" / "frames")
    if not sp.ok:
        pytest.skip("няма кадри на Сора")
    assert "pout" in sp.frames
    look = ui.Look()
    look.state = "talking"
    for m in (0.0, 0.9):
        look.mouth = m
        pm, _ = sp.pick(look)
        if not sp.talk_swap:
            assert pm is sp.frames["talk"]          # различна поза – държи я, не подскача
    look.state = "idle"
    look.pout_until = look.t + 3
    assert sp.pick(look)[0] is sp.frames["pout"]


def test_pout_is_expression_not_state(app):
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False}, ui.Bridge())
    ov.set_state("talking")
    ov.set_state("pout")
    assert ov.look.state == "talking" and ov.look.pout
    ov.close()


def test_go_monitor_single_screen_is_safe(app):
    cfg = {"side": "right", "wander": False, "hide_in_fullscreen": False}
    ov = ui.Overlay(cfg, ui.Bridge())
    before = ov.pos()
    ov.go_monitor("next")             # само един екран → нищо
    ov.go_monitor("1")
    ov.go_monitor("main")
    assert cfg.get("pos") is None or isinstance(cfg["pos"], list)
    ov.close()


def test_position_is_remembered_after_drag(app):
    cfg = {"side": "right", "wander": False, "hide_in_fullscreen": False}
    ov = ui.Overlay(cfg, ui.Bridge())
    p0 = QPointF(50, 50)
    g0 = QPointF(ov.mapToGlobal(QPoint(50, 50)))
    g1 = g0 - QPointF(200, 50)
    ov.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, p0, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    ov.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, p0, g1, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    ov.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, p0, g1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert cfg["pos"] == [ov.x(), ov.y()]
    ov2 = ui.Overlay(cfg, ui.Bridge())            # нов старт → същото място
    assert [ov2.x(), ov2.y()] == cfg["pos"]
    ov.close()
    ov2.close()


# ---------------------------------------------------------------- „скрий се“ = наднича от ръба на екрана

def _settle(ov, n=400):
    for _ in range(n):
        ov._last -= 0.05
        ov.tick()
        if ov.walk_target is None:
            break


def _peek_overlay(side):
    cfg = {"side": side, "wander": True, "hide_in_fullscreen": False, "name": "Сора"}
    b = ui.Bridge()
    ov = ui.Overlay(cfg, b)
    ov.show()
    return ov, b


@pytest.mark.parametrize("side", ["right", "left"])
def test_peek_goes_to_nearest_edge_and_stays_partly_visible(app, side):
    ov, b = _peek_overlay(side)
    home = ov.pos()
    b.peek(True)
    app.processEvents()
    assert ov.peeking == side and ov.isVisible() and not ov.user_hidden
    _settle(ov)
    g = ov._screen_rect()
    on_screen = min(ov.x() + ov.width(), g.right() + 1) - max(ov.x(), g.left())
    assert 0.25 * ov.width() < on_screen < 0.65 * ov.width(), on_screen     # полускрита
    assert not ov.mask().isEmpty()                                           # скритата част не се рисува
    b.visible(True)                                                          # „покажи се“ я връща
    app.processEvents()
    assert ov.peeking is None and ov.mask().isEmpty()
    _settle(ov)
    assert abs(ov.x() - home.x()) <= 2 and ov.y() == home.y()
    ov.close()


def test_peek_twice_keeps_the_original_place(app):
    ov, b = _peek_overlay("right")
    home = ov.pos()
    ov.set_peek(True)
    _settle(ov)
    ov.set_peek(True)
    ov.set_peek(False)
    _settle(ov)
    assert abs(ov.x() - home.x()) <= 2
    ov.set_peek(False)                      # без ефект, когато не наднича
    assert ov.peeking is None
    ov.close()


def test_peeking_does_not_wander_and_drag_cancels_it(app):
    ov, b = _peek_overlay("right")
    ov.set_peek(True)
    _settle(ov)
    x = ov.x()
    for _ in range(20):
        ov.wander()
    assert ov.walk_target is None and abs(ov.x() - x) <= 6
    p0 = QPointF(30, 50)
    g0 = QPointF(ov.mapToGlobal(QPoint(30, 50)))
    g1 = g0 - QPointF(300, 0)
    ov.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, p0, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    ov.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, p0, g1, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    ov.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, p0, g1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert ov.peeking is None and ov.mask().isEmpty()
    ov.close()


def test_peek_sways_a_little(app):
    ov, b = _peek_overlay("left")
    ov.set_peek(True)
    _settle(ov)
    xs = set()
    for _ in range(120):
        ov._last -= 0.05
        ov.look.t += 0.05
        ov.tick()
        xs.add(ov.x())
    assert 1 < len(xs) and max(xs) - min(xs) <= 12
    ov.close()


# ---------------------------------------------------------------- ходене без отделни кадри (клатушкане)

def test_walk_pose_ranges():
    seen_up = set()
    for i in range(200):
        angle, up, down = ui.walk_pose(i * 0.01)
        assert -5.01 <= angle <= 5.01 and 0.0 <= up <= 1.0 and abs(up + down - 1.0) < 1e-9
        seen_up.add(round(up, 1))
    assert len(seen_up) > 5                      # наистина се движи


def test_walking_sprite_animates_without_holes(app):
    sp = ui.Sprites(ui.ART / "miko" / "frames")
    if not sp.ok:
        pytest.skip("няма кадри на Сора")
    imgs = []
    for t in (0.0, 0.09, 0.17, 0.26, 0.35):
        look = ui.Look()
        look.walking, look.walk_dir, look.t = True, -1, t
        img = QImage(int(ui.W * 2), int(ui.H * 2), QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.scale(2, 2)
        ui.draw_sprite_walk(p, sp.frames["idle"], False, look, sp.base_h)
        p.end()
        imgs.append(img)
    assert len({bytes(i.constBits()) for i in imgs}) >= 4       # кадрите са различни
    # без „цепки“: по средата на героя (около кръста) има плътен хоризонтален ред във всеки кадър
    for img in imgs:
        y = int(img.height() * 0.6)
        run = best = 0
        for x in range(img.width()):
            run = run + 1 if img.pixelColor(x, y).alpha() > 200 else 0
            best = max(best, run)
        assert best > img.width() * 0.25


def test_overlay_uses_walk_animation_when_no_walk_frames(app, monkeypatch):
    ov = ui.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False, "character": "miko"}, ui.Bridge())
    if not ov.sprites.ok or any(k.startswith("walk") for k in ov.sprites.frames):
        ov.close()
        pytest.skip("няма кадри или вече има кадри за ходене")
    used = []
    monkeypatch.setattr(ui, "draw_sprite_walk", lambda *a, **k: used.append("walk"))
    monkeypatch.setattr(ui, "draw_sprite", lambda *a, **k: used.append("still"))
    ov.show()
    ov.look.walking = True
    ov.grab()
    ov.look.walking = False
    ov.grab()
    assert "walk" in used and "still" in used
    ov.close()
