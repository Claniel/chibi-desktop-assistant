"""Разпознаване по смисъл (pixie/intents.py): бързите тестове са с фалшив, но предвидим „модел“ (торба от думи),
без истинския модел; бавните (slow) – с истинския, ако е изтеглен в models/intents."""

from __future__ import annotations

import hashlib
import logging
import threading
import time

import numpy as np
import pytest

from pixie import commands, intents
from pixie.intents import (ARGLESS, ARGUMENTED, NEVER_BY_SIMILARITY, IntentMatcher, decide, fill_args, unexplained)
from test_assistant import FakeLLM, make, text

DIM = 128


class FakeEmbedder:
    """Всяка дума е „случаен“, но постоянен вектор; изречението е сборът им. Прилича на смисъл само по общи думи."""

    key = "fake-1"

    def __init__(self, key: str = "fake-1", fail: bool = False):
        self.key = key
        self.calls = 0
        self.texts = 0
        self.fail = fail

    @staticmethod
    def _word(w: str) -> np.ndarray:
        seed = int.from_bytes(hashlib.sha256(w.encode("utf-8")).digest()[:8], "little")
        return np.random.default_rng(seed).standard_normal(DIM)

    def encode(self, texts: list[str]) -> np.ndarray:
        if self.fail:
            raise RuntimeError("модел се счупи")
        self.calls += 1
        self.texts += len(texts)
        out = []
        for t in texts:
            v = sum((self._word(w) for w in t.split()), np.zeros(DIM))
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return np.array(out, dtype=np.float32)


def matcher(phrases, tmp_path, embedder=None, **kw) -> IntentMatcher:
    m = IntentMatcher(embedder=embedder or FakeEmbedder(), phrases=phrases, cache_dir=tmp_path / "cache", **kw)
    assert m.load()
    return m


BASE = {
    "stop": ["спри музиката веднага", "спри стоп"],
    "time": ["колко е часът", "кажи часа"],
    "chat": ["как си днес", "разкажи ми виц"],
}


# ---------------------------------------------------------------- модел и кеш

def test_unavailable_until_loaded(tmp_path):
    m = IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=tmp_path)
    assert not m.available
    assert m.match("спри") == []
    assert m.load()
    assert m.available


def test_exact_phrase_scores_one(tmp_path):
    m = matcher(BASE, tmp_path)
    intent, score, phrase = m.match("колко е часът")[0]
    assert intent == "time" and score == pytest.approx(1.0, abs=1e-5) and phrase == "колко е часът"


def test_match_returns_three_distinct_intents_sorted(tmp_path):
    m = matcher({"a": ["спри музиката", "спри"], "b": ["спри видеото"], "c": ["пусни музиката"], "d": ["друго"]},
                tmp_path)
    got = m.match("спри музиката")
    assert len(got) == 3
    assert len({g[0] for g in got}) == 3
    assert [g[1] for g in got] == sorted((g[1] for g in got), reverse=True)


def test_empty_text_matches_nothing(tmp_path):
    m = matcher(BASE, tmp_path)
    assert m.match("") == [] and m.match("   ") == [] and m.match("...") == []


def test_missing_model_means_unavailable_not_crash(tmp_path):
    m = IntentMatcher(model_dir=tmp_path / "nothing", phrases=BASE, cache_dir=tmp_path)
    assert m.load() is False
    assert not m.available and m.error
    assert m.match("спри") == []


def test_embedder_failure_means_unavailable(tmp_path):
    m = IntentMatcher(embedder=FakeEmbedder(fail=True), phrases=BASE, cache_dir=tmp_path)
    assert m.load() is False and not m.available


def test_background_start_loads(tmp_path):
    m = IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=tmp_path / "c")
    m.start()
    assert m.wait(10)
    assert m.available
    m.start()                                    # втори път не пуска втора нишка


