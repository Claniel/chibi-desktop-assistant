"""Трите умения, взети като идея от Open Ultron: гласът на стопанина (voiceid), „какво има на екрана“ (screen)
и цъкане по бутон по име (ui_click). Всичко е с подменени модели, екран и прозорци – нищо истинско не се пипа."""

from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest

from pixie import screen, ui_click, voiceid
from pixie.assistant import Assistant
from pixie.config import DEFAULTS
from test_assistant import FakeApps, FakeBrowser, FakeLLM, FakePC, FakeSpeaker, FakeUI

SR = voiceid.SR


def tone(hz: float, seconds: float = 2.0, amp: float = 0.3) -> np.ndarray:
    """„Глас“ за тестовете: чист тон (int16, както идва от микрофона)."""
    t = np.arange(int(seconds * SR)) / SR
    return (np.sin(2 * np.pi * hz * t) * amp * 32767).astype(np.int16)


ME, OTHER = tone(180), tone(2400)


def fake_embedder(speech: np.ndarray) -> np.ndarray:
    """Нисък тон → един отпечатък, висок тон → съвсем друг (по броя смени на знака)."""
    flips = float(np.mean(np.abs(np.diff(np.sign(speech))) > 0)) if len(speech) > 1 else 0.0
    v = np.zeros(16, np.float32)
    v[:8] = 1.0 - min(1.0, flips * 4)
    v[8:] = min(1.0, flips * 4)
    return v


@pytest.fixture
def vid(tmp_path):
    v = voiceid.VoiceId(store=tmp_path / "voiceprint.npy", embedder=fake_embedder)
    yield v
    v.shutdown()


# ============================================================================ voiceid: звукът

def test_fbank_has_kaldi_shape_and_zero_mean():
    rng = np.random.default_rng(1)
    feats = voiceid.fbank(rng.normal(0, 0.1, SR).astype(np.float32))
    assert feats.shape == (98, 80) and feats.dtype == np.float32 and np.isfinite(feats).all()
    assert abs(float(feats.mean(axis=0).max())) < 1e-3            # средната стойност по време е извадена


@pytest.mark.parametrize("n", [0, 1, 399])
def test_fbank_of_too_short_audio_is_empty(n):
    assert voiceid.fbank(np.zeros(n, np.float32)).shape == (0, 80)


def test_fbank_tells_a_low_tone_from_a_high_one():
    low = voiceid.fbank(voiceid.as_float(ME) + 1e-4)              # без изваждане на средното двете биха били нули
    raw_low = np.abs(np.fft.rfft(voiceid.as_float(ME)[:512]))
    raw_high = np.abs(np.fft.rfft(voiceid.as_float(OTHER)[:512]))
    assert low.shape[1] == 80 and raw_low.argmax() < raw_high.argmax()
    bank = voiceid._bank()
    assert bank.shape == (80, 256) and (bank >= 0).all() and (bank.sum(axis=1) > 0).all()
    assert bank[:, raw_low.argmax()].argmax() < bank[:, raw_high.argmax()].argmax()   # ниска честота → ниска лента


def test_voiced_keeps_only_the_speech():
    quiet = np.zeros(SR, np.int16)
    clip = np.concatenate([quiet, tone(200, 1.0), quiet])
    assert voiceid.speech_seconds(clip) == pytest.approx(1.0, abs=0.05)
    assert voiceid.speech_seconds(quiet) == 0.0 and voiceid.speech_seconds(np.zeros(5, np.int16)) == 0.0


def test_as_float_accepts_microphone_and_float_audio():
    assert voiceid.as_float(np.array([16384, -32768], np.int16)).tolist() == [0.5, -1.0]
    assert voiceid.as_float(np.array([[0.25, -0.5]], np.float64)).tolist() == [0.25, -0.5]


# ============================================================================ voiceid: запомняне и проверка

def test_without_a_voiceprint_everyone_is_heard(vid):
    assert vid.available and not vid.enrolled and not vid.active
    assert vid.check(None, OTHER) == (True, None) and vid.is_owner(OTHER)


def test_enroll_then_only_the_owner_passes(vid):
    same = vid.enroll([ME, tone(200), tone(160)])
    assert same > 0.9 and vid.store.exists() and vid.enrolled and vid.active
    ok, score = vid.check(None, ME)
    assert ok and score > 0.9
    ok, score = vid.check(None, OTHER)
    assert not ok and score < 0.2 and not vid.is_owner(OTHER)


def test_voiceprint_survives_a_restart(vid, tmp_path):
    vid.enroll([ME, ME, ME])
    again = voiceid.VoiceId(store=tmp_path / "voiceprint.npy", embedder=fake_embedder)
    assert again.active and not again.is_owner(OTHER) and again.is_owner(ME)


def test_short_words_cannot_be_judged_so_they_pass(vid):
    vid.enroll([ME, ME, ME])
    assert vid.check(None, tone(2400, 0.5)) == (True, None)       # „да“, „спри“ – твърде кратко за преценка


def test_switched_off_means_everyone_is_heard(vid):
    vid.enroll([ME, ME, ME])
    vid.enabled = False
    assert not vid.active and vid.check(None, OTHER) == (True, None) and vid.start("k", OTHER) is None


def test_a_broken_model_never_makes_her_deaf(tmp_path):
    def boom(_speech):
        raise RuntimeError("моделът се счупи")
    v = voiceid.VoiceId(store=tmp_path / "p.npy", embedder=fake_embedder)
    v.enroll([ME, ME, ME])
    v._embedder = boom
    assert v.check(None, OTHER) == (True, None)
    v.shutdown()


def test_forget_removes_the_voiceprint(vid):
    vid.enroll([ME, ME, ME])
    assert vid.forget() is True and not vid.store.exists() and not vid.active
    assert vid.forget() is False and vid.is_owner(OTHER)


