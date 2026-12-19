"""Преглед на мишката, движенията и менюто с десния клик (pixie/ui.py + pixie/app.py) – offscreen, без прозорци.

Мишката и движенията се карат със същите помощници и фалшив часовник като в test_ui_matrix.py. Менюто се кара
през истинския pixie.app.main() в отделен процес (tests/review_menu_driver.py) с подменени говор, микрофон,
модели и браузър: така се пробват и редовете, и връзките им в app.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from pixie import ui
from test_ui_matrix import (  # noqa: F401  (фикстурите се ползват по име)
    activations, app, clock, desk, drag, make, press, release, rng, run, screen_area)

ROOT = Path(__file__).resolve().parent.parent


def inside(ov, area: QRect) -> bool:
    """Самата тя (без разширението за наклона) е изцяло в работната площ; 2 px отдолу са по замисъл (place)."""
    c = ov.content_pos()
    box = QRect(c.x(), c.y(), ov.width() - 2 * ov._pad_px(), ov.height())
    return area.adjusted(0, 0, 0, 2).contains(box)


def carry_to(ov, clock, target: QPoint, seconds: float = 0.5) -> None:
    """Хваща я за средата и я влачи до target (глобална точка), като пуска времето."""
    start = ov.mapToGlobal(QPoint(ov.width() // 2, 60))
    press(ov, start)
    drag(ov, start + QPoint(12, 0))
    drag(ov, target)
    run(ov, clock, seconds)


def settled(ov) -> bool:
    return (ov.swing == 0.0 and ov._pad == 0 and not ov.falling and not ov.held() and ov._press is None
            and ov.anim.interval() == 50)


# ======================================================================= мишка: пускане извън екрана


@pytest.mark.parametrize("gravity", [True, False])
@pytest.mark.parametrize("target", [(-500, 300), (5000, 300), (300, -400), (300, 9000), (-500, -500), (9000, 9000)])
def test_released_off_screen_she_comes_back_inside_and_settles(make, clock, gravity, target):
    """BUG: пуснеше ли я извън екрана, оставаше там (и мястото се запомняше извън екрана)."""
    ov = make(gravity=gravity)
    ov.show()
    carry_to(ov, clock, QPoint(*target))
    release(ov, QPoint(*target))
    run(ov, clock, 8)
    assert inside(ov, screen_area()), (ov.geometry(), screen_area())
    assert settled(ov)
    px, py = ov.cfg["pos"]
    assert screen_area().contains(QPoint(px + ov.width() // 2, py + ov.height() // 2))
    assert ov.home_x == ov.x()


def test_released_in_the_middle_stays_where_she_was_put(make, clock):
    ov = make(gravity=False)
    ov.show()
    g = screen_area()
    carry_to(ov, clock, QPoint(g.center().x(), g.center().y()))
    release(ov, QPoint(g.center().x(), g.center().y()))
    run(ov, clock, 8)
    assert inside(ov, g) and ov.cfg["pos"][1] < g.bottom() - ov.height()      # не е лепната на пода


def test_dragged_across_fake_monitors_and_released_far_away_lands_on_nearest(make, clock, desk, monkeypatch):
    monkeypatch.setattr(ui.Overlay, "grab_cursor", lambda self, on: None)      # в фалшивия QApplication няма курсор
    ov = make(gravity=True)
    ov.show()
    for target, mon in (((9000, 300), "right"), ((-9000, 300), "left"), ((2500, 5000), "right"), ((100, -900), "main")):
        carry_to(ov, clock, QPoint(*target))
        release(ov, QPoint(*target))
        run(ov, clock, 8)
        assert inside(ov, desk[mon].availableGeometry()), (target, mon, ov.geometry())
        assert settled(ov)


def test_dragged_onto_another_monitor_stays_there(make, clock, desk, monkeypatch):
    monkeypatch.setattr(ui.Overlay, "grab_cursor", lambda self, on: None)
    ov = make(gravity=False)
    ov.show()
    target = QPoint(3000, 400)
    carry_to(ov, clock, target)
    release(ov, target)
    run(ov, clock, 8)
    assert inside(ov, desk["right"].availableGeometry())
    assert ov.cfg["side"] in ("left", "right") and ov.home_x == ov.x()


# ======================================================================= мишка: клик, двоен клик, бърз клик


def test_rapid_clicks_each_count_and_nothing_moves(make, clock):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    ov.show()
    start = ov.pos()
    for _ in range(30):
        g = ov.mapToGlobal(QPoint(50, 60))
        press(ov, g)
        clock.advance(0.03)
        release(ov, g)
    assert len(clicks) == 30 and ov.pos() == start and "pos" not in ov.cfg
    run(ov, clock, 1)
    assert settled(ov)


def test_double_click_event_is_two_clicks_not_a_stuck_press(make, clock):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    ov.show()
    g = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g)
    release(ov, g)
    ev = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(ov.mapFromGlobal(g)), QPointF(g), Qt.LeftButton,
                     Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(ov, ev)
    release(ov, g)
    assert len(clicks) == 2 and ov._press is None and not ov.held()


def test_right_click_during_a_drag_does_not_open_the_menu_and_lets_go_cleanly(make, clock):
    """BUG: менюто (то взема мишката) се отваряше насред влаченето – лявото пускане се губеше и тя оставаше висяща."""
    menus = []
    ov = make(on_menu=menus.append)
    ov.show()
    g = screen_area()
    carry_to(ov, clock, QPoint(g.center().x(), g.center().y()))
    press(ov, QPoint(g.center().x(), g.center().y()), Qt.RightButton)
    assert menus == [] and ov.held()
    release(ov, QPoint(g.center().x(), g.center().y()))
    run(ov, clock, 8)
    assert settled(ov)
    press(ov, ov.mapToGlobal(QPoint(50, 60)), Qt.RightButton)          # свободна е → менюто се отваря
    assert len(menus) == 1


def test_a_new_press_during_a_hold_cannot_leave_her_stuck(make, clock):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    ov.show()
    g = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g)
    run(ov, clock, 0.5)                          # задържана на място → хваната
    assert ov.held()
    press(ov, g)                                 # втори натиск (загубено пускане)
    release(ov, g)
    run(ov, clock, 6)
    assert clicks == [1] and settled(ov)


def test_drag_then_throw_swing_settles_upright(make, clock):
    ov = make(gravity=True)
    ov.show()
    g = screen_area()
    carry_to(ov, clock, QPoint(g.left() + 100, g.top() + 100), seconds=0.1)
    drag(ov, QPoint(g.right() - 100, g.top() + 150))
    run(ov, clock, 0.05)
    drag(ov, QPoint(g.left() + 50, g.top() + 200))
    release(ov, QPoint(g.left() + 50, g.top() + 200))
    run(ov, clock, 10)
    assert settled(ov) and inside(ov, g)


# ======================================================================= движения


def test_dance_ends_by_itself_and_goes_back_to_idle(make, clock):
    ov = make()
    ov.show()
    ov.do_act("dance")
    run(ov, clock, 2)
    assert ov.look.acting == "dance"
    run(ov, clock, 7)
    assert ov.look.acting == "" and ov.look.state == "idle"


def test_sit_holds_until_stand_and_stand_ends_it(make, clock):
    ov = make()
    ov.show()
    ov.do_act("sit")
    run(ov, clock, 120)
    assert ov.look.acting == "sit"
    ov.do_act("stand")
    run(ov, clock, 1)
    assert ov.look.acting == ""
    ov.do_act("stand")                           # „Стани“ без да седи – нищо лошо
    run(ov, clock, 0.5)
    assert ov.look.acting == ""


def test_wave_and_cheer_are_short(make, clock):
    ov = make()
    ov.show()
    for act, secs in (("wave", 1.4), ("cheer", 1.5)):
        ov.do_act(act)
        assert ov.look.acting == act
        run(ov, clock, secs + 0.5)
        assert ov.look.acting == ""


def test_two_animations_back_to_back_the_last_wins(make, clock):
    ov = make()
    ov.show()
    ov.do_act("dance")
    run(ov, clock, 1)
    ov.do_act("sit")
    assert ov.look.acting == "sit"
    ov.do_act("wave")
    run(ov, clock, 2)
    assert ov.look.acting == ""
    ov.do_act("nonsense")                        # непознато име – без изключение и без промяна
    assert ov.look.acting == ""


def test_dragging_during_dance_stops_it_and_she_settles(make, clock):
    ov = make()
    ov.show()
    ov.do_act("dance")
    g = screen_area()
    carry_to(ov, clock, QPoint(g.center().x(), g.center().y()), seconds=0.3)
    assert ov.look.acting == ""                  # хващането прекъсва танца
    release(ov, QPoint(g.center().x(), g.center().y()))
    run(ov, clock, 8)
    assert settled(ov) and ov.look.acting == ""


def test_click_during_dance_does_not_break_it(make, clock):
    clicks = []
    ov = make(on_click=lambda: clicks.append(1))
    ov.show()
    ov.do_act("dance")
    run(ov, clock, 1)
    g = ov.mapToGlobal(QPoint(50, 60))
    press(ov, g)
    release(ov, g)
    assert clicks == [1] and ov.look.acting == "dance"
    run(ov, clock, 8)
    assert ov.look.acting == "" and settled(ov)


def test_walking_cancels_sit_and_dance_and_arrives(make, clock):
    ov = make()
    ov.show()
    ov.do_act("sit")
    ov.go_side("left")
    assert ov.look.acting == "" and ov.look.walking
    run(ov, clock, 10)
    assert ov.walk_target is None and not ov.look.walking and inside(ov, screen_area())
    ov.go_side("right")
    ov.do_act("dance")                           # танц по време на ходене → спира да ходи
    assert ov.look.acting == "dance" and ov.walk_target is None and not ov.look.walking


def test_animation_requested_while_hidden_or_asleep_is_harmless(make, clock):
    ov = make()
    ov.show()
    ov.set_user_visible(False)
    ov.do_act("dance")
    run(ov, clock, 10)
    assert not ov.isVisible() and ov.look.acting == ""            # изтанцувано е на скришно и е свършило
    ov.set_user_visible(True)
    assert ov.isVisible()
    ov.set_state("sleeping")
    ov.do_act("sit")
    run(ov, clock, 1)
    ov.set_state("idle")
    ov.do_act("stand")
    run(ov, clock, 1)
    assert ov.look.acting == "" and ov.look.state == "idle"


def test_hide_and_show_return_her_to_the_same_place(make, clock):
    ov = make()
    ov.show()
    before = ov.pos()
    ov.set_peek(True)
    run(ov, clock, 10)
    assert ov.peeking in ("left", "right")
    ov.set_user_visible(True)
    run(ov, clock, 10)
    assert ov.peeking is None and ov.pos() == before and ov.mask().isEmpty()


def test_dragged_out_of_peek_then_released_is_fully_on_screen(make, clock):
    ov = make()
    ov.show()
    ov.set_peek(True)
    run(ov, clock, 10)
    g = screen_area()
    carry_to(ov, clock, QPoint(g.left() - 300, g.center().y()))
    assert ov.peeking is None
    release(ov, QPoint(g.left() - 300, g.center().y()))
    run(ov, clock, 8)
    assert inside(ov, g) and settled(ov) and ov.mask().isEmpty()


def test_timers_are_calm_when_nothing_happens(make, clock):
    ov = make(keep_timers=True)
    ov.show()
    assert ov.anim.interval() == 50 and not ov.fs_timer.isActive()        # без цял-екран проверка няма таймер
    assert ov.wander_timer.isActive() and ov.wander_timer.isSingleShot()
    carry_to(ov, clock, QPoint(300, 300))
    assert ov.anim.interval() == 16               # докато я носиш – гладко
    release(ov, QPoint(300, 300))
    run(ov, clock, 10)
    assert ov.anim.interval() == 50                # после пак пести


# ======================================================================= размер


@pytest.mark.parametrize("start", ["left", "right", "dragged"])
def test_every_size_keeps_her_fully_on_screen_and_the_bubble_with_her(make, clock, start):
    ov = make(side="left" if start == "left" else "right")
    ov.show()
    g = screen_area()
    if start == "dragged":
        carry_to(ov, clock, QPoint(g.center().x(), g.top() + 40))
        release(ov, QPoint(g.center().x(), g.top() + 40))
        run(ov, clock, 8)
    ov.say("Здравей! Как си днес?", "me")
    for v in (0.5, 1.0, 1.5, 2.0, 2.5, 0.5, 2.5, 1.0):
        ov.set_size(v)
        run(ov, clock, 0.2)
        assert inside(ov, g), (v, ov.geometry(), g)
        assert ov.cfg["scale"] == v
        if ov.bubble.isVisible():
            assert abs(ov.bubble.geometry().center().x() - ov.geometry().center().x()) < ov.bubble.width()
            assert g.contains(ov.bubble.geometry().adjusted(0, 0, -1, -1)) or ov.bubble.y() < g.top() + 1


def test_size_out_of_range_is_clamped(make):
    ov = make()
    ov.show()
    ov.set_size(99)
    assert ov.cfg["scale"] == ov.SIZE_MAX
    ov.set_size(-3)
    assert ov.cfg["scale"] == ov.SIZE_MIN


def test_ask_box_opens_inside_the_screen_at_any_size(make, clock):
    ov = make()
    ov.show()
    g = screen_area()
    for v in (0.5, 2.5):
        ov.set_size(v)
        ov.open_ask()
        assert g.contains(ov.ask.geometry()), (v, ov.ask.geometry(), g)
        ov.ask.hide()


# ======================================================================= менюто (истинският app.main в друг процес)


@pytest.fixture(scope="module")
def menu_run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("menu")
    out = tmp / "out.json"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PIXIE_SILENT="1", PIXIE_DATA=str(tmp / "data"),
               PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, "-I", str(ROOT / "tests" / "review_menu_driver.py"), str(out)],
                          env=env, capture_output=True, text=True, timeout=120, cwd=str(tmp))
    assert out.exists(), proc.stdout + proc.stderr
    return json.loads(out.read_text(encoding="utf-8"))


def test_menu_every_row_runs_without_exceptions(menu_run):
    assert menu_run["errors"] == [] and menu_run["rc"] == 0 and menu_run["quit"] is True


def test_menu_animation_rows_start_their_animation(menu_run):
    assert menu_run["anim"] == {"Танцувай": "dance", "Седни": "sit", "Стани": "", "Помахай": "wave",
                                "Подскочи": "cheer"}


def test_menu_go_left_right_hide_show(menu_run):
    assert menu_run["left"][0] == "left" and menu_run["left"][2] is True
    assert menu_run["right"][0] == "right" and menu_run["right"][2] is True
    assert menu_run["hide"][0] in ("left", "right")                      # наднича от ръба
    assert menu_run["show"] == [None, True]


def test_menu_write_row_opens_the_box_and_sends_the_text(menu_run):
    assert menu_run["ask_open"] is True and menu_run["ask_texts"][-1] == "здравей" and menu_run["ask_closed"]


def test_menu_rename_box(menu_run):
    r = menu_run["rename"]
    assert all(v[0] and not v[2] for v in r.values())                    # отваря се и се затваря с Enter
    assert r["Рижа"][1] == "Рижа" and r["Mika"][1] == "Mika" and r["Мими 🌸"][1] == "Мими 🌸"
    assert r["  Лили  "][1] == "Лили"                                    # краищата се подрязват
    for bad in ("ab", "", "x" * 40, "😀😀😀"):                           # невалидните не сменят името
        assert r[bad][1] == "Мими 🌸"
    assert menu_run["escape"] == [False, True]                           # Escape затваря и нищо не праща


def test_menu_size_slider_min_max_keeps_her_on_screen(menu_run):
    for v, (scale, x, y, w, h, sl, st, sr, sb) in menu_run["scale"].items():
        assert scale == int(v) / 100
        assert sl <= x and x + w - 1 <= sr and st <= y and y + h - 1 <= sb + 2, (v, x, y, w, h)


def test_menu_language_rows_switch_and_translate(menu_run):
    langs = menu_run["lang"]
    assert list(langs) == ["bg", "en", "ru", "de", "es"]
    bg = menu_run["menu_bg"]
    for code, d in langs.items():
        assert d["current"] == code and d["cfg"] == code and len(d["checked"]) == 1
        assert len(d["labels"]) == len(bg)
        if code != "bg":
            # поне всички редове с думи се превеждат (празният е плъзгачът, а „Анимации“ е еднакво на bg и ru)
            same = [a for a, b in zip(bg, d["labels"]) if a and a == b]
            assert len(same) <= 1, (code, same)


def test_menu_is_freed_after_closing(menu_run):
    """BUG: всяко отваряне на менюто оставяше ново меню закачено за прозорчето на героя (теч)."""
    assert menu_run["menus_opened"] > 10 and menu_run["menus_alive"] == 0