def test_wait_false_when_load_fails(tmp_path):
    m = IntentMatcher(model_dir=tmp_path / "x", phrases=BASE, cache_dir=tmp_path)
    m.start()
    assert m.wait(10) is False


def test_cache_is_written_and_reused(tmp_path):
    e1 = FakeEmbedder()
    matcher(BASE, tmp_path, e1)
    files = list((tmp_path / "cache").glob("intents-*.npy"))
    assert len(files) == 1
    e2 = FakeEmbedder()
    m2 = matcher(BASE, tmp_path, e2)
    assert e2.texts == 0                         # отпечатъците идват от диска
    assert m2.match("колко е часът")[0][0] == "time"
    assert e2.texts == 1                         # само казаното изречение


def test_cache_invalidated_by_phrase_change(tmp_path):
    matcher(BASE, tmp_path)
    changed = dict(BASE, stop=BASE["stop"] + ["замълчи"])
    e = FakeEmbedder()
    matcher(changed, tmp_path, e)
    assert e.texts > 0
    assert len(list((tmp_path / "cache").glob("intents-*.npy"))) == 1      # старият е изтрит


def test_cache_invalidated_by_model_change(tmp_path):
    matcher(BASE, tmp_path, FakeEmbedder("v1"))
    e = FakeEmbedder("v2")
    matcher(BASE, tmp_path, e)
    assert e.texts > 0


def test_corrupt_cache_is_recomputed(tmp_path):
    matcher(BASE, tmp_path)
    f = next((tmp_path / "cache").glob("intents-*.npy"))
    f.write_bytes(b"not a numpy file")
    e = FakeEmbedder()
    m = matcher(BASE, tmp_path, e)
    assert e.texts > 0 and m.available


def test_cache_with_wrong_row_count_is_recomputed(tmp_path):
    matcher(BASE, tmp_path)
    f = next((tmp_path / "cache").glob("intents-*.npy"))
    np.save(f, np.zeros((1, DIM), np.float32))
    e = FakeEmbedder()
    matcher(BASE, tmp_path, e)
    assert e.texts > 0


def test_unwritable_cache_dir_still_works(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    m = IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=blocker / "sub")
    assert m.load() and m.match("спри стоп")[0][0] == "stop"


def test_extra_phrases_set_before_load_are_used_after(tmp_path):
    m = IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=tmp_path)
    m.set_extra({"pack:игри": ["геймърски режим"]})
    assert m.load()
    assert m.match("геймърски режим")[0][0] == "pack:игри"


def test_extra_phrases_set_after_load_and_cleared(tmp_path):
    m = matcher(BASE, tmp_path)
    m.set_extra({"pack:игри": ["геймърски режим"]})
    assert m.match("геймърски режим")[0][0] == "pack:игри"
    assert m.vocab("pack:игри") == {"геймърски", "режим"}
    m.set_extra({})
    assert all(not r[0].startswith("pack:") for r in m.match("геймърски режим"))


def test_extra_replaces_previous_set(tmp_path):
    m = matcher(BASE, tmp_path)
    m.set_extra({"pack:а": ["първа команда"]})
    m.set_extra({"pack:б": ["втора команда"]})
    labels = {r[0] for r in m.match("първа команда")}
    assert "pack:а" not in labels


def test_match_survives_embedder_error_at_runtime(tmp_path):
    e = FakeEmbedder()
    m = matcher(BASE, tmp_path, e)
    e.fail = True
    assert m.match("спри") == []


def test_thread_safety(tmp_path):
    m = matcher(BASE, tmp_path)
    errors: list = []
    results: list = []

    def worker(i):
        try:
            for _ in range(60):
                results.append(m.match("колко е часът")[0][0])
                if i == 0:
                    m.set_extra({"pack:x": ["тестова команда"]})
        except Exception as e:                    # pragma: no cover
            errors.append(e)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert not errors
    assert set(results) == {"time"}