@pytest.mark.parametrize("junk", [b"not a numpy file", b""])
def test_corrupt_voiceprint_is_ignored(tmp_path, junk):
    (tmp_path / "p.npy").write_bytes(junk)
    v = voiceid.VoiceId(store=tmp_path / "p.npy", embedder=fake_embedder)
    assert not v.enrolled and v.is_owner(OTHER)


def test_check_reuses_the_job_started_with_the_transcript(vid):
    calls = []

    def counting(speech):
        calls.append(len(speech))
        return fake_embedder(speech)
    vid.enroll([ME, ME, ME])
    vid._embedder = counting
    vid.start(("seg", 7), OTHER)
    assert vid.check(("seg", 7), None)[0] is False and len(calls) == 1      # втори път не се смята
    assert vid.check(("няма такава", 1), None) == (True, None)             # без звук и без започната проверка
    for i in range(40):
        vid.start(("seg", 100 + i), ME)
    assert len(vid._jobs) <= 12                                             # старите проверки се забравят


def test_missing_model_file_means_unavailable(tmp_path):
    v = voiceid.VoiceId(model=tmp_path / "няма.onnx", store=tmp_path / "p.npy")
    assert not v.available and not v.active and v.is_owner(OTHER)


@pytest.mark.slow
def test_real_model_gives_a_unit_voiceprint(tmp_path):
    if not voiceid.MODEL.exists():
        pytest.skip("моделът за глас не е свален")
    v = voiceid.VoiceId(store=tmp_path / "p.npy")
    rng = np.random.default_rng(3)
    emb = v.embed((rng.normal(0, 0.2, 2 * SR)).astype(np.float32))
    assert emb.shape == (256,) and float(np.linalg.norm(emb)) == pytest.approx(1.0, abs=1e-4)


# ============================================================================ screen

def test_shrink_keeps_the_shape_and_never_enlarges():
    from PIL import Image
    big = screen.shrink(Image.new("RGB", (2560, 1440)), 1280)
    assert big.size == (1280, 720)
    small = Image.new("RGB", (640, 360))
    assert screen.shrink(small, 1280) is small
    assert screen.shrink(Image.new("RGB", (100, 4000)), 1000).size == (25, 1000)


def test_grab_returns_a_jpeg_of_the_active_monitor(monkeypatch):
    from PIL import Image, ImageGrab
    asked = []

    def fake_grab(bbox=None, all_screens=False):
        asked.append((bbox, all_screens))
        return Image.new("RGB", (1920, 1080), (10, 20, 30))
    monkeypatch.setattr(ImageGrab, "grab", fake_grab)
    monkeypatch.setattr(screen, "active_monitor", lambda: (1920, 0, 3840, 1080))
    shot = screen.grab()
    assert shot[:2] == bytes([0xFF, 0xD8]) and asked == [((1920, 0, 3840, 1080), True)]
    assert Image.open(__import__("io").BytesIO(shot)).size == (1280, 720)


def test_grab_failure_is_none_not_a_crash(monkeypatch):
    from PIL import ImageGrab

    def boom(**_kw):
        raise OSError("екранът е заключен")
    monkeypatch.setattr(ImageGrab, "grab", boom)
    monkeypatch.setattr(screen, "active_monitor", lambda: None)
    assert screen.grab() is None


def test_the_question_asks_for_short_bulgarian():
    assert "български" in screen.QUESTION and "екрана" in screen.QUESTION


# ============================================================================ ui_click

class El:
    """Подменен елемент от UI Automation."""

    def __init__(self, name="", kind="ButtonControl", rect=(10, 10, 110, 40), kids=(), enabled=True, off=False,
                 invoke=True):
        self.Name, self.ControlTypeName, self.IsEnabled, self.IsOffscreen = name, kind, enabled, off
        self.BoundingRectangle = SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])
        self.kids, self.invoked, self.can = list(kids), 0, invoke

    def GetChildren(self):
        return self.kids

    def GetInvokePattern(self):
        return SimpleNamespace(Invoke=self._invoke) if self.can else None

    def _invoke(self):
        self.invoked += 1

    def GetTogglePattern(self):
        return None

    def GetSelectionItemPattern(self):
        return None

    def GetExpandCollapsePattern(self):
        return None


def window(*kids):
    return SimpleNamespace(GetForegroundControl=lambda: El("Прозорец", "WindowControl", kids=kids))


def test_scan_keeps_only_what_can_be_pressed():
    tab = chr(9)
    auto = window(El("Save" + tab + "Ctrl+S"), El("", "ButtonControl"), El("Текст", "TextControl"),
                  El("Изключен", enabled=False), El("Скрит", off=True), El("Точка", rect=(5, 5, 6, 6)),
                  El("Панел", "PaneControl", kids=[El("Settings", "HyperlinkControl"), El("x" * 81)]))
    assert [(i.name, i.kind) for i in ui_click.scan(auto=auto)] == [("Save", "ButtonControl"),
                                                                     ("Settings", "HyperlinkControl")]


def test_scan_stops_on_a_huge_or_slow_window():
    many = window(*[El("Бутон %d" % i) for i in range(50)])
    assert len(ui_click.scan(max_items=7, auto=many)) == 7
    ticks = iter(range(1000))
    assert ui_click.scan(timeout=0.5, auto=many, clock=lambda: float(next(ticks))) == []


def test_scan_survives_a_window_that_cannot_be_read():
    def boom():
        raise OSError("няма прозорец")
    assert ui_click.scan(auto=SimpleNamespace(GetForegroundControl=boom)) == []


def items(*names):
    return [ui_click.Item(n, "ButtonControl", (0, 0, 100, 30), El(n)) for n in names]


