"""Преглед преди публикуване: всички команди на всички езици, движенията на героя, смяната на името и езика,
числата и посоките на другите езици. Само фалшиви части – без звук, прозорци и истински модели."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import pytest

import pixie.assistant as A
from pixie import commands, config, i18n, intents
from pixie.commands import Command
from pixie.llm import persona
from pixie.phrases import PHRASES, all_phrases
from pixie.text import split_wake_raw
from test_assistant import FakeBrowser, FakeLLM, FakeSTT, make, text
from test_intents import FakeEmbedder, matcher

LOCALES = Path(i18n.__file__).resolve().parent / "locales"
FOREIGN = ["en", "ru", "de", "es"]
CYR = re.compile(r"[А-Яа-яЁё]")


@pytest.fixture(autouse=True)
def back_to_bulgarian():
    yield
    i18n.set_language("bg")


class LatinBrowser(FakeBrowser):
    """Резултатите са на латиница: така всяка останала кирилица в отговора е непреведен български."""

    def search(self, q):
        super().search(q)
        self.results = [{"title": "Pancakes recipe", "url": "https://a.example/1"},
                        {"title": "More pancakes", "url": "https://b.example/2"}]
        return self.results


ARGS = {
    "chat": [{"text": "hello"}], "mic_say": [{"text": "coming", "generate": False}],
    "voice_id": [{"do": d} for d in ("learn", "on", "off", "forget")],
    "pixie_act": [{"act": a} for a in ("dance", "sit", "stand", "wave", "cheer")],
    "pixie_side": [{"side": s} for s in ("left", "right", "other")],
    "pixie_look": [{"which": "big"}, {"which": "small"}],
    "listen_mode": [{"mode": "click"}, {"mode": "always"}],
    "timer": [{"seconds": s, "what": ""} for s in (0, 5, 60, 61, 90, 3600, 3900, 7200)],
    "type": [{"text": "hi"}], "press": [{"key": "Enter"}],
    "open_app": [{"name": "xyzapp"}], "close_app": [{"name": "xyzapp"}],
    "browser_pick": [{"which": "chrome"}, {"which": "brave"}],
    "open_site": [{"url": "https://www.youtube.com", "name": "youtube"}, {"url": "", "name": "kittens"}],
    "search": [{"query": "kittens"}, {"query": ""}], "site_search": [{"q": "kittens"}],
    "youtube": [{"query": "music"}, {"query": ""}],
    "open_result": [{"n": 1}, {"n": 9}], "tab_go": [{"n": 1}], "tab_close": [{}],
    "yt_volume": [{"level": 30}, {"delta": 10}], "yt_seek": [{"seconds": 10}],
    "volume_set": [{"level": 30}], "pack": [{"name": "nope"}],
}


def sweep(lang: str, monkeypatch) -> list[tuple[str, str, str]]:
    """Всеки do_* през диспечера на езика; връща (команда, български текст, изречено)."""
    raw: list[str] = []
    orig = A.Assistant.say

    def rec(self, t, bubble=True):
        raw.append(t)
        return orig(self, t, bubble)

    monkeypatch.setattr(A.Assistant, "say", rec)
    out = []
    for intent in sorted(n[3:] for n in dir(A.Assistant) if n.startswith("do_")):
        if intent == "pixie_quit":
            continue
        for args in ARGS.get(intent, [{}]):
            i18n.set_language(lang)
            a, sp, _ = make(llm=FakeLLM(answer="I am fine."), browser=LatinBrowser(), language=lang)
            raw.clear()
            a._dispatch(Command(intent, dict(args), "x"))            # не трябва да хвърля
            out += [(intent, r, s) for r, s in zip(raw, sp.said)]
            for t in a.timers:
                t.cancel()
    return out


@pytest.mark.parametrize("lang", ["en", "de", "es"])
def test_every_reply_is_translated_without_cyrillic(lang, monkeypatch):
    bad = [(i, s) for i, _r, s in sweep(lang, monkeypatch) if CYR.search(s.replace("Сора", ""))]
    assert not bad, bad


def test_every_russian_reply_is_russian_not_bulgarian(monkeypatch):
    bad = []
    for intent, r, s in sweep("ru", monkeypatch):
        s = s.replace("Сора", "")
        if "ъ" in s or (re.search(r"ъ|\bсъм\b|\bсе\b", r) and i18n.tr(r, "ru") == r):
            bad.append((intent, r, s))
    assert not bad, bad


@pytest.mark.parametrize("lang", FOREIGN)
def test_timer_durations_use_the_words_of_the_language(lang):
    for secs in (5, 60, 90, 3600, 3900, 7200):
        t = i18n.duration_text(secs, lang)
        assert t and (lang == "ru" or not CYR.search(t))
    assert i18n.duration_text(1, "ru") == "1 секунда" and i18n.duration_text(2, "ru") == "2 секунды"
    assert i18n.duration_text(5, "ru") == "5 секунд" and i18n.duration_text(21, "ru") == "21 секунда"
    assert i18n.duration_text(90, "en") == "1 minute and 30 seconds"
    assert i18n.duration_text(30, "bg") is None


def test_greeting_and_tab_list_are_translated():
    i18n.set_language("de")
    g = A.greeting(True, "Pixie")
    assert not CYR.search(g) and "Pixie" in g
    assert not CYR.search(A.greeting(False, "Pixie"))
    assert i18n.tr("Имаш 8 таба: A, B и още 2.", "en").startswith("You have 8 tabs")
    assert i18n.tr("Имаш един таб: A.", "es") == "Tienes una pestaña: A."


# ---------------------------------------------------------------- движенията на героя

@pytest.mark.parametrize("said,act", [
    ("танцувай", "dance"), ("dance", "dance"), ("танцуй", "dance"), ("tanz", "dance"), ("baila", "dance"),
    ("седни", "sit"), ("sit down", "sit"), ("сядь", "sit"), ("setz dich", "sit"), ("siéntate", "sit"),
    ("помахай", "wave"), ("wave", "wave"), ("помаши", "wave"), ("winke", "wave"), ("saluda", "wave"),
    ("махни ми с ръка", "wave"), ("salúdame con la mano", "wave"), ("salúdame", "wave"),
    ("stand up", "stand"), ("подскочи", "cheer"), ("jump", "cheer"), ("hüpf", "cheer"),
])
def test_act_words_in_every_language_route_to_pixie_act(said, act):
    c = commands.parse(said, raw=said)
    assert c is not None and (c.intent, c.args) == ("pixie_act", {"act": act})


def test_act_calls_the_ui_bridge(monkeypatch, tmp_path):
    frames = tmp_path / "pixie" / "frames"
    frames.mkdir(parents=True)
    for n in ("dance_0", "sit_1", "wave_0", "cheer_0"):
        (frames / f"{n}.png").write_bytes(b"x")
    monkeypatch.setattr(A, "ART", tmp_path)
    acts = []
    a, sp, _ = make(character="pixie")
    a.ui.act = acts.append
    for said in ("Сора, танцувай", "Сора, sit down", "Сора, помахай", "Сора, stand up"):
        text(a, said)
    assert acts == ["dance", "sit", "wave", "stand"]
    assert sp.said == ["Гледай ме!", "Сядам.", "Ставам."]


def test_act_without_pictures_says_so_instead_of_crashing(monkeypatch, tmp_path):
    monkeypatch.setattr(A, "ART", tmp_path)
    a, sp, _ = make(character="pixie")
    a.ui.act = lambda act: pytest.fail("няма картинки")
    text(a, "Сора, танцувай")
    assert sp.said and "картинките" in sp.said[0]


@pytest.mark.parametrize("lang", FOREIGN)
def test_phrase_files_fill_every_argument(lang):
    data = json.loads((LOCALES / f"phrases_{lang}.json").read_text(encoding="utf-8"))
    bad = [(k, p) for k in intents.ARGUMENTED for p in data[k] if intents.fill_args(k, p) is None]
    assert not bad, bad


EXPECT = {
    "en": [("pixie_side", "go to the right", {"side": "right"}),
           ("pixie_monitor", "move to the second screen", {"which": "2"}),
           ("volume_set", "volume to half", {"level": 50}),
           ("timer", "wake me up in half an hour", {"seconds": 1800, "what": ""}),
           ("yt_seek", "rewind five seconds", {"seconds": -5}), ("scroll", "go to the very bottom", {"dir": "bottom"}),
           ("yt_volume", "turn the video up by ten", {"delta": 10}), ("pixie_act", "sit down", {"act": "sit"}),
           ("pixie_look", "shrink", {"which": "small"}), ("tab_go", "go to tab three", {"n": 3})],
    "ru": [("pixie_side", "иди направо", {"side": "right"}),
           ("pixie_monitor", "перейди на третий монитор", {"which": "3"}),
           ("volume_set", "звук на восемьдесят", {"level": 80}),
           ("timer", "таймер на двадцать минут", {"seconds": 1200, "what": ""}),
           ("yt_seek", "перемотай на минуту вперёд", {"seconds": 60}),
           ("scroll", "иди в самый низ", {"dir": "bottom"}),
           ("yt_volume", "сделай тише на ютубе", {"delta": -15}), ("pixie_act", "помаши мне рукой", {"act": "wave"}),
           ("pixie_look", "стань маленькой", {"which": "small"}),
           ("open_result", "открой последний результат", {"n": -1})],
    "de": [("pixie_side", "geh nach links", {"side": "left"}),
           ("pixie_monitor", "geh auf den nächsten monitor", {"which": "next"}),
           ("volume_set", "mach den ton auf dreißig prozent", {"level": 30}),
           ("timer", "weck mich in einer halben stunde", {"seconds": 1800, "what": ""}),
           ("yt_seek", "spul dreißig sekunden zurück", {"seconds": -30}),
           ("scroll", "geh ganz nach oben", {"dir": "top"}),
           ("yt_volume", "mach youtube ein bisschen leiser", {"delta": -15}),
           ("pixie_act", "tanz", {"act": "dance"}), ("pixie_look", "werde groß", {"which": "big"}),
           ("tab_go", "geh zum dritten tab", {"n": 3})],
    "es": [("pixie_side", "ve a la izquierda", {"side": "left"}),
           ("pixie_monitor", "ve al segundo monitor", {"which": "2"}),
           ("volume_set", "pon el volumen al máximo", {"level": 100}),
           ("timer", "pon una alarma para dentro de una hora", {"seconds": 3600, "what": ""}),
           ("yt_seek", "vuelve un minuto atrás", {"seconds": -60}), ("scroll", "baja la página", {"dir": "down"}),
           ("yt_volume", "pon youtube al veinte por ciento", {"level": 20}),
           ("pixie_act", "baila un poco", {"act": "dance"}), ("pixie_look", "hazte pequeña", {"which": "small"}),
           ("open_result", "abre el último resultado", {"n": -1})],
}


@pytest.mark.parametrize("lang", FOREIGN)
def test_arguments_are_read_correctly_in_every_language(lang):
    for intent, said, args in EXPECT[lang]:
        assert intents.fill_args(intent, said) == args, (lang, said)


@pytest.mark.parametrize("lang", FOREIGN)
def test_character_actions_by_meaning_and_decoys_do_not_steal(lang, tmp_path):
    m = matcher(all_phrases(lang), tmp_path, FakeEmbedder())
    data = json.loads((LOCALES / f"phrases_{lang}.json").read_text(encoding="utf-8"))
    for intent in ("pixie_act", "pixie_look", "pixie_side", "pixie_monitor", "pixie_hide", "pixie_show",
                   "pixie_sleep", "pixie_wake"):
        for phrase in data[intent]:
            cmd = intents.decide(m, phrase, 0.5, 0.0)
            assert cmd is None or cmd.intent == intent or phrase in data.get(cmd.intent, []), (lang, phrase, cmd)
    for phrase in data["decoy:chat"]:
        cmd = intents.decide(m, phrase, 0.5, 0.0)
        assert cmd is None or cmd.intent not in intents.NEVER_BY_SIMILARITY, (lang, phrase)


def test_act_phrases_are_not_shared_with_other_commands():
    for lang in FOREIGN + ["bg"]:
        every = all_phrases(lang)
        for key in ("pixie_act", "pixie_look"):
            for p in every[key]:
                others = [k for k, v in every.items() if k != key and p in v]
                assert not others, (lang, p, others)


def test_sleeping_assistant_wakes_in_every_language():
    for lang, said in (("de", "wach auf"), ("es", "despierta"), ("ru", "проснись"), ("en", "wake up"),
                       ("bg", "събуди се")):
        i18n.set_language(lang)
        a, sp, _ = make(language=lang)
        a.sleeping = True
        text(a, f"Сора, {said}")
        assert not a.sleeping, lang


def test_sleeping_assistant_wakes_by_meaning(tmp_path):
    i18n.set_language("de")
    a, sp, _ = make(language="de")
    a.intents = matcher(all_phrases("de"), tmp_path, FakeEmbedder())
    a.sleeping = True
    text(a, "Сора, komm schon, erscheine")
    assert not a.sleeping


# ---------------------------------------------------------------- числа

def test_number_words_of_other_languages():
    from pixie.text import find_number, ordinal
    for said, n in (("fünfundzwanzig", 25), ("двадцать пять", 25), ("twenty five", 25), ("treinta y cinco", 35),
                    ("hundert", 100), ("сто двадцать", 120)):
        assert find_number(said) == n, said
    assert find_number("ein bisschen") is None and find_number("pon una alarma") is None
    assert ordinal("das dritte ergebnis") == 3 and ordinal("el último") == -1 and ordinal("четвёртую") == 4


# ---------------------------------------------------------------- името

def test_rename_cases():
    for given, shown in (("Мими", "Мими"), ("  Luna!!  ", "Luna"), ("Мис   Кити", "Мис Кити"), ("Мими 🌸", "Мими 🌸"),
                         ("\"Мила\"", "Мила"), ("Zoé", "Zoé"), ("Ёжик", "Ёжик")):
        a, sp, _ = make()
        assert a.rename(given), given
        assert a.cfg["name"] == shown
        assert not any(re.search(r"[^\w\s\-']", w) for w in a.cfg["wake_words"]), a.cfg["wake_words"]
        for w in (shown, shown.lower()):
            assert split_wake_raw(f"{w}, колко е часът", a.wake_words)[0], (given, a.wake_words)


def test_rename_both_alphabets_old_name_stops_and_persona_follows():
    a, sp, _ = make(llm=FakeLLM())
    a.llm.character, a.llm.name = "pixie", None
    assert a.rename("Mimi")
    assert split_wake_raw("Мими, отвори ютуб", a.wake_words)[0]
    assert split_wake_raw("mimi open youtube", a.wake_words)[0]
    assert not split_wake_raw("Сора, отвори ютуб", a.wake_words)[0]
    assert a.llm.name == "Mimi" and "Mimi" in persona("pixie", a.llm.name)
    assert a.speaker.names == {} or isinstance(a.speaker.names, dict)


def test_rename_rejects_short_and_long_names_with_the_right_message():
    a, sp, _ = make()
    assert not a.rename("ab") and "поне три букви" in sp.said[-1]
    assert not a.rename("😀😀😀") and "поне три букви" in sp.said[-1]
    assert not a.rename("Х" * 25) and sp.said[-1] == "Това име е твърде дълго – до 24 знака."
    assert a.cfg["name"] == "Сора"
    long_bg = "Това име е твърде дълго – до 24 знака."
    for lang in FOREIGN:
        assert i18n.tr(long_bg, lang) != long_bg
        assert lang == "ru" or not CYR.search(i18n.tr(long_bg, lang))


def test_rename_is_saved_and_reloaded(tmp_path):
    a, sp, _ = make()
    path = tmp_path / "settings.json"
    a.save_cfg = lambda: config.save(a.cfg, path)
    assert a.rename("Мими")
    back = config.load(path)
    assert back["name"] == "Мими" and "мими" in back["wake_words"] and "mimi" in back["wake_words"]


# ---------------------------------------------------------------- езикът

class EngineSpeaker:
    mic_available = False

    def __init__(self):
        self.said, self.names, self.engines = [], {}, []
        self.volume = 0.9
        self.engine = type("E", (), {"speed": 1.0})()

    def say(self, t, to_mic=False): self.said.append(t)
    def stop(self): pass
    def wait(self, timeout=0): pass
    def set_engine(self, e): self.engines.append(e)


def test_language_cycle_changes_everything_live(monkeypatch):
    made = []
    import pixie.speak as speak
    monkeypatch.setattr(speak, "make_engine", lambda cfg: made.append(cfg["language"]) or object())
    a, _sp, _ = make(name="Pixie", wake_words=["pixie", "пикси"])
    a.speaker = EngineSpeaker()
    a.stt_fast = a.stt_full = FakeSTT([])
    a.stt_fast.language = "bg"
    saved = []
    a.save_cfg = lambda: saved.append(a.cfg["language"])
    cycle = ["en", "ru", "de", "es", "bg"]
    for lang in cycle:
        assert a.set_language(lang)
        for t in threading.enumerate():
            if t.name == "pixie-language":
                t.join(3)
        assert i18n.current() == lang and a.cfg["language"] == lang
        assert a.stt_fast.language == i18n.LANGUAGES[lang]["whisper"]
        assert a.speaker.said[-1] == i18n.SWITCHED[lang]
        assert split_wake_raw("Pixie, hello", a.wake_words)[0]
        assert i18n.date_text(lang=lang).split(",")[0] in i18n.WEEKDAYS[lang]
        assert a.speaker.names == i18n.spoken_names(a.cfg, lang)
    assert made == cycle and saved == cycle
    assert not a.set_language("bg")


def test_timer_reply_in_each_language_has_no_bulgarian_words():
    for lang in ("en", "de", "es"):
        i18n.set_language(lang)
        a, sp, _ = make(language=lang)
        a._dispatch(Command("timer", {"seconds": 90, "what": ""}, "x"))
        a.timers[0].cancel()
        assert not CYR.search(sp.said[-1]), sp.said


def test_wake_window_follows_the_configured_follow_up():
    a, sp, _ = make(follow_up_s=2.0)
    a.last_interaction = time.monotonic()
    a.awake_until = 0
    a.speech_ended()
    assert 1.0 < a.awake_until - time.monotonic() <= 2.0
    a2, _sp2, _ = make(follow_up_s=2.0)
    a2.speech_ended()                      # няма скорошен разговор → не слуша без името
    assert a2.awake_until == 0


def test_action_guard_knows_the_words_of_every_language():
    for action, said in (("timer", "set a timer for five minutes"), ("read", "read the page"),
                         ("summarize", "summarize this"), ("search", "suche nach Pfannkuchen"),
                         ("search", "busca receta de tortitas"), ("search", "найди рецепт блинов"),
                         ("mic_say", "say in the microphone I'm coming"),
                         ("timer", "поставь таймер на пять минут"), ("tab_go", "wechsle zum zweiten tab"),
                         ("open_result", "abre el segundo resultado")):
        assert A.Assistant._ACTION_WORDS[action].search(commands.norm(said)), (action, said)
    assert not A.Assistant._ACTION_WORDS["search"].search(commands.norm("нищо особено"))


def test_english_go_to_phrases_are_not_programs():
    for said, intent in (("go to tab two", "tab_go"), ("go to bed", "pixie_sleep"),
                         ("go to the second tab", "tab_go")):
        assert commands.parse(said, raw=said).intent == intent