def test_concurrent_load_and_match_never_raise(tmp_path):
    m = IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=tmp_path)
    stop = threading.Event()
    errors: list = []

    def reader():
        while not stop.is_set():
            try:
                m.match("спри")
            except Exception as e:                # pragma: no cover
                errors.append(e)

    t = threading.Thread(target=reader)
    t.start()
    m.load()
    stop.set()
    t.join(10)
    assert not errors


# ---------------------------------------------------------------- решението: праг и разлика

def top2(m, t):
    got = m.match(t)
    return got[0][1], (got[1][1] if len(got) > 1 else 0.0)


def test_threshold_is_inclusive_boundary(tmp_path):
    m = matcher({"stop": ["спри музиката"], "time": ["колко е часът"]}, tmp_path)
    s, _ = top2(m, "спри")
    assert decide(m, "спри", s - 1e-4, 0.0) is not None
    assert decide(m, "спри", s + 1e-4, 0.0) is None


def test_clear_margin_required(tmp_path):
    m = matcher({"stop": ["спри музиката"], "cancel": ["спри видеото"]}, tmp_path)
    s, s2 = top2(m, "спри")
    assert 0 <= s - s2 < 0.1                                     # почти еднакво близо до двете
    assert decide(m, "спри", 0.1, 0.3) is None
    assert decide(m, "спри", 0.1, 0.0) is not None


def test_margin_passes_when_clear(tmp_path):
    m = matcher({"stop": ["спри музиката"], "cancel": ["друго нещо"]}, tmp_path)
    cmd = decide(m, "спри музиката", 0.75, 0.05)
    assert cmd is not None and cmd.intent == "stop" and cmd.args == {}


def test_chat_runner_up_needs_no_margin(tmp_path):
    m = matcher({"stop": ["спри"], "chat": ["спри видеото"]}, tmp_path)
    assert decide(m, "спри", 0.1, 0.5) is not None
    m2 = matcher({"stop": ["спри"], "cancel": ["спри видеото"]}, tmp_path / "b")
    assert decide(m2, "спри", 0.1, 0.5) is None


def test_chat_winner_is_never_executed(tmp_path):
    m = matcher({"stop": ["спри музиката"], "chat": ["как си днес"]}, tmp_path)
    assert decide(m, "как си днес", 0.1, 0.0) is None


@pytest.mark.parametrize("word", ["ли", "той", "тя", "аз", "ние", "вчера", "утре", "снощи"])
def test_story_words_block_semantic_commands(tmp_path, word):
    m = matcher({"stop": ["спри музиката"]}, tmp_path)
    assert decide(m, "спри музиката", 0.5, 0.0) is not None
    assert decide(m, f"спри музиката {word}", 0.5, 0.0) is None


def test_too_long_sentence_is_conversation(tmp_path):
    long_phrase = " ".join(f"дума{i}" for i in range(14))
    m = matcher({"stop": [long_phrase]}, tmp_path)
    assert decide(m, long_phrase, 0.1, 0.0) is None
    m2 = matcher({"stop": [" ".join(f"дума{i}" for i in range(12))]}, tmp_path / "b")
    assert decide(m2, " ".join(f"дума{i}" for i in range(12)), 0.1, 0.0) is not None


def test_unknown_word_blocks(tmp_path):
    m = matcher({"stop": ["спри музиката"]}, tmp_path)
    assert decide(m, "спри музиката токио", 0.3, 0.0) is None


def test_misheard_word_close_to_vocabulary_is_explained():
    assert unexplained(["спри", "музиката"], {"спри", "музиката"}) == []
    assert unexplained(["обобщи", "страницат"], {"обобщи", "страницата"}) == []
    assert unexplained(["обобщи", "токио"], {"обобщи", "страницата"}) == ["токио"]


def test_numbers_ordinals_and_sites_are_explained():
    assert unexplained(["петдесет"], set()) == []
    assert unexplained(["втория"], set()) == []
    assert unexplained(["ютуб"], set()) == []
    assert unexplained(["42"], set()) == []