@pytest.mark.parametrize("spoken,names,want", [
    ("настройки", ["Save", "Settings", "Close"], "Settings"),          # преведено на английски
    ("запази", ["Save as…", "Save", "Cancel"], "Save"),                # при равенство – точното/по-краткото
    ("Настройки", ["Настройки", "Настройки на звука"], "Настройки"),
    ("звука", ["Настройки на звука", "Файл"], "Настройки на звука"),   # цяла дума от името
    ("вход", ["Sign in", "Sign up"], "Sign in"),
    ("абракадабра", ["Save", "Settings"], None),
    ("запази", [], None),
])
def test_best_finds_the_button_by_name(spoken, names, want):
    item, score = ui_click.best(spoken, items(*names))
    assert (item.name if item else None) == want and (score >= ui_click.GOOD) == (want is not None)


@pytest.mark.parametrize("name,yes", [("Delete file", True), ("Изтрий", True), ("Изпрати", True), ("Buy now", True),
                                      ("Sign out", True), ("Settings", False), ("Запази", False), ("Напред", False)])
def test_risky_buttons_need_a_yes(name, yes):
    assert ui_click.risky(name) is yes


def test_press_prefers_invoke_and_falls_back_to_the_mouse():
    clicks = []
    button = items("Save")[0]
    assert ui_click.press(button, lambda x, y: clicks.append((x, y))) == "invoke"
    assert button.el.invoked == 1 and clicks == []                      # без мишка, щом елементът го позволява
    plain = ui_click.Item("Картинка", "ListItemControl", (100, 200, 300, 260), El("Картинка", invoke=False))
    assert ui_click.press(plain, lambda x, y: clicks.append((x, y))) == "click" and clicks == [(200, 230)]
    assert ui_click.press(plain, None) == ""


# ============================================================================ в асистента

class SeenUI(FakeUI):
    def point(self, *rect):
        self.events.append(("point", rect))


class QueueSTT:
    """Връща преписите по ред, каквото и да е аудиото (тук то е истински „глас“ за проверката)."""

    def __init__(self, phrases):
        self.phrases, self.calls = list(phrases), 0

    def transcribe(self, audio, beam=1, language=None):
        self.calls += 1
        return self.phrases.pop(0) if self.phrases else ""


class EyesLLM(FakeLLM):
    vision = True

    def __init__(self):
        super().__init__()
        self.seen = []

    def see(self, jpeg, question, max_tokens=120):
        self.seen.append((jpeg, question))
        return "Отпред е Ютуб с видео за котки."


class Clicker:
    """Подменен ui_click: готов списък с бутони, записва какво е натиснато."""

    def __init__(self, *names, works=True):
        self.items, self.pressed, self.works = items(*names), [], works

    def scan(self):
        return self.items

    best, risky = staticmethod(ui_click.best), staticmethod(ui_click.risky)

    def press(self, item, mouse=None):
        self.pressed.append(item.name)
        return "invoke" if self.works else ""


def make(phrases=(), llm=None, voice=None, shot=b"jpeg", clicker=None, **cfg):
    c = dict(DEFAULTS)
    c.update(wake_words=["сора", "sora"], name="Сора", **cfg)
    sp, stt = FakeSpeaker(), QueueSTT(phrases)
    shots = SimpleNamespace(QUESTION=screen.QUESTION, calls=0)

    def grab():
        shots.calls += 1
        return shot
    shots.grab = grab
    a = Assistant(c, sp, stt, stt, llm or FakeLLM(), FakeBrowser(), FakeApps(), FakePC(), SeenUI(),
                  voiceid=voice, screen=shots, clicker=clicker)
    return a, sp, stt


def say(a, t):
    a.on_text(t, True)
    a.q.join()


def hear(a, audio):
    a.on_phrase(audio)
    a.q.join()


def test_screen_look_describes_what_the_model_sees():
    llm = EyesLLM()
    a, sp, _ = make(llm=llm)
    say(a, "какво има на екрана ми")
    assert sp.said[-1] == "Отпред е Ютуб с видео за котки." and a.screen.calls == 1
    assert llm.seen == [(b"jpeg", screen.QUESTION)] and ("state", "thinking") in a.ui.events


def test_screen_look_without_vision_says_so_and_takes_no_screenshot():
    a, sp, _ = make()                                               # FakeLLM няма зрение
    say(a, "погледни екрана")
    assert "Липсва ми частта за зрение" in sp.said[-1] and a.screen.calls == 0


def test_screen_look_when_the_screenshot_fails():
    a, sp, _ = make(llm=EyesLLM(), shot=None)
    say(a, "какво виждаш")
    assert sp.said[-1] == "Не успях да снимам екрана."


def test_click_presses_the_named_button_and_shows_where():
    c = Clicker("Save", "Settings")
    a, sp, _ = make(clicker=c)
    say(a, "цъкни на настройки")
    assert c.pressed == ["Settings"] and sp.said[-1] == "Натиснах го."
    assert ("point", (0, 0, 100, 30)) in a.ui.events


def test_click_on_something_that_is_not_there():
    c = Clicker("Save")
    a, sp, _ = make(clicker=c)
    say(a, "кликни върху абракадабра")
    assert c.pressed == [] and sp.said[-1] == "Не намирам абракадабра в този прозорец."


def test_click_that_does_not_work_is_reported():
    c = Clicker("Save", works=False)
    a, sp, _ = make(clicker=c)
    say(a, "натисни бутона запази")
    assert c.pressed == ["Save"] and sp.said[-1] == "Не успях да го натисна."


@pytest.mark.parametrize("answer,pressed,last", [("да", ["Delete"], "Натиснах го."),
                                                 ("не", [], "Добре, не го натискам.")])
def test_risky_button_waits_for_yes(answer, pressed, last):
    c = Clicker("Delete", "Save")
    a, sp, _ = make(clicker=c)
    say(a, "цъкни на изтрий")
    assert c.pressed == [] and sp.said[-1] == "Да натисна ли Delete?" and a.pending["kind"] == "click"
    say(a, answer)
    assert c.pressed == pressed and sp.said[-1] == last and a.pending is None


