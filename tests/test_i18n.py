"""Езиците: преводи (точни изречения и шаблони с променливи), смяна на езика на живо, гласът, подсказките
към езиковия модел, примерите за разбиране по смисъл и менюто."""

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from pixie import i18n
from pixie.phrases import DECOYS, PHRASES, all_phrases

LOCALES = Path(i18n.__file__).resolve().parent / "locales"
FOREIGN = [code for code in i18n.LANGUAGES if code != "bg"]
SRC = json.loads((LOCALES / "_source_bg.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def back_to_bulgarian():
    yield
    i18n.set_language("bg")


def ph(s):
    return sorted(re.findall(r"\{\w+\}", s))


@pytest.mark.parametrize("lang", FOREIGN)
def test_every_source_sentence_is_translated_with_the_same_placeholders(lang):
    table = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
    for item in SRC["strings"]:
        src = item["bg"]
        assert src in table, (lang, src)
        assert table[src].strip(), (lang, src)
        assert ph(table[src]) == ph(src), (lang, src, table[src])


@pytest.mark.parametrize("lang", FOREIGN)
def test_phrases_exist_for_every_intent_and_decoy(lang):
    data = json.loads((LOCALES / f"phrases_{lang}.json").read_text(encoding="utf-8"))
    assert set(data) == set(SRC["phrases"])
    for key, items in data.items():
        assert len(items) >= len(SRC["phrases"][key]) and all(isinstance(s, str) and s.strip() for s in items), key


def test_bulgarian_stays_untouched():
    i18n.set_language("bg")
    assert i18n.tr("Готово!") == "Готово!"
    assert i18n.tr("Звукът е 40 процента.") == "Звукът е 40 процента."


@pytest.mark.parametrize("lang,done", [("en", "Done!"), ("de", "Fertig!"), ("es", "¡Listo!")])
def test_exact_sentence(lang, done):
    assert i18n.tr("Готово!", lang) == done


def test_template_keeps_the_values_and_names_get_their_usual_spelling():
    out = i18n.tr("Звукът е 40 процента.", "en")
    assert "40" in out and "Звук" not in out
    assert i18n.tr("Отварям Ютуб.", "en") == "Opening YouTube."


def test_several_sentences_are_translated_one_by_one():
    """Шаблонът „Липсват ми картинките за {0}.“ не бива да глътне и следващото изречение."""
    out = i18n.tr("Липсват ми картинките за голямата версия. Свържи се с поддръжката.", "en")
    assert out == "I'm missing the pictures for the big version. Contact support."
    out = i18n.tr("Липсват картинките за танца. Свържи се с поддръжката: Discord: x.", "en")
    assert out == "The pictures for the dance are missing. Contact support: Discord: x."


def test_spaces_around_are_kept_and_unknown_text_is_left_as_it_is():
    assert i18n.tr("  Готово!  ", "en") == "  Done!  "
    assert i18n.tr("Нещо, което никой не е превел.", "en") == "Нещо, което никой не е превел."
    assert i18n.tr("Already English.", "en") == "Already English."


def test_help_text_keeps_the_name_slot():
    from pixie import commands
    for lang in FOREIGN:
        out = i18n.tr(commands.HELP_TEXT, lang)
        assert out != commands.HELP_TEXT and "{name}" in out
        out.format(name="Pixie")                                   # се попълва без грешка


def test_dates_and_time_in_every_language():
    dt = datetime(2026, 12, 19, 14, 5)
    assert i18n.date_text(dt, "bg") == "събота, 19 декември 2026"
    assert i18n.date_text(dt, "en") == "Saturday, December 19, 2026"
    assert i18n.date_text(dt, "de") == "Samstag, 19. Dezember 2026"
    assert i18n.date_text(dt, "es") == "sábado, 19 de diciembre de 2026"
    assert i18n.date_text(dt, "ru") == "суббота, 19 декабря 2026"
    assert set(i18n.TIME) == set(FOREIGN) and all("{time}" in t for t in i18n.TIME.values())


def test_prompt_tells_the_model_which_language():
    base = "Говориш естествен разговорен български. Обобщи на български."
    assert i18n.prompt(base, "bg") == base
    out = i18n.prompt(base, "de")
    assert "разговорен немски" in out and "на немски" in out and "Answer ONLY in German" in out


def test_persona_follows_the_language():
    from pixie import llm
    i18n.set_language("es")
    assert "Answer ONLY in Spanish" in llm.persona("pixie")
    i18n.set_language("bg")
    assert "Answer ONLY" not in llm.persona("pixie")


def test_phrases_in_another_language_are_added_to_the_same_intents():
    bg = all_phrases()
    en = all_phrases("en")
    assert set(en) == set(bg)
    assert len(en["time"]) > len(bg["time"]) and len(en["chat"]) > len(bg["chat"])
    assert set(PHRASES["time"]) <= set(en["time"])                     # българските остават
    assert len(all_phrases("xx")["time"]) == len(bg["time"])          # непознат език – само българските
    assert set(DECOYS) <= set(en)


def test_voice_for_each_language(monkeypatch, tmp_path):
    from pixie import speak
    (tmp_path / "voices").mkdir()
    for code in FOREIGN:
        (tmp_path / "voices" / i18n.LANGUAGES[code]["voice"]).write_bytes(b"x")
    monkeypatch.setattr(speak, "MODELS", tmp_path)
    for code in FOREIGN:
        eng = speak.make_engine({"language": code, "tts_speed": 1.0})
        assert isinstance(eng, speak.PiperEngine) and eng.path.name == i18n.LANGUAGES[code]["voice"]


def test_assistant_switches_language_live(monkeypatch):
    from test_assistant import make
    import pixie.speak
    monkeypatch.setattr(pixie.speak, "make_engine", lambda cfg: ("engine", cfg["language"]))
    a, sp, stt = make(["x"])
    stt.language = "bg"
    engines = []
    sp.set_engine = engines.append

    class Brw:
        lang = "bg"
    a.browser = Brw()
    langs = []

    class Matcher:
        def set_language(self, lang):
            langs.append(lang)
    a.intents = Matcher()
    saved = []
    a.save_cfg = lambda: saved.append(dict(a.cfg))
    assert a.set_language("de") is True
    assert i18n.current() == "de" and a.cfg["language"] == "de" and a.cfg["search_lang"] == "de"
    assert stt.language == "de" and a.browser.lang == "de" and langs == ["de"] and saved
    import time
    for _ in range(100):
        if any("Deutsch" in s for s in sp.said):
            break
        time.sleep(0.02)
    assert engines == [("engine", "de")] and any("Deutsch" in s for s in sp.said)
    sp.said.clear()
    a.say("Готово!")
    assert sp.said[-1] == "Fertig!"                                    # всичко, което казва – на новия език
    assert a.set_language("de") is False                              # вече е този


def test_language_menu_lists_every_language():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from pixie import ui
    chosen = []
    rows = [(info["name"], lambda c=code: chosen.append(c), "", "", code == "en") for code, info in i18n.LANGUAGES.items()]
    i18n.set_language("en")
    m = ui.build_menu(None, [("Език", rows, "language")])
    sub = m.actions()[0]
    assert sub.text() == "Language"                                   # заглавието – на избрания език
    names = [a.text() for a in sub.menu().actions()]
    assert names == [i["name"] for i in i18n.LANGUAGES.values()]      # езиците – на самите тях
    sub.menu().actions()[2].trigger()
    assert chosen == ["ru"]


# ---------------------------------------------------------------- свое име (менюто → „Име…“)

def test_wake_words_for_a_new_name_cover_both_alphabets():
    from pixie.text import split_wake
    assert i18n.wake_for_name("Pixie")[:2] == ["pixie", "пикси"]
    ww = i18n.wake_for_name("Мими")
    assert ww[:2] == ["мими", "mimi"]
    assert split_wake("Mimi, what time is it", ww) == (True, "what time is it")       # Whisper на английски
    assert split_wake("Мими, колко е часът", ww) == (True, "колко е часът")
    assert split_wake("мимоза е цвете", ww)[0] is False
    two = i18n.wake_for_name("Мис Кити")                                              # две думи – всяка се чува
    assert split_wake("Кити, пусни музика", two) == (True, "пусни музика")


def test_the_voice_says_the_name_in_its_own_alphabet():
    assert i18n.spoken_names({"name": "Pixie"}, "bg") == {"Pixie": "Пикси"}
    assert i18n.spoken_names({"name": "Pixie"}, "en") == {}
    assert i18n.spoken_names({"name": "Мими"}, "en") == {"Мими": "Mimi"}
    assert i18n.spoken_names({"name": "Мими"}, "ru") == {}


def test_rename_changes_everything_and_is_saved():
    from test_assistant import make, text
    a, sp, _ = make()
    sp.names = {}
    saved = []
    a.save_cfg = lambda: saved.append(dict(a.cfg))

    class Brain:
        name = None
    a.llm.name = None
    assert a.rename("  Мими!  ") is True
    assert a.cfg["name"] == "Мими" and a.cfg["wake_words"][:2] == ["мими", "mimi"] and saved
    assert a.llm.name == "Мими" and sp.said[-1] == "Добре, вече се казвам Мими."
    text(a, "Мими, колко е часът")
    assert "Часът е" in sp.said[-1]                                                  # отзовава се на новото име
    n = len(sp.said)
    text(a, "Пикси, колко е часът")
    assert len(sp.said) == n                                                          # на старото – вече не
    assert a.rename("Х") is False and "три букви" in sp.said[-1]


def test_persona_uses_the_chosen_name():
    from pixie import llm
    p = llm.persona("pixie", "Луна")
    assert "Ти си Луна" in p and "Пикси" not in p and "Pixie" not in p
    assert "Пикси" in llm.persona("pixie")


def test_menu_has_the_name_row():
    src = (Path(i18n.__file__).resolve().parent / "app.py").read_text(encoding="utf-8")
    assert '("Име…", lambda: open_rename(), "name")' in src
    assert all("Име…" in json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8")) for lang in FOREIGN)