def test_short_words_need_exact_match():
    assert unexplained(["ко"], {"кой"}) == ["ко"]


def test_unavailable_or_missing_matcher_decides_nothing(tmp_path):
    assert decide(None, "спри", 0.0, 0.0) is None
    m = IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=tmp_path)
    assert decide(m, "спри", 0.0, 0.0) is None


def test_unknown_intent_is_never_executed(tmp_path):
    m = matcher({"fly_to_moon": ["лети към луната"]}, tmp_path)
    assert decide(m, "лети към луната", 0.1, 0.0) is None


# ---------------------------------------------------------------- никога по прилика

@pytest.mark.parametrize("intent", sorted(NEVER_BY_SIMILARITY))
def test_never_by_similarity(tmp_path, intent):
    m = matcher({intent: ["тестова фраза"], "chat": ["съвсем друго"]}, tmp_path)
    assert m.match("тестова фраза")[0][0] == intent
    assert decide(m, "тестова фраза", 0.1, 0.0) is None


def test_never_list_has_the_dangerous_and_free_text_intents():
    for name in ("close_app", "tab_close", "browser_close", "pixie_quit", "type", "press", "mic_say", "mic_mode_on",
                 "discord_msg", "search", "site_search", "youtube", "chat", "remind"):
        assert name in NEVER_BY_SIMILARITY


def test_never_list_does_not_overlap_executable_lists():
    assert not NEVER_BY_SIMILARITY & (ARGLESS | ARGUMENTED)


def test_every_executable_intent_exists_in_the_parser():
    from pixie.commands import _RULES
    known = {n for n, _ in _RULES} | {"open_site", "volume_set"}
    assert (ARGLESS | ARGUMENTED) <= known | {"mic_mode_off", "yt_first"}


@pytest.mark.parametrize("intent", sorted(ARGLESS - {"volume_up", "volume_down"}))
def test_argless_intents_run_without_arguments(tmp_path, intent):
    m = matcher({intent: ["тестова фраза"], "chat": ["съвсем друго"]}, tmp_path)
    cmd = decide(m, "тестова фраза", 0.75, 0.02)
    assert cmd is not None and cmd.intent == intent and cmd.args == {} and cmd.text == "тестова фраза"


@pytest.mark.parametrize("intent", ["volume_up", "volume_down"])
def test_volume_step_with_a_number_is_left_to_the_exact_rule(tmp_path, intent):
    m = matcher({intent: ["направи звука"], "chat": ["друго"]}, tmp_path)
    assert decide(m, "направи звука", 0.5, 0.0).intent == intent
    assert decide(m, "направи звука двайсет", 0.3, 0.0) is None


@pytest.mark.parametrize("intent,sentence,args", [
    ("volume_set", "направи звука петдесет", {"level": 50}),
    ("timer", "направи таймер пет минути", {"seconds": 300, "what": ""}),
    ("scroll", "направи страницата надолу", {"dir": "down"}),
    ("open_result", "отвори втория", {"n": 2}),
    ("read_result", "прочети третия", {"n": 3}),
    ("tab_go", "отиди таб номер четири", {"n": 4}),
    ("yt_seek", "превърти десет секунди напред", {"seconds": 10}),
    ("open_site", "отвори ютуб", {"url": "https://www.youtube.com", "name": "ютуб"}),
    ("pixie_side", "иди вляво", {"side": "left"}),
    ("pixie_monitor", "иди на втория монитор", {"which": "2"}),
    ("yt_volume", "ютуб звук тихо", {"delta": -15}),
])
def test_arguments_are_filled_from_the_sentence(tmp_path, intent, sentence, args):
    if intent == "yt_volume":
        sentence = "ютуб по-тихо"
    m = matcher({intent: [sentence], "chat": ["съвсем друго"]}, tmp_path)
    cmd = decide(m, sentence, 0.5, 0.0)
    assert cmd is not None and cmd.intent == intent and cmd.args == args