def test_click_without_the_module_is_polite():
    a, sp, _ = make()
    say(a, "цъкни на запази")
    assert sp.said[-1] == "Тук не мога да натискам бутони."


def test_voice_commands_without_the_model():
    a, sp, _ = make()
    say(a, "запомни гласа ми")
    assert "Липсва ми моделът" in sp.said[-1] and a._enroll is None


def enrolled(vid, phrases=()):
    """Асистент, който вече е запомнил гласа (нисък тон) и слуша само него."""
    saved = []
    a, sp, stt = make(phrases=phrases, voice=vid)
    a.save_cfg = lambda: saved.append(dict(a.cfg))
    say(a, "запомни гласа ми")
    for _ in range(3):
        hear(a, ME)
    return a, sp, stt, saved


def test_learning_the_voice_takes_three_sentences_and_runs_nothing(vid):
    a, sp, stt, saved = enrolled(vid, phrases=["Сора, колко е часът"])
    assert sp.said[:4] == ["Добре. Кажи ми три изречения.", "Чудесно. Още две.",
                           "Супер. Още едно.", "Запомних гласа ти. Вече слушам само теб."]
    assert stt.calls == 0 and len(stt.phrases) == 1                 # записите не се преписват и не се изпълняват
    assert vid.active and a.cfg["voice_id"] is True and saved[-1]["voice_id"] is True and a._enroll is None


def test_a_strange_voice_is_ignored_and_the_owner_is_obeyed(vid):
    a, sp, stt, _ = enrolled(vid, phrases=["Сора, колко е часът"])
    n = len(sp.said)
    hear(a, OTHER)                                                  # телевизорът казва името ѝ и команда
    assert len(sp.said) == n and stt.calls == 0 and a.counters["voice_rejected"] == 1
    hear(a, ME)
    assert any("Часът е" in s for s in sp.said[n:])


def test_a_click_lets_anyone_speak(vid):
    a, sp, stt, _ = enrolled(vid, phrases=["колко е часът"])
    n = len(sp.said)
    a.listen_now()                                                  # кликнал си я – ти си на компютъра
    a.q.join()
    hear(a, OTHER)
    assert any("Часът е" in s for s in sp.said[n:]) and a.counters["voice_rejected"] == 0


def test_listen_to_everyone_and_back(vid):
    a, sp, stt, saved = enrolled(vid, phrases=["Сора, колко е часът"])
    say(a, "слушай всички")
    assert sp.said[-1] == "Добре, слушам всички." and a.cfg["voice_id"] is False and not vid.active
    n = len(sp.said)
    hear(a, OTHER)
    assert any("Часът е" in s for s in sp.said[n:])
    say(a, "слушай само мен")
    assert sp.said[-1] == "Добре, слушам само теб." and vid.active and saved[-1]["voice_id"] is True


def test_forget_the_voice_then_only_me_starts_learning_again(vid):
    a, sp, _, _ = enrolled(vid)
    say(a, "забрави гласа ми")
    assert sp.said[-1] == "Забравих гласа ти. Пак слушам всички." and not vid.enrolled and a.cfg["voice_id"] is False
    say(a, "слушай само мен")
    assert sp.said[-1].startswith("Добре. Кажи ми три изречения") and a._enroll is not None


def test_short_sentences_add_up_and_noise_is_skipped(vid):
    a, sp, _ = make(voice=vid)
    say(a, "научи гласа ми")
    hear(a, tone(180, 0.2))                                         # щракване: почти няма глас
    assert a._enroll["clips"] == [] and len(sp.said) == 1
    for _ in range(3):
        hear(a, tone(180, 0.6))                                     # три кратки изречения – общо под 3 s глас
    assert sp.said[1:] == ["Чудесно. Още две.", "Супер. Още едно.", "Още едно, малко по-дълго."] and not vid.enrolled
    hear(a, tone(180, 1.5))
    assert sp.said[-1] == "Запомних гласа ти. Вече слушам само теб." and vid.active and vid.is_owner(ME)


def test_one_long_breath_is_enough(vid):
    a, sp, _ = make(voice=vid)
    say(a, "запомни гласа ми")
    hear(a, tone(180, 6.5))                                         # трите изречения на един дъх
    assert sp.said[-1] == "Запомних гласа ти. Вече слушам само теб." and vid.active


def test_chunks_merge_short_clips():
    short, long = tone(180, 0.6), tone(180, 2.0)
    parts = voiceid.chunks([short, short, long, short])
    assert [round(len(p) / SR, 1) for p in parts] == [3.2, 0.6] or [round(len(p) / SR, 1) for p in parts] == [3.8]
    assert sum(len(p) for p in parts) == pytest.approx(3.8 * SR, rel=0.02)
    assert voiceid.chunks([]) == [] and voiceid.chunks([np.zeros(SR, np.int16)]) == []


def test_her_own_voice_is_not_recorded_while_learning(vid):
    a, sp, _ = make(voice=vid)
    say(a, "запомни гласа ми")
    sp.speaking = True                                              # още говори – това в микрофона е тя
    hear(a, OTHER)
    assert a._enroll["clips"] == []


def test_learning_gives_up_after_a_long_silence(vid):
    a, sp, stt = make(phrases=["Сора, колко е часът"], voice=vid)
    say(a, "запомни гласа ми")
    a._enroll["until"] = time.monotonic() - 1
    hear(a, ME)
    assert a._enroll is None and any("Часът е" in s for s in sp.said)       # фразата си е обикновена команда


def test_clips_that_do_not_match_are_not_saved(vid):
    a, sp, _ = make(voice=vid)
    say(a, "запомни гласа ми")
    for clip in (ME, OTHER, ME):                                    # някой друг се е обадил по средата
        hear(a, clip)
    assert "не го запомних" in sp.said[-1] and not vid.enrolled and a.cfg["voice_id"] is False


# ============================================================================ поправки от истински разговор (17.12)

