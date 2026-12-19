"""Пускане на Пикси: python -m pixie   (или Pixie.pyw – без черен прозорец)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

from . import config


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pixie")
    ap.add_argument("--no-mic", action="store_true", help="без микрофон (само клик и меню)")
    ap.add_argument("--no-llm", action="store_true", help="без езиков модел")
    ap.add_argument("--quiet", action="store_true", help="без поздрав")
    ap.add_argument("--say", help="изпълни команда като текст (тест)")
    ap.add_argument("--exit-after", type=float, default=0, help="излез след толкова секунди (тест)")
    args = ap.parse_args(argv)

    cfg = config.load()
    log = config.setup_logging()
    from . import i18n
    cfg["language"] = i18n.set_language(cfg.get("language"))     # какво казва/показва, слуша и с какъв глас
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

    from PySide6.QtCore import QLockFile, QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    config.DATA.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(config.DATA / "pixie.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        log.info("Пикси вече работи")
        return 0

    from . import pc
    from .assistant import Assistant, greeting
    from .browser import Browser
    from .llm import LLM
    from .speak import Speaker, make_engine
    from .stt import Whisper
    from PySide6.QtGui import QPixmap
    from PySide6.QtGui import QColor
    from .ui import AskBox, Bridge, MenuPic, Overlay, SliderSpec, Tray, build_menu

    bridge = Bridge()
    listener = None
    assistant_ref: list = []
    def mic_mode():
        """off – не слуша изобщо; click – микрофонът се отваря само като я кликнеш; always – чака името си."""
        if not cfg.get("listen", True):
            return "off"
        return "click" if cfg.get("listen_mode", "always") == "click" else "always"

    nap = {"asleep": False, "since": time.monotonic()}      # сън на микрофона (виж mic_sleep по-долу)
    # с прекъсване с глас ушите остават отворени, докато тя говори (асистентът сам отсява собствения ѝ глас)
    barge = bool(cfg.get("barge_in", True))

    def speak_start():
        bridge.state("talking")
        if listener is not None and not barge:
            listener.deafen(60)

    def speak_end():
        bridge.state("idle")
        if listener is not None and not barge:
            listener.undeafen_after(0.4)
        if assistant_ref:
            assistant_ref[0].speech_ended()

    speaker = Speaker(make_engine(cfg), volume=cfg["volume"],
                      on_mouth=bridge.mouth, on_start=speak_start, on_end=speak_end,
                      play=os.environ.get("PIXIE_SILENT") != "1",
                      mic_device=cfg.get("mic_out_device"), mic_monitor=cfg.get("mic_monitor", True))
    speaker.names = i18n.spoken_names(cfg)            # „Pixie“ се казва „Пикси“ (на bg/ru)
    full = Whisper(cfg["stt_model"], cfg["stt_device"], cfg["stt_threads"] + 2, cfg["language"])
    # на видеокартата точният модел е по-бърз от „бързия“ на процесора → един модел за всичко
    fast = full if full.device == "cuda" or cfg["stt_model"] == cfg["stt_fast_model"] else \
        Whisper(cfg["stt_fast_model"], "cpu", cfg["stt_threads"], cfg["language"])
    llm = None if args.no_llm else LLM(cfg["llm_model"], cfg["llm_port"], cfg["llm_ctx"], cfg["llm_gpu_layers"],
                                       cfg["llm_idle_unload_s"], character=str(cfg.get("character", "pixie")).removesuffix("_big"),
                                       server_kind=cfg.get("llm_server", "auto"))
    if llm is not None:
        llm.name = str(cfg.get("name") or "") or None     # ако човекът ѝ е дал свое име – представя се с него
    if llm is not None and os.environ.get("PIXIE_SILENT") != "1":
        llm.prewarm()        # мозъкът се зарежда още при пускане, за да не чака първият отговор 2-3 s
    browser = Browser(cfg["browser_channel"], lang=cfg["search_lang"])
    brave = None
    try:
        from .brave import BraveBrowser, BraveLink
        brave = BraveBrowser(BraveLink(int(cfg.get("brave_port", 8777))), lang=cfg["search_lang"])
    except Exception:
        log.exception("Brave връзката не тръгна")
    apps = pc.Apps()
    threading.Thread(target=apps.load, daemon=True).start()

    matcher = None
    if cfg.get("intents", True):
        from .intents import IntentMatcher
        matcher = IntentMatcher(threads=int(cfg.get("intent_threads", 3)))
        matcher.language = i18n.current()    # + примерите на избрания език
        matcher.start()                      # зарежда се на заден план; няма ли модел → всичко е както преди
    store = None
    if cfg.get("packs", True):
        from .packs import PackStore
        store = PackStore()
        store.ensure_file()
    voice = None
    try:
        from .voiceid import VoiceId
        voice = VoiceId(threshold=float(cfg.get("voice_id_min", 0.30)), threads=int(cfg.get("voice_id_threads", 2)))
        voice.enabled = bool(cfg.get("voice_id", False))
        if voice.active:                     # моделът за глас се зарежда отсега, за да не бави първата команда
            threading.Thread(target=voice.warm, name="pixie-voiceid-warm", daemon=True).start()
    except Exception:
        log.exception("разпознаването на гласа не тръгна")
    from . import screen as screen_mod, ui_click
    assistant = Assistant(cfg, speaker, fast, full, llm, browser, apps, pc, bridge, brave=brave,
                          intents=matcher, packs=store, voiceid=voice, screen=screen_mod, clicker=ui_click)
    assistant.save_cfg = lambda: config.save(cfg)
    assistant_ref.append(assistant)
    # гласът се зарежда отсега и кратките готови реплики се приготвят предварително (после тръгват веднага)
    if hasattr(speaker, "warm") and os.environ.get("PIXIE_SILENT") != "1":
        from .assistant import ACK
        speaker.warm([i18n.tr(s) for s in ACK + ["Тук съм!", "Отивам!", "Местя се!", "Минавам!", "Ето ме тук!",
                                                 "Пратих го.", "Добре, изтрих го.", "Звукът е пуснат.",
                                                 "Добре, няма проблем.", "Опа, нещо се обърка. Пробвай пак.",
                                                 "Не намирам такъв таб."]])
    # бързият път (преписи още докато говориш) има смисъл само с Whisper на видеокартата
    stream = bool(cfg.get("fast_listen", True)) and full.device == "cuda"
    assistant.fast = stream

    def save_settings():
        try:
            config.save(cfg)
        except OSError:
            log.exception("настройките не се записаха")

    def quit_all():
        try:
            config.save(cfg)
        except OSError:
            pass
        assistant.shutdown()
        speaker.stop()
        if listener is not None:
            listener.stop()
        if voice is not None:
            voice.shutdown()
        if llm is not None:
            llm.shutdown()
        if brave is not None:
            brave.link.shutdown()
        browser.shutdown()
        app.quit()

    # кадърът, който показва движението в менюто (картинка на сегашния герой в тази поза)
    POSE = {"dance": "dance_1", "sit": "sit_1", "stand": "idle", "wave": "wave_1", "cheer": "cheer_2"}

    def anim_rows():
        """Движенията в подменюто „Анимации“ – всяко с малка картинка на героя в тази поза (без кадри – линейна
        иконка); тези без картинки за сегашния герой са сиви."""
        frames = config.ART / str(cfg.get("character", "pixie")) / "frames"
        have = overlay.sprites.frames
        rows = []
        for label, act, first, what in (("Танцувай", "dance", "dance_0", "танца"), ("Седни", "sit", "sit_1", "сядането"),
                                        ("Стани", "stand", "", ""), ("Помахай", "wave", "wave_0", "махането"),
                                        ("Подскочи", "cheer", "cheer_0", "подскока")):
            missing = "" if not first or (frames / (first + ".png")).exists() else \
                f"Липсват картинките за {what}. " + config.support_line(cfg)
            icon = MenuPic(have[POSE[act]], "pose") if POSE[act] in have else act   # иначе – иконката със същото име
            rows.append((label, lambda a=act: bridge.act(a), icon, missing))
        return rows

    faces: dict = {}

    def face_of(character: str):
        """Лицето на героя за подменюто „Герой“ (зарежда се веднъж)."""
        if character not in faces:
            pm = QPixmap(str(config.ART / character / "frames" / "idle.png"))
            faces[character] = MenuPic(pm, "face") if not pm.isNull() else ""
        return faces[character]

    def character_rows(base: str) -> list:
        """Подменю „Герой“ – само ако има повече от един (в пакета за клиент е само нейният)."""
        chars = config.characters()
        if len(chars) < 2:
            return []
        rows = [(name, lambda c=c: assistant.set_character(c), face_of(c), "", c == base) for c, name in chars]
        return [("Герой", rows, "moves")]

    def menu_actions():
        big = str(cfg.get("character", "")).endswith("_big")
        base = str(cfg.get("character", "pixie")).removesuffix("_big")
        no_big = "" if big or (config.ART / (base + "_big") / "frames" / "idle.png").exists() else \
            "Липсват картинките за голямата версия. " + config.support_line(cfg)
        return [
            ("Ще ти пиша", lambda: overlay.open_ask(), "write"),
            ("Анимации", anim_rows(), "moves"),
            ("Иди вляво", lambda: bridge.side("left"), "left"),
            ("Иди вдясно", lambda: bridge.side("right"), "right"),
            ("Скрий се", lambda: bridge.peek(True), "hide"),
            ("Покажи се", lambda: bridge.visible(True), "show"),
            ("Чиби версия" if big else "Голяма версия",
             lambda: assistant.on_text("стани малка" if big else "стани голяма", True), "size", no_big),
            *character_rows(base),
            ("Име…", lambda: open_rename(), "name"),
            ("Език", [(info["name"], lambda code=code: assistant.set_language(code), "", "", code == i18n.current())
                      for code, info in i18n.LANGUAGES.items()], "language"),
            ("Размер", SliderSpec(float(cfg.get("scale", 1.0)), overlay.SIZE_MIN, overlay.SIZE_MAX,
                                  on_change=overlay.set_size, on_done=lambda _v: save_settings()), "scale"),
            ("-", None),
            ("Изход", quit_all, "quit"),
        ]

    def menu_head():
        """Най-горе в менюто: името ѝ и какво прави в момента."""
        name = cfg.get("name") or "Pixie"
        if listener is None:
            return name, "Без микрофон", "off"
        if mic_mode() == "off":
            return name, "Не слуша – микрофонът е спрян", "off"
        if nap["asleep"] and nap.get("quiet"):
            return name, "Кликни ме, за да те чуя", "sleep"
        if nap["asleep"]:
            return name, "Спи – кликни я", "sleep"
        return name, ("Слуша само теб" if voice is not None and voice.active else "Слуша те"), "on"

    def make_menu(parent):
        missing = [] if overlay.sprites.ok else ["Липсват картинките на героя. " + config.support_line(cfg)]
        return build_menu(parent, menu_actions(), header=menu_head,
                          face=overlay.sprites.frames.get("idle"), accent=overlay.accent, notes=missing)

    def show_menu(pos) -> None:
        """Десен клик: ново меню при всяко отваряне (надписите са на сегашния език) и прибиране след затварянето –
        иначе всяко отваряне оставя меню (с подменюта и плъзгач) закачено за прозорчето ѝ."""
        menu = make_menu(overlay)
        try:
            menu.exec(pos)
        finally:
            menu.deleteLater()

    overlay = Overlay(cfg, bridge, on_click=lambda: clicked(), on_menu=show_menu,
                      fullscreen_check=lambda hwnd: pc.foreground_fullscreen(os.getpid(), hwnd))
    tray = Tray(lambda: make_menu(None),
                on_toggle=lambda: bridge.visible(not overlay.isVisible()),
                name=str(cfg.get("name") or ""), character=str(cfg.get("character") or ""))
    overlay.on_character = lambda ch: tray.show_character(str(cfg.get("name") or ""), ch)
    tray.show()
    bridge.sig_quit.connect(quit_all)
    overlay.on_grab = lambda asleep: (mic_wake(), assistant.poked()) if asleep else None   # будят я с бутане
    overlay.ask.sent.connect(lambda said: assistant.on_text(said, True))    # написаното е като казано на нея
    rename_box = AskBox(overlay.accent)                    # менюто → „Име…“: пишеш новото име и Enter

    def renamed(name: str) -> None:
        if assistant.rename(name):
            tray.show_character(str(cfg.get("name") or ""), str(cfg.get("character") or ""))
            overlay.update()
    rename_box.sent.connect(renamed)

    def open_rename() -> None:
        rename_box.accent = QColor(overlay.accent)
        rename_box.open_at(overlay._bubble_anchor())
        rename_box.edit.setPlaceholderText(i18n.tr("Как да се казвам? Напиши име и натисни Enter"))
        rename_box.edit.setText(str(cfg.get("name") or ""))
        rename_box.edit.selectAll()
    overlay.show()

    if not args.no_mic:
        from .listen import Listener
        listener = Listener(assistant.on_phrase, cfg.get("mic_device"), cfg.get("vad_level", 3),
                            on_event=assistant.on_listen_event if stream else None,
                            api=cfg.get("mic_api", "wasapi"), min_ms=assistant.min_voiced_ms,
                            end_silence_ms=int(cfg.get("end_silence_ms", 600)) if stream else 650,
                            quiet_db=float(cfg.get("quiet_db", -35)) if stream else 0.0)
        if mic_mode() != "always":
            nap["asleep"], nap["quiet"] = True, True        # не слуша постоянно → микрофонът не се отваря сега
        elif not listener.start():
            bridge.bubble("Не намирам микрофон 🎤 – кликни ме, за да ме ползваш.", "me")
            listener = None
        if listener is not None and stream:
            # моделът за преписи се зарежда отсега, за да не се чака при първата фраза
            threading.Thread(target=full.warm, name="pixie-stt-warm", daemon=True).start()

    # ---- сън: ако дълго не ѝ говориш, микрофонът се ЗАТВАРЯ изцяло (нищо не се слуша и не се преписва);
    #      събужда се с клик върху нея (или от менюто)
    def mic_sleep():
        if listener is None or nap["asleep"]:
            return
        nap["asleep"] = True
        listener.stop()
        listener.seg.reset()
        assistant.sleeping = True
        bridge.state("sleeping")
        bridge.bubble("Заспах и не слушам. Кликни ме, за да се събудя.", "me")
        log.info("микрофонът е затворен (дълго без команди)")

    def mic_close():
        """Режим „само след клик“: затваря микрофона тихо, без да заспива – чака следващия клик."""
        if listener is None or nap["asleep"]:
            return
        nap["asleep"], nap["quiet"] = True, True
        listener.stop()
        listener.seg.reset()
        bridge.state("idle")
        log.info("микрофонът е затворен (слуша само след клик)")

    def mic_wake():
        if listener is None or not nap["asleep"] or mic_mode() == "off":
            return
        quiet = nap.pop("quiet", False)
        nap["asleep"] = False
        nap["since"] = time.monotonic()
        assistant.sleeping = False
        ok = listener.start()
        bridge.bubble(("Слушам те." if quiet else "Будна съм, слушам те.") if ok else "Не мога да отворя микрофона 🎤", "me")
        log.info("микрофонът е отворен пак: %s", ok)

    def nap_check():
        mins = float(cfg.get("auto_sleep_min", 10) or 0)
        if mins <= 0 or listener is None or nap["asleep"] or mic_mode() != "always":
            return
        last = max(assistant.last_interaction, nap["since"])
        if time.monotonic() - last > mins * 60 and not speaker.speaking:
            mic_sleep()

    def mode_check():
        """Държи микрофона според избраното положение и казва на екрана какво е то (точката до името)."""
        if listener is None:
            bridge.mic("off")
            return
        # времето за слушане без името е изтекло и нова фраза не е дошла → вече не „слуша“ (ръката от ухото пада);
        # иначе в тишина остава с ръка зад ухото до следващия звук
        if (overlay.look.state == "listening" and not assistant.push_to_talk and assistant.mic_idle()
                and not listener.seg.active):
            bridge.state("idle")
        mode = mic_mode()
        if mode == "always":
            if nap["asleep"] and nap.get("quiet"):       # върнали са я на постоянно слушане
                mic_wake()
        elif not nap["asleep"] and (mode == "off" or (assistant.mic_idle() and not listener.seg.active)):
            mic_close()                                  # спрян – веднага; само след клик – щом няма какво да слуша
        bridge.mic("off" if mode == "off" else "on" if not nap["asleep"] else "wait" if nap.get("quiet") else "sleep")

    def clicked():
        if listener is None or mic_mode() == "off":      # не слуша → кликът отваря полето за писане
            overlay.open_ask()
            return
        mic_wake()
        assistant.listen_now()

    moder = QTimer()
    moder.timeout.connect(mode_check)
    moder.start(1000)
    napper = QTimer()
    napper.timeout.connect(nap_check)
    napper.start(20_000)

    first = not (config.DATA / "first_run_done").exists()
    if args.say:
        QTimer.singleShot(500, lambda: assistant.on_text(args.say, True))
    elif not args.quiet:
        if first:
            QTimer.singleShot(1200, lambda: assistant.say(greeting(True, cfg["name"])))
            (config.DATA / "first_run_done").write_text("1")
        else:
            QTimer.singleShot(800, lambda: bridge.bubble(greeting(False, cfg["name"]), "me"))

    # Whisper моделите се освобождават след дълга тишина (памет)
    idle = QTimer()
    idle.timeout.connect(lambda: (fast.unload_if_idle(1800), full.unload_if_idle(600)))
    idle.start(60_000)

    snap = os.environ.get("PIXIE_SNAPSHOT")
    if snap:   # тест: снимка само на прозорчетата на Пикси (не на целия екран)
        def shot():
            overlay.grab().save(snap + "_pixie.png")
            if overlay.bubble.isVisible():
                overlay.bubble.grab().save(snap + "_bubble.png")
            with open(snap + "_info.txt", "w", encoding="utf-8") as f:
                f.write(f"pos={overlay.x()},{overlay.y()} size={overlay.width()}x{overlay.height()} "
                        f"visible={overlay.isVisible()} active={overlay.isActiveWindow()} "
                        f"bubble={overlay.bubble.isVisible()} frames={overlay.frames_drawn} "
                        f"sprites={overlay.sprites.ok}\n")
        QTimer.singleShot(int(float(os.environ.get("PIXIE_SNAPSHOT_AT", "3")) * 1000), shot)
    if args.exit_after:
        QTimer.singleShot(int(args.exit_after * 1000), quit_all)
    log.info("Пикси тръгна")
    rc = app.exec()
    lock.unlock()
    return rc


if __name__ == "__main__":
    sys.exit(main())