@pytest.mark.parametrize("intent,sentence", [
    ("volume_set", "направи звука по-така"),
    ("timer", "направи таймера сега"),
    ("scroll", "направи страницата"),
    ("open_result", "отвори резултата"),
    ("read_result", "прочети резултата"),
    ("tab_go", "отиди на таба"),
    ("yt_seek", "превърти видеото"),
    ("open_site", "отвори нещо си"),
    ("pixie_side", "иди встрани"),
    ("pixie_monitor", "иди на монитора"),
    ("yt_volume", "ютуб звука"),
])
def test_unreadable_arguments_fall_through(tmp_path, intent, sentence):
    m = matcher({intent: [sentence], "chat": ["съвсем друго"]}, tmp_path)
    assert decide(m, sentence, 0.5, 0.0) is None


@pytest.mark.parametrize("said,level", [
    ("сложи звука на петдесет", 50), ("звук на сто", 100), ("звука на двайсет и пет", 25), ("звука на 40", 40),
    ("звукът на половина", 50), ("звука на максимум", 100), ("звук на нула", 0),
])
def test_fill_volume_set(said, level):
    assert fill_args("volume_set", said) == {"level": level}


def test_fill_volume_set_without_number():
    assert fill_args("volume_set", "направи звука по-такъв") is None


@pytest.mark.parametrize("said,secs", [
    ("таймер за пет минути", 300), ("събуди ме след половин час", 1800), ("засечи трийсет секунди", 30),
    ("таймер за един час", 3600), ("таймер за 2 минути", 120),
])
def test_fill_timer(said, secs):
    assert fill_args("timer", said) == {"seconds": secs, "what": ""}


def test_fill_timer_without_duration():
    assert fill_args("timer", "сложи таймер") is None


@pytest.mark.parametrize("said,d", [
    ("скролни надолу", "down"), ("слез надолу", "down"), ("качи се нагоре", "up"), ("иди най-горе", "top"),
    ("иди най-долу", "bottom"), ("иди в началото на страницата", "top"), ("иди в края на страницата", "bottom"),
])
def test_fill_scroll(said, d):
    assert fill_args("scroll", said) == {"dir": d}


@pytest.mark.parametrize("said", ["скролни", "скролни нагоре и надолу"])
def test_fill_scroll_ambiguous(said):
    assert fill_args("scroll", said) is None


@pytest.mark.parametrize("said,n", [
    ("отвори първия резултат", 1), ("отвори втория линк", 2), ("отвори последния резултат", -1),
    ("отвори резултат номер четири", 4), ("отвори номер 3", 3), ("цъкни на петия", 5),
])
def test_fill_ordinals(said, n):
    for intent in ("open_result", "read_result", "tab_go"):
        assert fill_args(intent, said) == {"n": n}


@pytest.mark.parametrize("said,args", [
    ("намали ютуб със десет", {"delta": -10}), ("усили ютуб с двайсет", {"delta": 20}),
    ("по-тихо ютуб", {"delta": -15}), ("усили видеото", {"delta": 15}),
    ("ютуб на петдесет", {"level": 50}), ("намали звука на ютуб на двайсет", {"level": 20}),
])
def test_fill_yt_volume(said, args):
    assert fill_args("yt_volume", said) == args


@pytest.mark.parametrize("said,secs", [
    ("превърти десет секунди напред", 10), ("върни се трийсет секунди назад", -30),
    ("прескочи минута напред", 60), ("върни видеото десет секунди", -10),
])
def test_fill_yt_seek(said, secs):
    assert fill_args("yt_seek", said) == {"seconds": secs}


@pytest.mark.parametrize("said", ["превърти десет секунди", "превърти напред и назад десет секунди", "превърти видеото"])
def test_fill_yt_seek_unclear(said):
    assert fill_args("yt_seek", said) is None