from pixie import commands  # noqa: E402
from pixie.assistant import unfinished  # noqa: E402
from test_assistant import make as make_old, text as say_old  # noqa: E402


class BravePC(FakePC):
    """Компютър с инсталиран Brave, но без свързано разширение: адресите се отварят с командата му."""

    def __init__(self, running=True):
        super().__init__()
        self.opened, self.running = [], running

    def brave_exe(self):
        return "brave.exe"

    def open_in_brave(self, url=""):
        self.opened.append(url)
        return True

    def focus_app(self, name):
        self.calls.append(("focus", name))
        return (1, "Brave") if self.running else None


@pytest.mark.parametrize("said,intent,args", [
    ("Потърси го в YouTube, не в Google.", "youtube", {"query": "", "same": True}),
    ("потърси го в ютуб", "youtube", {"query": "", "same": True}),
    ("потърси го в гугъл", "search", {"query": "", "same": True}),
    ("потърси котки в гугъл, не в ютуб", "search", {"query": "котки"}),
    ("пусни найткор в ютуб а не в гугъл", "youtube", {"query": "найткор"}),
    ("слушай са момент", "voice_id", {"do": "on"}),
])
def test_corrections_are_understood(said, intent, args):
    c = commands.parse(said, raw=said)
    assert c is not None and (c.intent, c.args) == (intent, args)


@pytest.mark.parametrize("said", ["потърси го", "слушай музика", "слушай ме", "не в гугъл"])
def test_corrections_do_not_invent_commands(said):
    c = commands.parse(said, raw=said)
    assert c is None or c.intent not in ("search", "youtube", "voice_id")


@pytest.mark.parametrize("said,open_", [
    ("Може ли да отвориш браузъра ми и да напишиш", True), ("отвори ютуб и", True), ("отвори ютуб и пусни", True),
    ("намали звука на", True), ("спри да говориш", False), ("усили звука", False), ("колко е часът", False), ("", False),
])
def test_unfinished_sentences_wait_for_the_rest(said, open_):
    assert unfinished(said) is open_


def test_whisper_spelling_of_verbs_becomes_a_command():
    assert commands.to_imperative("да напишиш YouTube") == "напиши YouTube"


def test_open_browser_and_type_a_site_opens_the_site():
    a, sp, _ = make_old()
    say_old(a, "Сора, отвори браузъра и напиши YouTube")
    assert ("open", "https://www.youtube.com") in a.browser.calls and not any(c[0] == "type" for c in a.pc.calls)


def test_after_youtube_a_plain_search_stays_in_youtube():
    a, sp, _ = make_old()
    say_old(a, "Сора, отвори ютуб")
    say_old(a, "Сора, намери Nightcore")
    assert ("youtube", "nightcore") in [(c[0], str(c[1]).lower()) for c in a.browser.calls if len(c) > 1]
    assert not any(c[0] == "search" for c in a.browser.calls)
    say_old(a, "Сора, потърси в гугъл рецепта за палачинки")           # изрично в Гугъл → там
    assert a.browser.calls[-1] == ("search", "рецепта за палачинки")


def test_search_it_in_youtube_uses_the_last_query():
    a, sp, _ = make_old()
    say_old(a, "Сора, потърси Nightcore")
    assert a.browser.calls[-1][0] == "search"
    say_old(a, "Сора, потърси го в YouTube, не в Google")
    assert a.browser.calls[-1][0] == "youtube" and a.browser.calls[-1][1].lower() == "nightcore"


def test_search_it_without_anything_before_asks_what():
    a, sp, _ = make_old()
    say_old(a, "Сора, потърси го в ютуб")
    assert sp.said[-1] == "Какво да потърся в Ютуб?" and a.browser.calls == []


def test_a_filler_after_a_command_does_not_repeat_it():
    a, sp, _ = make_old()
    a._last = {"text": "намери някакъв Nightcore", "cmd": None, "kind": "cmd", "t_voice": 100.0, "hist": None}
    st = SimpleNamespace(t_start=100.5)
    assert a._joined(st, "Примерно...") == "Примерно..."
    assert a._joined(st, "от две хиляди и десета") == "намери някакъв Nightcore от две хиляди и десета"
    n = len(a.browser.calls)
    say_old(a, "Сора, примерно")
    assert len(a.browser.calls) == n                                     # нищо не се търси и не се отваря


def shell(**cfg):
    a, sp, _ = make_old(**cfg)
    a.pc = BravePC()
    return a, sp


def test_without_the_extension_sites_open_in_the_users_brave():
    a, sp = shell()
    say_old(a, "Сора, отвори ютуб")
    say_old(a, "Сора, намери Nightcore")
    say_old(a, "Сора, потърси в гугъл рецепта за палачинки")
    assert a.pc.opened == ["https://www.youtube.com", "https://www.youtube.com/results?search_query=nightcore",
                           "https://www.google.com/search?q=%D1%80%D0%B5%D1%86%D0%B5%D0%BF%D1%82%D0%B0+%D0%B7%D0%B0+"
                           "%D0%BF%D0%B0%D0%BB%D0%B0%D1%87%D0%B8%D0%BD%D0%BA%D0%B8"]
    assert a.browser.calls == [] and not a.browser.is_open              # отделният ѝ Chrome не се пипа


def test_open_the_browser_shows_brave_or_starts_it():
    a, sp = shell()
    say_old(a, "Сора, отвори браузъра")
    assert ("focus", "brave") in a.pc.calls and a.pc.opened == [] and a.browser.calls == []
    a.pc.running = False
    say_old(a, "Сора, отвори браузъра")
    assert a.pc.opened == [""]


def test_her_own_chrome_is_used_when_asked_or_already_open():
    a, sp = shell(sites_in="own")
    say_old(a, "Сора, отвори ютуб")
    assert a.pc.opened == [] and a.browser.calls == [("open", "https://www.youtube.com")]
    b, _ = shell()
    b.browser.is_open = True                                            # вече работи в нейния прозорец
    say_old(b, "Сора, отвори ютуб")
    assert b.pc.opened == [] and b.browser.calls == [("open", "https://www.youtube.com")]


