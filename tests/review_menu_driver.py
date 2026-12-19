"""Помощник за tests/test_review_ui.py: пуска истинския pixie.app.main() в отделен процес (offscreen, без микрофон,
глас, модели и браузър – всичко това е подменено с празни кукли), отваря менюто с десния клик и пуска всеки ред.
Събраното пише като JSON в файла от argv[1]. Не е тест сам по себе си (името не започва с test_)."""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PIXIE_SILENT"] = "1"

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer          # noqa: E402
from PySide6.QtGui import QKeyEvent                            # noqa: E402
from PySide6.QtWidgets import QApplication, QSlider            # noqa: E402

OUT = Path(sys.argv[1])
facts: dict = {"errors": []}


class Dummy:
    """Кукла: всичко върви, нищо не прави (говор, преписване, браузър…)."""

    def __init__(self, *a, **k):
        self.device, self.speaking, self.names, self.link = "cpu", False, {}, self

    def __getattr__(self, name):
        return lambda *a, **k: None


def main() -> None:
    from pixie import app as appmod, assistant as assistant_mod, brave, browser, config, i18n, pc, speak, stt, ui
    speak.Speaker, speak.make_engine = Dummy, lambda cfg: None
    stt.Whisper, browser.Browser, brave.BraveBrowser, brave.BraveLink, pc.Apps = Dummy, Dummy, Dummy, Dummy, Dummy
    cap: dict = {"menus": [], "texts": []}

    def guarded():
        try:
            drive()
        except Exception:
            facts["errors"].append(traceback.format_exc())
        QApplication.quit()

    class Ov(ui.Overlay):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            cap["ov"] = self
            QTimer.singleShot(200, guarded)
            QTimer.singleShot(20000, QApplication.quit)         # предпазител: ако нещо увисне

    class As(assistant_mod.Assistant):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            cap["assistant"] = self

        def on_text(self, text, *a, **k):
            cap["texts"].append(text)

    ui.Overlay, assistant_mod.Assistant = Ov, As
    ui.Menu.exec = lambda self, *a: cap["menus"].append(self)      # менюто не се показва – само се подава на теста
    config.DATA.mkdir(parents=True, exist_ok=True)
    (config.DATA / "settings.json").write_text(json.dumps({"intents": False, "packs": False, "wander": False,
                                                           "hide_in_fullscreen": False, "language": "bg"}))

    def open_menu():
        cap["ov"].on_menu(QPoint(60, 60))
        return cap["menus"][-1]

    def named(menu):
        return {a.text(): a for a in menu.actions() if not a.isSeparator()}

    def boxes():
        return [w for w in QApplication.topLevelWidgets() if isinstance(w, ui.AskBox) and w is not cap["ov"].ask]

    def lang_submenu(menu):
        return next(a.menu() for a in menu.actions()
                    if a.menu() is not None and a.menu().actions() and a.menu().actions()[0].isCheckable())

    def drive() -> None:
        ov = cap["ov"]
        m = open_menu()
        facts["menu_bg"] = [a.text() for a in m.actions() if not a.isSeparator()]
        by = named(m)
        # --- анимации
        sub = by["Анимации"].menu()
        facts["anim_labels"] = [a.text() for a in sub.actions()]
        facts["anim"] = {}
        for a in sub.actions():
            ov.look.act_until = 0.0
            a.trigger()
            facts["anim"][a.text()] = ov.look.acting
        # --- ляво / дясно / скрий / покажи
        by["Иди вляво"].trigger()
        facts["left"] = [ov.cfg["side"], ov.walk_target, ov.look.walking]
        by["Иди вдясно"].trigger()
        facts["right"] = [ov.cfg["side"], ov.walk_target, ov.look.walking]
        by["Скрий се"].trigger()
        facts["hide"] = [ov.peeking, ov.isVisible()]
        by["Покажи се"].trigger()
        facts["show"] = [ov.peeking, ov.isVisible()]
        # --- голяма версия
        facts["size_enabled"] = by["Голяма версия"].isEnabled()
        by["Голяма версия"].trigger()
        facts["size_texts"] = list(cap["texts"])
        # --- „Ще ти пиша“
        by["Ще ти пиша"].trigger()
        facts["ask_open"] = ov.ask.isVisible()
        ov.ask.edit.setText("здравей")
        ov.ask.edit.returnPressed.emit()
        facts["ask_texts"] = list(cap["texts"])
        facts["ask_closed"] = not ov.ask.isVisible()
        # --- „Име…“
        facts["rename"] = {}
        for name in ("Рижа", "Mika", "Мими 🌸", "ab", "", "x" * 40, "😀😀😀", "  Лили  "):
            named(open_menu())["Име…"].trigger()
            rb = boxes()[-1]
            opened = rb.isVisible()
            rb.edit.setText(name)
            rb.edit.returnPressed.emit()
            facts["rename"][name] = [opened, ov.cfg.get("name"), rb.isVisible()]
        named(open_menu())["Име…"].trigger()                     # Escape затваря, без да праща
        rb = boxes()[-1]
        before = ov.cfg.get("name")
        rb.edit.setText("Ненужно")
        QApplication.sendEvent(rb, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        facts["escape"] = [rb.isVisible(), ov.cfg.get("name") == before]
        # --- размер
        facts["scale"] = {}
        m = open_menu()
        sl = m.findChild(QSlider)
        scr = QApplication.primaryScreen().availableGeometry()
        for v in (sl.maximum(), sl.minimum(), 100, sl.maximum()):
            sl.setValue(v)
            facts["scale"][str(v)] = [ov.cfg["scale"], ov.x(), ov.y(), ov.width(), ov.height(),
                                      scr.left(), scr.top(), scr.right(), scr.bottom()]
        # --- език (всички)
        facts["lang"] = {}
        for code, info in i18n.LANGUAGES.items():
            sub = lang_submenu(open_menu())
            next(a for a in sub.actions() if a.text() == info["name"]).trigger()
            m2 = open_menu()
            facts["lang"][code] = {"current": i18n.current(), "cfg": ov.cfg.get("language"),
                                   "labels": [a.text() for a in m2.actions() if not a.isSeparator()],
                                   "checked": [a.text() for a in lang_submenu(m2).actions() if a.isChecked()]}
        # --- менюто не остава закачено за прозорчето след затварянето
        import shiboken6
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete.value)
        facts["menus_alive"] = sum(1 for x in cap["menus"][:-1] if shiboken6.isValid(x))
        facts["menus_opened"] = len(cap["menus"])
        # --- изход (същият ред, само че на сегашния език)
        [a for a in open_menu().actions() if not a.isSeparator()][-1].trigger()
        facts["quit"] = True

    try:
        facts["rc"] = appmod.main(["--no-mic", "--no-llm", "--quiet"])
    finally:
        OUT.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")


main()