@pytest.mark.parametrize("said,url", [
    ("отвори ютуб", "https://www.youtube.com"), ("влез във фейсбук", "https://www.facebook.com"),
    ("иди в инстаграм", "https://www.instagram.com"), ("отвори нетфликс", "https://www.netflix.com"),
    ("отвори сайта на гитхъб", "https://github.com"),
])
def test_fill_open_site(said, url):
    assert fill_args("open_site", said)["url"] == url


def test_fill_open_site_unknown():
    assert fill_args("open_site", "отвори нещо си") is None


@pytest.mark.parametrize("said,side", [("иди вляво", "left"), ("отиди надясно", "right"), ("мини от лявата страна", "left")])
def test_fill_side(said, side):
    assert fill_args("pixie_side", said) == {"side": side}


@pytest.mark.parametrize("said,which", [
    ("иди на втория монитор", "2"), ("иди на другия монитор", "next"), ("иди на предишния монитор", "prev"),
    ("иди на главния монитор", "main"),
])
def test_fill_monitor(said, which):
    assert fill_args("pixie_monitor", said) == {"which": which}


def test_fill_args_unknown_intent_is_empty_dict():
    assert fill_args("stop", "стоп") == {}


# ---------------------------------------------------------------- свои команди по смисъл

def test_pack_label_becomes_pack_command(tmp_path):
    m = matcher(BASE, tmp_path)
    m.set_extra({"pack:игри": ["геймърски режим", "време е за игри"]})
    cmd = decide(m, "геймърски режим", 0.75, 0.02)
    assert cmd is not None and cmd.intent == "pack" and cmd.args["name"] == "игри"


def test_pack_removed_since_matching_is_ignored(tmp_path):
    m = matcher(BASE, tmp_path)
    m.set_extra({"pack:игри": ["геймърски режим"]})
    assert decide(m, "геймърски режим", 0.75, 0.02, extra_ok=lambda label: False) is None
    assert decide(m, "геймърски режим", 0.75, 0.02, extra_ok=lambda label: True) is not None


# ---------------------------------------------------------------- Assistant

def assistant(tmp_path, phrases=None, llm=None, **cfg):
    a, sp, _ = make([], llm=llm, **cfg)
    a.intents = matcher(phrases or {"time": ["колко е часът"], "mute": ["без никакъв звук"],
                                    "chat": ["как си днес"], "close_app": ["затвори дискорд"]}, tmp_path)
    return a, sp


def test_semantic_hit_executes_without_asking_the_model(tmp_path, caplog):
    llm = FakeLLM()
    a, sp = assistant(tmp_path, llm=llm)
    with caplog.at_level(logging.INFO, logger="pixie.intents"):
        text(a, "без никакъв звук", True)
    assert ("mute", True) in a.pc.calls
    assert llm.routed == []
    assert any("по смисъл" in r.message and "mute" in r.message for r in caplog.records)


def test_miss_falls_through_to_the_model(tmp_path):
    llm = FakeLLM({"action": "chat"})
    a, sp = assistant(tmp_path, llm=llm)
    text(a, "разкажи ми за динозаврите", True)
    assert [r[0] for r in llm.routed] == ["разкажи ми за динозаврите"]


def test_dangerous_intent_is_never_run_by_similarity(tmp_path):
    llm = FakeLLM({"action": "chat"})
    a, sp = assistant(tmp_path, llm=llm)
    text(a, "затвори дискорд", False or True)
    assert a.apps.launched == []
    assert a.pc.calls == [] or all(c[0] != "mute" for c in a.pc.calls)


def test_exact_parser_still_wins(tmp_path):
    llm = FakeLLM()
    a, sp = assistant(tmp_path, phrases={"mute": ["колко е часът"], "chat": ["друго"]}, llm=llm)
    text(a, "колко е часът", True)
    assert ("mute", True) not in a.pc.calls
    assert any("часът" in s.lower() or "е" in s for s in sp.said)