# ============================================================================ чиби ↔ голяма версия

def test_look_commands_are_understood():
    for said, which in (("стани голяма", "big"), ("голямата версия", "big"), ("смени на голямата версия", "big"),
                        ("порасни", "big"), ("стани малка", "small"), ("чиби версия", "small"), ("смали се", "small"),
                        ("мини на чиби", "small")):
        c = commands.parse(said, raw=said)
        assert c is not None and (c.intent, c.args) == ("pixie_look", {"which": which}), said
    assert commands.parse("стани", raw="стани").intent == "pixie_act"


class LookUI(SeenUI):
    def character(self, name):
        self.events.append(("character", name))


def test_switching_to_the_big_version_and_back(monkeypatch, tmp_path):
    from pixie import assistant as amod
    for name in ("pixie", "pixie_big"):
        (tmp_path / name / "frames").mkdir(parents=True)
        (tmp_path / name / "frames" / "idle.png").write_bytes(b"png")
    monkeypatch.setattr(amod, "ART", tmp_path)
    saved = []
    a, sp, _ = make(character="pixie")
    a.ui, a.save_cfg = LookUI(), lambda: saved.append(a.cfg["character"])
    say(a, "стани голяма")
    assert a.cfg["character"] == "pixie_big" and ("character", "pixie_big") in a.ui.events and saved == ["pixie_big"]
    assert sp.said[-1] == "Ето ме голяма."
    say(a, "стани малка")
    assert a.cfg["character"] == "pixie" and ("character", "pixie") in a.ui.events and sp.said[-1] == "Ето ме пак малка."


# ============================================================================ липсващи картинки

from PySide6.QtWidgets import QApplication  # noqa: E402

from pixie import config as config_mod, ui as ui_mod  # noqa: E402


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def test_support_line_with_and_without_a_contact():
    assert config_mod.support_line({}) == "Свържи се с поддръжката."
    assert config_mod.support_line({"support": "  "}) == "Свържи се с поддръжката."
    assert config_mod.support_line({"support": "Discord: приятел"}) == "Свържи се с поддръжката: Discord: приятел."
    assert DEFAULTS["support"] == ""


def test_menu_row_without_its_pictures_is_grey_dead_and_explained(qapp):
    called = []
    why = "Липсват картинките за голямата версия. Свържи се с поддръжката."
    rows = [("Слушай ме сега", lambda: called.append("listen"), "listen"),
            ("Голяма версия", lambda: called.append("big"), "size", why),
            ("Изход", lambda: called.append("quit"), "quit", "")]
    menu = ui_mod.build_menu(None, rows, header=("Сора", "Слуша те", "on"))
    plain = ui_mod.build_menu(None, [r[:3] for r in rows], header=("Сора", "Слуша те", "on"))
    big = menu.actions()[1]
    assert [a.isEnabled() for a in menu.actions()] == [True, False, True] and menu.notes == [why]
    for a in menu.actions():
        a.trigger()
    assert called == ["listen", "quit"]                              # сивият ред не прави нищо
    assert plain.notes == [] and menu.sizeHint().height() > plain.sizeHint().height()   # има място за бележката
    menu.resize(menu.sizeHint())
    rows_bottom = menu.actionGeometry(menu.actions()[-1]).bottom()
    assert menu.height() - rows_bottom > ui_mod.MENU_PAD + 20       # бележката е под редовете, не върху тях
    assert menu.actionGeometry(big).height() > 0


def test_extra_notes_show_without_disabling_anything(qapp):
    menu = ui_mod.build_menu(None, [("Изход", lambda: None, "quit")], notes=["Липсват картинките на героя."])
    assert menu.notes == ["Липсват картинките на героя."] and menu.actions()[0].isEnabled()
    menu.set_notes([])
    assert menu.notes == [] and menu.notes_h == 0


def test_tray_menu_carries_the_notes_when_it_refreshes(qapp):
    state = {"why": ""}

    def builder():
        return ui_mod.build_menu(None, [("Голяма версия", lambda: None, "size", state["why"])])
    tray = ui_mod.Tray(builder, on_toggle=lambda: None)
    assert tray.contextMenu().notes == [] and tray.contextMenu().actions()[0].isEnabled()
    state["why"] = "Липсват картинките за голямата версия."
    tray.contextMenu().aboutToShow.emit()
    assert tray.contextMenu().notes == [state["why"]] and not tray.contextMenu().actions()[0].isEnabled()


def test_big_version_without_art_points_to_support(monkeypatch, tmp_path):
    from pixie import assistant as amod
    monkeypatch.setattr(amod, "ART", tmp_path)
    a, sp, _ = make(support="Discord: приятел")
    a.ui = LookUI()
    say(a, "стани голяма")
    assert sp.said[-1] == "Липсват ми картинките за голямата версия. Свържи се с поддръжката: Discord: приятел."
    assert not any(e[0] == "character" for e in a.ui.events)


class ActUI(SeenUI):
    def act(self, name):
        self.events.append(("act", name))


@pytest.mark.parametrize("said,act,what", [("танцувай", "dance", "танца"), ("седни", "sit", "сядането"),
                                           ("помахай", "wave", "махането"), ("подскочи", "cheer", "подскока")])
def test_a_move_without_its_pictures_is_not_played(monkeypatch, tmp_path, said, act, what):
    from pixie import assistant as amod
    (tmp_path / "pixie" / "frames").mkdir(parents=True)
    (tmp_path / "pixie" / "frames" / "idle.png").write_bytes(b"png")
    monkeypatch.setattr(amod, "ART", tmp_path)
    a, sp, _ = make(character="pixie")
    a.ui = ActUI()
    say(a, said)
    assert sp.said[-1] == f"Липсват ми картинките за {what}. Свържи се с поддръжката."
    assert not any(e[0] == "act" for e in a.ui.events)