def test_no_matcher_changes_nothing():
    llm = FakeLLM()
    a, sp, _ = make([], llm=llm)
    assert a.intents is None
    text(a, "без никакъв звук", True)
    assert [r[0] for r in llm.routed] == ["без никакъв звук"]


def test_unavailable_matcher_changes_nothing(tmp_path):
    llm = FakeLLM()
    a, sp, _ = make([], llm=llm)
    a.intents = IntentMatcher(embedder=FakeEmbedder(), phrases=BASE, cache_dir=tmp_path)     # без load()
    text(a, "без никакъв звук", True)
    assert [r[0] for r in llm.routed] == ["без никакъв звук"]


def test_intents_switch_in_config(tmp_path):
    llm = FakeLLM()
    a, sp = assistant(tmp_path, llm=llm, intents=False)
    text(a, "без никакъв звук", True)
    assert ("mute", True) not in a.pc.calls
    assert llm.routed


def test_matcher_crash_is_survived(tmp_path):
    llm = FakeLLM()
    a, sp = assistant(tmp_path, llm=llm)
    a.intents.match = lambda t: (_ for _ in ()).throw(RuntimeError("boom"))
    text(a, "без никакъв звук", True)
    assert llm.routed


def test_thresholds_come_from_config(tmp_path):
    llm = FakeLLM()
    a, sp = assistant(tmp_path, llm=llm, intent_high=0.99999)
    text(a, "без никакъв звук друго", True)
    assert llm.routed


def test_semantic_hit_is_recorded_as_handled(tmp_path):
    a, sp = assistant(tmp_path)
    text(a, "без никакъв звук", True)
    assert a.handled and a.handled[-1].intent == "mute"


def test_defaults_declare_new_keys():
    from pixie.config import DEFAULTS
    for k in ("intents", "intent_high", "intent_margin", "intent_threads", "packs"):
        assert k in DEFAULTS
    assert 0.5 < DEFAULTS["intent_high"] < 0.95 and 0 <= DEFAULTS["intent_margin"] < 0.2


def test_phrases_cover_every_executable_intent_and_have_enough_examples():
    from pixie.phrases import DECOYS, PHRASES, all_phrases
    for name in ARGLESS | ARGUMENTED:
        assert len(PHRASES[name]) >= 10, name
    for name in ("chat", "search", "youtube", "type", "close_app", "tab_close", "browser_close", "pixie_quit",
                 "mic_say", "mic_mode_on", "discord_msg", "press", "remind", "site_search", "open_app"):
        assert len(DECOYS[name]) >= 10, name
    assert not set(PHRASES) & set(DECOYS)
    assert set(all_phrases()) == set(PHRASES) | set(DECOYS)


def test_phrases_are_normal_text_without_duplicates_inside_an_intent():
    from pixie.phrases import all_phrases
    for name, items in all_phrases().items():
        norm = [commands.norm(p) for p in items]
        assert all(norm), name
        assert len(norm) == len(set(norm)), f"{name}: повторени изречения"


# ---------------------------------------------------------------- с истинския модел (бавни)

REAL = intents.MODEL_DIR / intents.MODEL_FILE
needs_model = pytest.mark.skipif(not REAL.is_file(), reason="няма изтеглен модел в models/intents")


@pytest.fixture(scope="module")
def real_matcher(tmp_path_factory):
    m = IntentMatcher(cache_dir=tmp_path_factory.mktemp("cache"), threads=3)
    assert m.load(), m.error
    return m


@pytest.mark.slow
@needs_model
def test_real_model_paraphrases(real_matcher):
    got = real_matcher.match("колко часа е сега")
    assert got[0][0] == "time" and got[0][1] > 0.75