def test_moves_play_when_their_pictures_exist():
    a, sp, _ = make(character="pixie")                               # истинските кадри на Сора ги има
    a.ui = ActUI()
    say(a, "танцувай")
    say(a, "стани")                                                 # за ставане не трябват картинки
    assert [e for e in a.ui.events if e[0] == "act"] == [("act", "dance"), ("act", "stand")]


def test_layout_can_skip_cells_of_a_sheet(tmp_path):
    """Лист с повече изгледи от нужното (напр. отпред, отстрани, отзад): празно име = клетката не се ползва."""
    import importlib.util
    import json

    from PIL import Image, ImageDraw
    spec = importlib.util.spec_from_file_location("slice_art_for_test", ui_mod.ART.parent / "tools" / "slice_art.py")
    sa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sa)
    art = tmp_path / "hero"
    art.mkdir()
    sheet = Image.new("RGBA", (400, 200), (0, 0, 0, 0))
    d = ImageDraw.Draw(sheet)
    for i in range(4):
        d.rectangle((i * 100 + 30, 20, i * 100 + 70, 190), fill=(200, 60 * i, 90, 255))
    sheet.save(art / "sheet.png")
    (art / "layout.json").write_text(json.dumps({"sheet": ["idle", "", "", "talk"], "grid": {"sheet": [4, 1]}}),
                                     encoding="utf-8")
    saved = sa.slice_all(art)
    assert sorted(saved) == ["idle", "talk"]
    assert sorted(p.name for p in (art / "frames").glob("*.png")) == ["idle.png", "talk.png"]




# ============================================================================ „отвори Ютуб“, когато вече е отворен

class TabsWeb(FakeBrowser):
    """Браузър с разширение: знае кои табове са отворени."""

    def __init__(self, tabs=()):
        super().__init__()
        self.tabs_now = list(tabs)

    def find_tab(self, url):
        self.calls.append(("find_tab", url))
        return next((t for t in self.tabs_now if "youtube" in t["url"] and "youtube" in url), None)

    def show_tab(self, tab):
        self.calls.append(("show_tab", tab["id"]))

    def open_new(self, url=None):
        self.calls.append(("open_new", url))


class WindowsPC(FakePC):
    def app_windows(self, name):
        self.calls.append(("app_windows", name))
        return [(11, "brave.exe", "Нов раздел - Brave"), (22, "brave.exe", "Nightcore mix - YouTube - Brave")]

    def focus_window(self, hwnd):
        self.calls.append(("focus_window", hwnd))
        return True


def with_tabs(tabs):
    a, sp, _ = make_old()
    a.browser = TabsWeb(tabs)
    a.pc = WindowsPC()
    return a, sp


def test_open_a_site_that_is_already_open_shows_it_and_says_so():
    a, sp = with_tabs([{"id": 7, "url": "https://www.youtube.com/watch?v=1", "title": "Nightcore mix - YouTube"}])
    say_old(a, "Сора, отвори ютуб")
    assert sp.said[-1] == "Вече е отворено, показвам ти го."
    assert ("show_tab", 7) in a.browser.calls and not any(c[0] in ("open", "open_new") for c in a.browser.calls)
    assert ("focus_window", 22) in a.pc.calls                       # прозорецът с този таб излиза отпред


def test_open_a_site_that_is_not_open_makes_a_new_tab_and_brings_brave_forward():
    a, sp = with_tabs([])
    say_old(a, "Сора, отвори ютуб")
    assert sp.said[-1] == "Отварям ютуб."
    assert ("open_new", "https://www.youtube.com") in a.browser.calls
    assert ("focus_window", 11) in a.pc.calls                       # най-горният прозорец на Brave


def test_asking_for_a_new_tab_never_reuses_the_old_one():
    a, sp = with_tabs([{"id": 7, "url": "https://www.youtube.com/", "title": "YouTube"}])
    say_old(a, "Сора, отвори ютуб в нов таб")
    assert ("open_new", "https://www.youtube.com") in a.browser.calls
    assert not any(c[0] in ("show_tab", "find_tab") for c in a.browser.calls)


def test_tvori_is_heard_as_open():
    c = commands.parse(commands.to_imperative("твори YouTube"), raw="твори YouTube")
    assert c is not None and c.intent == "open_site"
    assert commands.to_imperative("отвори ютуб") == "отвори ютуб"   # не пипа правилно чутото


def test_brave_browser_splits_find_show_and_new():
    from test_brave import TABS, FakeLink
    from pixie import brave as B
    bb = B.BraveBrowser(FakeLink(TABS))
    first = next(t for t in TABS if (t.get("url") or "").startswith("http"))
    host = first["url"].split("/")[2]
    tab = bb.find_tab("https://" + host)
    assert tab is not None and bb.find_tab("https://" + host + "/some/page") is None    # само за началната страница
    assert bb.find_tab("https://nyama-takuv-sait.example") is None
    bb.show_tab(tab)
    assert bb.link.calls[-1] == ("tabs.activate", {"id": tab["id"]})
    bb.open_new("https://" + host)
    assert bb.link.calls[-1][0] == "tabs.open" and bb.last_tab == 50


# ============================================================================ слуша постоянно или само след клик

@pytest.mark.parametrize("said,mode", [
    ("не ме слушай постоянно", "click"), ("слушай само при клик", "click"), ("слушай ме само на команда", "click"),
    ("слушай само като те кликна", "click"), ("слушай ме постоянно", "always"), ("слушай винаги", "always"),
])
def test_listen_mode_commands(said, mode):
    c = commands.parse(said, raw=said)
    assert c is not None and (c.intent, c.args) == ("listen_mode", {"mode": mode})


def test_listen_mode_is_saved_and_answered():
    saved = []
    a, sp, _ = make()
    a.save_cfg = lambda: saved.append(a.cfg["listen_mode"])
    assert DEFAULTS["listen_mode"] == "always"
    say(a, "не ме слушай постоянно")
    assert a.cfg["listen_mode"] == "click" and saved == ["click"] and "само като ме кликнеш" in sp.said[-1]
    say(a, "слушай ме постоянно")
    assert a.cfg["listen_mode"] == "always" and saved == ["click", "always"] and sp.said[-1] == "Добре, слушам постоянно."


def test_mic_may_close_only_when_nothing_is_going_on():
    a, sp, _ = make()
    now = time.monotonic()
    a.awake_until = now - 10
    assert a.mic_idle(now) is True                                  # прозорецът за слушане е изтекъл, нищо не става
    a.awake_until = now + 5
    assert a.mic_idle(now) is False                                 # още чака да ѝ кажеш нещо
    a.awake_until = now - 10
    sp.speaking = True
    assert a.mic_idle(now) is False                                 # говори
    sp.speaking = False
    a.pending = {"kind": "click", "until": now + 30}
    assert a.mic_idle(now) is False                                 # чака „да“ или „не“
    a.pending = None
    a._enroll = {"clips": [], "speech": 0.0, "until": now + 60}
    assert a.mic_idle(now) is False                                 # учи гласа ти
    a._enroll = None
    assert a.mic_idle(now) is True


# ============================================================================ един ключ за микрофона, точка до името, подменю

def test_menu_row_with_a_list_opens_a_submenu(qapp):
    called = []
    rows = [("Анимации", [("Танцувай", lambda: called.append("dance"), ""),
                          ("Седни", lambda: called.append("sit"), "", "Липсват картинките за сядането.")], "moves"),
            ("Изход", lambda: called.append("quit"), "quit")]
    menu = ui_mod.build_menu(None, rows)
    top = menu.actions()[0]
    sub = top.menu()
    assert isinstance(sub, ui_mod.Menu) and top.text() == "Анимации" and top.data() == "moves"
    assert [a.text() for a in sub.actions()] == ["Танцувай", "Седни"]
    assert [a.isEnabled() for a in sub.actions()] == [True, False]
    assert sub.notes == ["Липсват картинките за сядането."] and menu.notes == []      # бележката е в подменюто
    for a in sub.actions():
        a.trigger()
    assert called == ["dance"]
    for m in (menu, sub):
        m.resize(m.sizeHint())
        assert not m.grab().isNull()


def test_checked_row_marks_the_chosen_state(qapp):
    rows = [("Слуша постоянно", lambda: None, "wake", "", False),
            ("Слуша само след клик", lambda: None, "sleep", "", True), ("Не слуша", lambda: None, "mic_off", "", False)]
    menu = ui_mod.build_menu(None, rows)
    assert [a.isCheckable() for a in menu.actions()] == [True, True, True]
    assert [a.isChecked() for a in menu.actions()] == [False, True, False]
    plain = ui_mod.build_menu(None, [r[:3] for r in rows])
    assert not any(a.isCheckable() for a in plain.actions())
    for m in (menu, plain):
        m.resize(m.sizeHint())
    assert menu.grab().toImage() != plain.grab().toImage()          # златната точка пред избраното се рисува


def test_name_tag_dot_shows_the_microphone_state(qapp):
    from PySide6.QtGui import QColor, QImage, QPainter

    def tag(dot):
        img = QImage(200, 30, QImage.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        ui_mod.draw_label(p, "Сора", 200, QColor("#E6E6F2"), dot)
        p.end()
        return img
    green, red = tag(QColor("#7BE0A6")), tag(QColor("#F08A8A"))
    assert tag(None) != green and green != red and tag(None) == tag(None)


def test_overlay_takes_the_microphone_state_from_the_bridge(qapp):
    bridge = ui_mod.Bridge()
    ov = ui_mod.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False, "name": "Сора"}, bridge)
    try:
        assert ov.mic_state == ""
        bridge.mic("wait")
        assert ov.mic_state == "wait"
        waiting = ov.grab().toImage()
        bridge.mic("off")
        assert ov.mic_state == "off" and ov.grab().toImage() != waiting        # сивата точка стана червена
        assert set(ui_mod.Overlay.MIC_DOT) == {"on", "wait", "sleep", "off"}
    finally:
        ov.close()
        ov.deleteLater()


# ============================================================================ събудена е леко сърдита

def _overlay(qapp_):
    return ui_mod.Overlay({"side": "right", "wander": False, "hide_in_fullscreen": False, "name": "Сора"},
                          ui_mod.Bridge())


@pytest.mark.parametrize("how,to", [("sleeping", "listening"), ("sleeping", "talking"), ("sleeping", "idle"),
                                    ("dozing", "listening"), ("dozing", "talking")])
def test_woken_up_she_pouts_for_a_few_seconds(qapp, how, to):
    ov = _overlay(qapp)
    try:
        if how == "sleeping":
            ov.look.state = "sleeping"
        else:
            ov.look.dozing = True
        ov.set_state(to)
        assert ov.look.pout and not ov.look.dozing and ov.look.state == to
        assert 3.0 < ov.look.pout_until - ov.look.t <= 4.0
        ov.look.t += 4.1
        assert not ov.look.pout                                       # после ѝ минава
    finally:
        ov.close()
        ov.deleteLater()


@pytest.mark.parametrize("before,to", [("idle", "listening"), ("listening", "talking"), ("talking", "idle"),
                                       ("idle", "sleeping"), ("sleeping", "sleeping")])
def test_no_pouting_when_she_was_not_asleep_or_goes_to_sleep(qapp, before, to):
    ov = _overlay(qapp)
    try:
        ov.look.state = before
        ov.set_state(to)
        assert not ov.look.pout
    finally:
        ov.close()
        ov.deleteLater()