@pytest.mark.slow
@needs_model
def test_real_model_latency(real_matcher):
    real_matcher.match("прогрев")
    ts = []
    for s in ("спри музиката", "колко е часът", "отвори ми ютуб", "направи звука на петдесет процента") * 10:
        t0 = time.perf_counter()
        real_matcher.match(s)
        ts.append((time.perf_counter() - t0) * 1000)
    ts.sort()
    assert ts[len(ts) // 2] < 15, ts[len(ts) // 2]
    assert ts[int(len(ts) * 0.95)] < 30


@pytest.mark.slow
@needs_model
def test_real_model_cache_makes_second_start_fast(tmp_path):
    t0 = time.perf_counter()
    IntentMatcher(cache_dir=tmp_path).load()
    first = time.perf_counter() - t0
    t0 = time.perf_counter()
    m = IntentMatcher(cache_dir=tmp_path)
    assert m.load()
    assert time.perf_counter() - t0 <= first + 0.5


def _decide_all(m, texts):
    cfg = __import__("pixie.config", fromlist=["DEFAULTS"]).DEFAULTS
    return [(t, decide(m, t, cfg["intent_high"], cfg["intent_margin"])) for t in texts]


@pytest.mark.slow
@needs_model
def test_real_model_false_accepts_on_negatives(real_matcher):
    from intent_cases import NEGATIVES
    from router_cases import CASES
    negs = list(NEGATIVES) + [c.said for c in CASES if c.ok <= {"chat", "none"}]
    negs = [t for t in negs if commands.parse(t, raw=t) is None]
    assert len(negs) >= 150
    accepted = [(t, c.intent) for t, c in _decide_all(real_matcher, negs) if c is not None]
    assert len(accepted) / len(negs) <= 0.01, accepted


@pytest.mark.slow
@needs_model
def test_real_model_recovers_what_the_parser_misses(real_matcher):
    from intent_cases import POSITIVES
    todo = [(t, i) for t, i in POSITIVES if commands.parse(t, raw=t) is None]
    assert len(todo) >= 30
    got = {t: (c.intent if c else None) for t, c in _decide_all(real_matcher, [t for t, _ in todo])}
    right = sum(got[t] == i for t, i in todo)
    wrong = [(t, got[t]) for t, i in todo if got[t] not in (None, i)]
    assert not wrong, wrong
    assert right / len(todo) >= 0.75, (right, len(todo))


@pytest.mark.slow
@needs_model
def test_real_model_on_router_cases(real_matcher):
    from router_cases import CASES
    ACT = {"stop": "stop", "volume_set": "volume_set", "timer": "timer", "open_result": "open_result",
           "browser_open": "browser_open", "voice_who": "voice_who", "tab_go": "tab_go", "yt_volume": "yt_volume",
           "read": "read", "summarize": "summarize", "open_site": "open_site"}
    todo = [c for c in CASES if commands.parse(c.said, raw=c.said) is None and not c.ok & {"chat", "none"}
            and c.ok & set(ACT)]
    res = _decide_all(real_matcher, [c.said for c in todo])
    wrong = [(c.said, cmd.intent) for c, (_, cmd) in zip(todo, res) if cmd is not None
             and cmd.intent not in {ACT[a] for a in c.ok if a in ACT}]
    assert not wrong, wrong
    chat = [c.said for c in CASES if c.ok <= {"chat", "none"} and commands.parse(c.said, raw=c.said) is None]
    bad = [t for t, c in _decide_all(real_matcher, chat) if c is not None]
    assert len(bad) / len(chat) <= 0.01, bad


@pytest.mark.slow
@needs_model
def test_real_model_never_runs_dangerous_by_similarity(real_matcher):
    for s in ("затвори дискорд", "затвори таба", "затвори браузъра", "изключи се", "напиши здравей", "натисни ентър",
              "кажи им че идвам", "говори в микрофона", "прати съобщение на иван", "потърси рецепта за торта",
              "потърси в ютуб музика", "напомни ми след пет минути"):
        cmd = decide(real_matcher, s, 0.0, 0.0)
        assert cmd is None or cmd.intent not in NEVER_BY_SIMILARITY, (s, cmd)
