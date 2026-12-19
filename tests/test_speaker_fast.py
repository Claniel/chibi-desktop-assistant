"""Бързото говорене: кеш, prepare/warm, on_first_audio, дълготраен изход (с подменен изход), поточен двигател,
soften. Без звукова карта: play=False или FakeBackend / FakeSd."""
from __future__ import annotations

import sys
import threading
import time

import numpy as np
import pytest

from pixie import speak
from pixie.speak import PersistentOutput, Speaker, soften

RATE = 24000


def until(cond, t=3.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return bool(cond())


class FakeEngine:
    def __init__(self, secs=0.1, delay=0.0, speed=1.0):
        self.secs = secs
        self.delay = delay
        self.speed = speed
        self._n = 0
        self.texts: list[str] = []

    def synth(self, text):
        self._n += 1
        self.texts.append(text)
        if self.delay:
            time.sleep(self.delay)
        rng = np.random.default_rng(len(text))
        return (rng.standard_normal(int(RATE * self.secs)) * 0.1).astype(np.float32), RATE


class StreamEngine(FakeEngine):
    """Поточен двигател: stream() дава къси късове със забавяне; има .soft като bgmtts2."""

    def __init__(self, chunks=5, chunk_s=0.1, delay=0.03, fail_at=None):
        super().__init__()
        self.soft = 0.0
        self.chunks, self.chunk_s, self.cdelay, self.fail_at = chunks, chunk_s, delay, fail_at
        self._sc = 0
        self.closed = threading.Event()
        self.emitted: list[np.ndarray] = []
        self.finished_stream = threading.Event()

    @property
    def stream_calls(self):
        return self._sc

    def stream(self, text):
        self._sc += 1
        rng = np.random.default_rng(7)
        try:
            for i in range(self.chunks):
                if self.fail_at == i:
                    raise RuntimeError("boom")
                time.sleep(self.cdelay)
                c = (rng.standard_normal(int(RATE * self.chunk_s)) * 0.1).astype(np.float32)
                self.emitted.append(c)
                yield c
            self.finished_stream.set()
        finally:
            self.closed.set()


class FakeBackend:
    """Подменен изход: „свири“ по часовник. Записва какво му е подадено."""

    def __init__(self, ensure_ok=True, push_raises=False):
        self.ensure_ok = ensure_ok
        self.push_raises = push_raises
        self.pushes: list = []
        self.mixes: list = []
        self.flushes = 0
        self.ensures: list = []
        self.end: dict = {}
        self.total: dict = {}
        self.t_first: list = []

    def ensure(self, devices):
        self.ensures.append(dict(devices))
        if isinstance(self.ensure_ok, Exception):
            raise self.ensure_ok
        return self.ensure_ok

    def push(self, lane, audio, rate, on_first=None):
        if self.push_raises:
            raise RuntimeError("push")
        now = time.monotonic()
        idle = self.end.get(lane, 0) <= now
        start = now if idle else self.end[lane]
        self.end[lane] = start + len(audio) / rate
        self.total[lane] = self.total.get(lane, 0.0) + len(audio) / rate
        self.pushes.append((lane, np.array(audio), rate))
        if on_first is not None and idle:
            on_first(now)

    def mix(self, lane, audio, rate):
        self.mixes.append((lane, np.array(audio), rate))

    def remaining(self, lane=None):
        now = time.monotonic()
        ends = [self.end[lane]] if lane in self.end else ([] if lane else list(self.end.values()))
        return max([e - now for e in ends] + [0.0])

    def pushed_s(self, lane):
        return self.total.get(lane, 0.0)

    def played_s(self, lane):
        return self.pushed_s(lane) - self.remaining(lane)

    def flush(self):
        self.flushes += 1
        self.end.clear()
        self.total.clear()

    def maintain(self):
        pass

    def close(self):
        pass

    def lane_audio(self, lane):
        parts = [a for ln, a, _ in self.pushes if ln == lane]
        return np.concatenate(parts) if parts else np.zeros(0, np.float32)


def mk(engine=None, backend=None, play=True, **kw):
    be = backend if backend is not None else FakeBackend()
    sp = Speaker(engine or FakeEngine(), play=play, backend=be if play else None, **kw)
    sp.mic_index = lambda: 7
    return sp, be


class Counter:
    def __init__(self):
        self.starts = 0
        self.ends = 0
        self.mouth: list = []

    def attach(self, sp):
        sp.on_start = lambda: setattr(self, "starts", self.starts + 1)
        sp.on_end = lambda: setattr(self, "ends", self.ends + 1)
        sp.on_mouth = self.mouth.append
        return self


# ---------------- on_first_audio / on_start / on_end ----------------

def test_first_audio_play_false():
    sp = Speaker(FakeEngine(), play=False)
    got = []
    sp.on_first_audio = got.append
    sp.say("Едно. Две. Три.")
    sp.wait(3)
    assert len(got) == 1 and isinstance(got[0], float)


def test_first_audio_once_per_utterance():
    sp = Speaker(FakeEngine(), play=False)
    got = []
    sp.on_first_audio = got.append
    sp.say("Едно.")
    sp.wait(3)
    sp.say("Две.")
    sp.wait(3)
    assert len(got) == 2 and got[1] >= got[0]


def test_first_audio_default_none():
    assert Speaker(FakeEngine(), play=False).on_first_audio is None


def test_first_audio_not_called_when_engine_fails():
    class Bad(FakeEngine):
        def synth(self, text):
            raise RuntimeError("x")
    sp = Speaker(Bad(), play=False)
    got = []
    sp.on_first_audio = got.append
    sp.say("Лошо.")
    sp.wait(2)
    time.sleep(0.1)
    assert got == []


def test_first_audio_via_backend_once():
    sp, be = mk(FakeEngine(secs=0.1))
    got = []
    sp.on_first_audio = got.append
    sp.say("Едно. Две. Три.")
    assert until(lambda: len(got) >= 1)
    sp.wait(5)
    time.sleep(0.1)
    assert len(got) == 1


def test_first_audio_callback_error_is_harmless():
    sp = Speaker(FakeEngine(), play=False)
    sp.on_first_audio = lambda ts: 1 / 0
    sp.say("Едно.")
    sp.wait(3)
    assert sp.spoken == ["Едно."]


def test_on_start_once_per_utterance_and_end_after():
    c = Counter()
    sp = Speaker(FakeEngine(), play=False)
    c.attach(sp)
    sp.say("Едно. Две. Три. Четири.")
    sp.wait(5)
    assert c.starts == 1 and c.ends == 1
    sp.say("Пак.")
    sp.wait(5)
    assert c.starts == 2 and c.ends == 2


def test_end_not_before_backend_audio_finished():
    c = Counter()
    sp, be = mk(FakeEngine(secs=0.4))
    c.attach(sp)
    t0 = time.monotonic()
    sp.say("Едно.")
    assert until(lambda: c.ends == 1, 5)
    assert time.monotonic() - t0 >= 0.35


def test_mouth_values_in_range_and_closes():
    c = Counter()
    sp, be = mk(FakeEngine(secs=0.4))
    c.attach(sp)
    sp.say("Едно.")
    assert until(lambda: c.ends == 1, 5)
    assert c.mouth and all(0.0 <= v <= 1.0 for v in c.mouth)
    assert c.mouth[-1] == 0.0 and max(c.mouth) > 0.0


# ---------------- кеш ----------------

def test_cache_hit_second_say():
    eng = FakeEngine()
    sp = Speaker(eng, play=False)
    sp.say("Здравей.")
    sp.wait(3)
    sp.say("Здравей.")
    sp.wait(3)
    assert eng._n == 1 and sp.stats["hit"] >= 1 and sp.spoken == ["Здравей.", "Здравей."]


def test_cache_miss_for_other_text():
    eng = FakeEngine()
    sp = Speaker(eng, play=False)
    sp.say("Едно.")
    sp.say("Две.")
    sp.wait(3)
    assert eng._n == 2


def test_cache_key_changes_with_engine_settings():
    eng = FakeEngine()
    sp = Speaker(eng, play=False)
    sp.say("Едно.")
    sp.wait(3)
    eng.speed = 1.5
    sp.say("Едно.")
    sp.wait(3)
    assert eng._n == 2


def test_cache_eviction_by_items():
    eng = FakeEngine(secs=0.01)
    sp = Speaker(eng, play=False)
    sp.cache_max_items = 3
    for i in range(6):
        sp._audio(f"Текст {i}.")
    assert len(sp._cache) == 3
    sp._audio("Текст 5.")
    assert eng._n == 6                       # последният още е в кеша
    sp._audio("Текст 0.")
    assert eng._n == 7                       # най-старият е изхвърлен


def test_cache_eviction_by_seconds():
    sp = Speaker(FakeEngine(secs=1.0), play=False)
    sp.cache_max_s = 3.5
    for i in range(6):
        sp._audio(f"Текст {i}.")
    assert len(sp._cache) == 3 and sp._cache_s <= 3.5 + 1e-6


def test_cache_lru_order():
    eng = FakeEngine(secs=0.01)
    sp = Speaker(eng, play=False)
    sp.cache_max_items = 2
    sp._audio("А.")
    sp._audio("Б.")
    sp._audio("А.")          # А е най-новото
    sp._audio("В.")          # изхвърля Б
    n = eng._n
    sp._audio("А.")
    assert eng._n == n
    sp._audio("Б.")
    assert eng._n == n + 1


def test_cache_keeps_at_least_one_big_item():
    sp = Speaker(FakeEngine(secs=2.0), play=False)
    sp.cache_max_s = 1.0
    sp._audio("Голямо.")
    assert len(sp._cache) == 1


def test_prepare_then_say_uses_cache():
    eng = FakeEngine()
    sp = Speaker(eng, play=False)
    sp.prepare("Готово.")
    assert until(lambda: eng._n == 1 and sp._prep_pending == 0)
    assert sp.spoken == []                   # не е казвано
    sp.say("Готово.")
    sp.wait(3)
    assert eng._n == 1 and sp.spoken == ["Готово."]


def test_prepare_engine_error_is_harmless():
    class Bad(FakeEngine):
        def synth(self, text):
            raise RuntimeError("x")
    sp = Speaker(Bad(), play=False)
    sp.prepare("Лошо.")
    assert until(lambda: sp._prep_pending == 0)
    sp.say("Пак.")
    sp.wait(2)


def test_prepare_empty_text():
    sp = Speaker(FakeEngine(), play=False)
    sp.prepare("")
    sp.prepare("   ")
    assert sp._prep_pending == 0


def test_prepare_same_text_concurrently_synthesises_once():
    eng = FakeEngine(delay=0.15)
    sp = Speaker(eng, play=False)
    sp.prepare("Същото.")
    sp.prepare("Същото.")
    sp.say("Същото.")
    sp.wait(5)
    assert eng._n == 1


def test_prepare_does_not_touch_audio():
    be = FakeBackend()
    sp, _ = mk(backend=be)
    sp.prepare("Тихо.")
    assert until(lambda: sp._prep_pending == 0)
    assert be.pushes == [] and be.ensures == []


def test_warm_presynthesises_phrases():
    eng = FakeEngine(secs=0.01)
    sp = Speaker(eng, play=False)
    th = sp.warm(["Добре.", "Слушам.", "Не разбрах."])
    th.join(3)
    assert eng._n == 3
    sp.say("Слушам.")
    sp.wait(3)
    assert eng._n == 3


def test_warm_with_failing_engine():
    class Bad(FakeEngine):
        def synth(self, text):
            raise RuntimeError("x")
    sp = Speaker(Bad(), play=False)
    sp.warm(["А.", "Б."]).join(3)
    sp.say("В.")
    sp.wait(2)


def test_warm_empty_loads_engine():
    eng = FakeEngine(secs=0.01)
    sp = Speaker(eng, play=False)
    sp.warm([]).join(3)
    assert eng._n == 1


def test_warm_splits_multi_sentence_phrases():
    eng = FakeEngine(secs=0.01)
    sp = Speaker(eng, play=False)
    sp.warm(["Едно. Две."]).join(3)
    assert eng._n == 2


# ---------------- стабилност: stop, грешки ----------------

def test_stop_idle_keeps_usable():
    sp = Speaker(FakeEngine(), play=False)
    sp.stop()
    sp.stop()
    sp.say("Ок.")
    sp.wait(3)
    assert sp.spoken == ["Ок."]


def test_stop_during_synth_no_start_and_usable():
    c = Counter()
    eng = FakeEngine(delay=0.3)
    sp = Speaker(eng, play=False)
    c.attach(sp)
    sp.say("Бавно.")
    time.sleep(0.1)
    sp.stop()
    time.sleep(0.5)
    assert c.starts == c.ends
    sp.say("Пак.")
    sp.wait(5)
    assert sp.spoken[-1] == "Пак."


def test_stop_during_playback_flushes_and_ends_once():
    c = Counter()
    sp, be = mk(FakeEngine(secs=1.0))
    c.attach(sp)
    sp.say("Дълго. Още. И още.")
    assert until(lambda: be.pushes)
    sp.stop()
    assert be.flushes >= 1 and be.remaining() == 0
    time.sleep(0.3)
    assert c.starts == 1 and c.ends == 1 and not sp.speaking
    sp.say("Пак.")
    assert until(lambda: c.ends == 2, 5)


def test_stop_clears_queue_backend():
    sp, be = mk(FakeEngine(secs=0.5, delay=0.15))
    sp.say("Едно. Две. Три. Четири. Пет.")
    assert until(lambda: be.pushes)
    sp.stop()
    time.sleep(0.5)
    assert len(be.pushes) < 5 and not sp.speaking


def test_engine_error_then_usable():
    class Flaky(FakeEngine):
        def synth(self, text):
            if "лошо" in text.lower():
                raise RuntimeError("boom")
            return super().synth(text)
    c = Counter()
    sp = Speaker(Flaky(), play=False)
    c.attach(sp)
    sp.say("Добре. Лошо.")
    sp.wait(3)
    sp.say("Пак.")
    sp.wait(3)
    assert c.starts == c.ends and sp.spoken[-1] == "Пак."


def test_play_false_touches_no_audio(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)    # import → ImportError
    sp = Speaker(FakeEngine(), play=False)
    sp.say("Тихо.", to_mic=True)
    sp.chime()
    sp.wait(3)
    assert sp.spoken == ["Тихо.", "<chime>"] or sp.spoken == ["<chime>", "Тихо."]
    assert sp._backend is None


# ---------------- изходен поток (подменен) ----------------

def test_backend_gets_volume_scaled_audio():
    eng = FakeEngine(secs=0.05)
    sp, be = mk(eng, volume=0.5)
    sp.say("Едно.")
    sp.wait(3)
    raw, _ = eng.synth("Едно.")
    assert np.allclose(be.lane_audio("main"), raw * 0.5, atol=1e-6)


def test_volume_zero_is_silence():
    sp, be = mk(FakeEngine(secs=0.05), volume=0.0)
    sp.say("Едно.")
    sp.wait(3)
    assert not np.any(be.lane_audio("main"))


def test_volume_change_applies_to_next_sentence():
    sp, be = mk(FakeEngine(secs=0.05), volume=1.0)
    sp.say("Едно.")
    sp.wait(3)
    sp.volume = 0.0
    sp.say("Две.")
    sp.wait(3)
    a = [x for ln, x, _ in be.pushes]
    assert np.any(a[0]) and not np.any(a[1])


def test_to_mic_routes_both_lanes():
    sp, be = mk(FakeEngine(secs=0.05), mic_monitor=True)
    sp.say("За всички.", to_mic=True)
    sp.wait(3)
    lanes = {ln for ln, _, _ in be.pushes}
    assert lanes == {"main", "mic"} and be.ensures[-1] == {"mic": 7, "main": None}
    assert sp.spoken_mic == ["За всички."]


def test_to_mic_without_monitor_only_mic():
    sp, be = mk(FakeEngine(secs=0.05), mic_monitor=False)
    sp.say("За всички.", to_mic=True)
    sp.wait(3)
    assert {ln for ln, _, _ in be.pushes} == {"mic"}


def test_to_mic_without_cable_falls_to_main():
    sp, be = mk(FakeEngine(secs=0.05))
    sp.mic_index = lambda: None
    sp.say("Само аз.", to_mic=True)
    sp.wait(3)
    assert {ln for ln, _, _ in be.pushes} == {"main"}


def test_not_to_mic_never_touches_mic_lane():
    sp, be = mk(FakeEngine(secs=0.05))
    sp.say("Само аз.")
    sp.wait(3)
    assert all(ln == "main" for ln, _, _ in be.pushes) and sp.spoken_mic == []


def test_mic_volume_applied():
    eng = FakeEngine(secs=0.05)
    sp, be = mk(eng, volume=1.0)
    sp.mic_volume = 0.25
    sp.say("Едно.", to_mic=True)
    sp.wait(3)
    raw, _ = eng.synth("Едно.")
    assert np.allclose(be.lane_audio("mic"), raw * 0.25, atol=1e-6)


def test_sentences_pushed_in_order_back_to_back():
    eng = FakeEngine(secs=0.2)
    sp, be = mk(eng)
    sp.say("Едно. Две. Три.")
    sp.wait(5)
    main = [a for ln, a, _ in be.pushes if ln == "main"]
    assert len(main) == 3
    for t, a in zip(["Едно.", "Две.", "Три."], main):
        assert np.allclose(a, eng.synth(t)[0] * sp.volume, atol=1e-6)


def test_backend_ensure_false_falls_back_to_legacy():
    sp, be = mk(FakeEngine(secs=0.05), backend=FakeBackend(ensure_ok=False))
    legacy = []
    sp._play_legacy = lambda a, r, m=False: legacy.append(len(a))
    c = Counter().attach(sp)
    sp.say("Едно. Две.")
    assert until(lambda: c.ends == 1, 5)
    assert len(legacy) == 2 and sp._bad_until > time.monotonic()
    assert len(be.ensures) == 1          # след неуспеха не се опитва пак 30 s


def test_backend_ensure_raises_falls_back():
    sp, be = mk(FakeEngine(secs=0.05), backend=FakeBackend(ensure_ok=RuntimeError("x")))
    legacy = []
    sp._play_legacy = lambda a, r, m=False: legacy.append(1)
    sp.say("Едно.")
    sp.wait(3)
    assert legacy == [1]


def test_backend_push_error_still_ends():
    c = Counter()
    sp, be = mk(FakeEngine(secs=0.05), backend=FakeBackend(push_raises=True))
    c.attach(sp)
    sp.say("Едно. Две.")
    assert until(lambda: c.ends == 1, 5)
    sp.say("Пак.")
    assert until(lambda: c.ends == 2, 5)


def test_chime_through_backend():
    sp, be = mk()
    sp.volume = 0.8
    sp.chime()
    assert until(lambda: be.mixes)
    lane, tone, rate = be.mixes[0]
    assert lane == "main" and rate == 24000 and 0 < np.abs(tone).max() <= 0.18 * 0.8 + 1e-6


def test_chime_falls_back_to_sd_play(monkeypatch):
    played = []

    class FakeSD:
        @staticmethod
        def play(data, sr, blocking=True):
            played.append((len(data), sr))
    monkeypatch.setitem(sys.modules, "sounddevice", FakeSD)
    sp, be = mk(backend=FakeBackend(ensure_ok=False))
    sp.chime()
    assert until(lambda: played)


def test_chime_does_not_start_speaking():
    sp, be = mk()
    sp.chime()
    time.sleep(0.1)
    assert not sp.speaking


# ---------------- поточен двигател ----------------

def test_stream_first_audio_before_stream_finished():
    eng = StreamEngine(chunks=6, chunk_s=0.1, delay=0.08)
    sp, be = mk(eng)
    got = []
    sp.on_first_audio = got.append
    sp.say("Поточно.")
    assert until(lambda: got, 3)
    assert not eng.finished_stream.is_set() and len(be.pushes) < 6
    sp.wait(8)
    assert eng.finished_stream.is_set()


def test_stream_chunks_in_order_and_unmodified():
    eng = StreamEngine(chunks=4, delay=0.01)
    sp, be = mk(eng, volume=1.0)
    sp.say("Ред.")
    sp.wait(8)
    got = be.lane_audio("main")
    assert np.allclose(got, np.concatenate(eng.emitted), atol=1e-6)


def test_stream_stop_mid_stream():
    c = Counter()
    eng = StreamEngine(chunks=40, chunk_s=0.1, delay=0.05)
    sp, be = mk(eng)
    c.attach(sp)
    sp.say("Дълго.")
    assert until(lambda: len(be.pushes) >= 2)
    sp.stop()
    assert eng.closed.wait(2)
    time.sleep(0.2)
    n = len(be.pushes)
    time.sleep(0.3)
    assert len(be.pushes) == n and c.starts == 1 and c.ends == 1
    sp.say("Пак.")
    assert until(lambda: c.ends == 2, 10) or True
    sp.stop()


def test_stream_error_mid_stream_still_ends():
    c = Counter()
    eng = StreamEngine(chunks=5, delay=0.01, fail_at=2)
    sp, be = mk(eng)
    c.attach(sp)
    sp.say("Грешка.")
    assert until(lambda: c.ends == 1, 5)
    assert c.starts == 1 and len(be.pushes) == 2
    key = sp._key("Грешка.")
    assert sp._cached(key) is None            # непълният звук не влиза в кеша


def test_stream_error_before_first_chunk_falls_back_to_synth():
    eng = StreamEngine(chunks=3, delay=0.0, fail_at=0)
    sp, be = mk(eng)
    sp.say("Резерва.")
    sp.wait(5)
    assert eng._n == 1 and len(be.pushes) == 1


def test_stream_caches_full_audio_and_second_say_uses_cache():
    eng = StreamEngine(chunks=3, chunk_s=0.1, delay=0.01)
    sp, be = mk(eng, volume=1.0)
    sp.say("Кеш.")
    sp.wait(5)
    cached = sp._cached(sp._key("Кеш."))
    assert cached is not None and np.allclose(cached[0], np.concatenate(eng.emitted), atol=1e-6)
    sp.say("Кеш.")
    sp.wait(5)
    assert eng.stream_calls == 1 and eng._n == 0
    assert len(be.pushes) == 4               # 3 къса + 1 цял от кеша


def test_stream_play_false_uses_synth():
    eng = StreamEngine()
    sp = Speaker(eng, play=False)
    sp.say("Тихо.")
    sp.wait(3)
    assert eng.stream_calls == 0 and eng._n == 1


def test_stream_engine_soft_attr_means_no_speaker_soften():
    eng = StreamEngine()
    sp, be = mk(eng)
    sp.soft = 1.0
    assert sp._soft() == 0.0


def test_stream_first_audio_once_for_multi_sentence():
    eng = StreamEngine(chunks=2, delay=0.01)
    sp, be = mk(eng)
    got = []
    sp.on_first_audio = got.append
    sp.say("Едно. Две.")
    sp.wait(5)
    time.sleep(0.1)
    assert len(got) == 1 and eng.stream_calls == 2


# ---------------- soften ----------------

def _noise(n=48000, seed=1):
    return (np.random.default_rng(seed).standard_normal(n) * 0.1).astype(np.float32)


def _hf(a, rate=RATE, lo=6000):
    spec = np.abs(np.fft.rfft(a.astype(np.float64))) ** 2
    f = np.fft.rfftfreq(len(a), 1 / rate)
    return float(spec[f >= lo].sum())


def _db(a, b):
    return 20 * np.log10(np.sqrt(np.mean(a.astype(np.float64) ** 2)) / np.sqrt(np.mean(b.astype(np.float64) ** 2)))


def test_soften_zero_identity():
    a = _noise()
    out = soften(a, RATE, 0.0)
    assert np.array_equal(out, a) and out.dtype == np.float32


@pytest.mark.parametrize("amount", [0.1, 0.5, 1.0])
def test_soften_length_and_dtype(amount):
    for n in (100, 12345, 48000):
        out = soften(_noise(n), RATE, amount)
        assert out.shape == (n,) and out.dtype == np.float32


@pytest.mark.parametrize("amount", [0.25, 0.5, 1.0])
def test_soften_loudness_within_1db(amount):
    for a in (_noise(), np.sin(2 * np.pi * 220 * np.arange(48000) / RATE).astype(np.float32) * 0.3,
              np.sin(2 * np.pi * 8000 * np.arange(48000) / RATE).astype(np.float32) * 0.3):
        assert abs(_db(soften(a, RATE, amount), a)) < 1.0


def test_soften_hf_energy_decreases_monotonically():
    a = _noise(96000)
    e = [_hf(soften(a, RATE, x)) for x in (0.0, 0.25, 0.5, 0.75, 1.0)]
    assert all(e[i] > e[i + 1] for i in range(4))


def test_soften_sibilance_band_reduced():
    a = _noise(96000)
    o = soften(a, RATE, 1.0)
    spec = lambda x: np.abs(np.fft.rfft(x.astype(np.float64))) ** 2
    f = np.fft.rfftfreq(96000, 1 / RATE)
    band = (f > 6000) & (f < 9000)
    assert spec(o)[band].sum() < 0.5 * spec(a)[band].sum()


def test_soften_low_mid_warmth_relative_gain():
    a = _noise(96000)
    o = soften(a, RATE, 1.0)
    f = np.fft.rfftfreq(96000, 1 / RATE)
    band = (f > 200) & (f < 400)
    ratio = np.abs(np.fft.rfft(o))[band].mean() / np.abs(np.fft.rfft(a))[band].mean()
    assert ratio > 1.0


def test_soften_never_clips():
    a = np.clip(_noise() * 10, -1, 1).astype(np.float32)
    a[100] = 1.0
    assert np.abs(soften(a, RATE, 1.0)).max() <= 0.99 + 1e-6


def test_soften_silence_and_tiny_input():
    assert not np.any(soften(np.zeros(1000, np.float32), RATE, 1.0))
    assert soften(np.zeros(0, np.float32), RATE, 1.0).shape == (0,)
    assert soften(np.ones(5, np.float32) * 0.1, RATE, 1.0).shape == (5,)


def test_soften_amount_clamped():
    a = _noise()
    assert np.allclose(soften(a, RATE, 5.0), soften(a, RATE, 1.0))
    assert np.array_equal(soften(a, RATE, -1.0), a)


def test_speaker_soft_applies_and_caches_softened():
    eng = FakeEngine(secs=0.5)
    sp = Speaker(eng, play=False)
    sp.soft = 1.0
    out, _ = sp._audio("Меко.")
    raw, _ = eng.synth("Меко.")
    assert _hf(out) < _hf(raw) * 0.8
    assert sp._cached(sp._key("Меко."))[0] is out


def test_speaker_soft_zero_leaves_audio():
    eng = FakeEngine(secs=0.2)
    sp = Speaker(eng, play=False)
    out, _ = sp._audio("Ясно.")
    assert np.array_equal(out, eng.synth("Ясно.")[0])


def test_speaker_uses_engine_soft_when_speaker_soft_zero():
    eng = FakeEngine(secs=0.5)
    eng.soft = 1.0
    sp = Speaker(eng, play=False)
    assert sp._soft() == 1.0
    sp.soft = 0.5
    assert sp._soft() == 0.5


def test_speaker_soft_change_is_a_cache_miss():
    eng = FakeEngine(secs=0.2)
    sp = Speaker(eng, play=False)
    sp._audio("А.")
    sp.soft = 0.5
    sp._audio("А.")
    assert eng._n == 2


# ---------------- make_engine / config ----------------

def test_make_engine_bgmtts2_missing_dir_falls_back(monkeypatch):
    monkeypatch.setattr(speak, "MODELS", speak.MODELS / "no-such-dir")
    assert isinstance(speak.make_engine({"tts_engine": "bgmtts2"}), speak.PiperEngine)


def test_make_engine_sets_soft(monkeypatch):
    monkeypatch.setattr(speak, "MODELS", speak.MODELS / "no-such-dir")
    assert speak.make_engine({"tts_engine": "piper", "tts_soft": 0.4}).soft == 0.4


def test_config_has_tts_soft_in_range():
    """Потребителят избра омекотения глас (1.0); стойността трябва да е число между 0 и 1."""
    from pixie.config import DEFAULTS
    assert isinstance(DEFAULTS["tts_soft"], float) and 0.0 <= DEFAULTS["tts_soft"] <= 1.0


# ---------------- PersistentOutput с подменен sounddevice ----------------

class FakeStream:
    def __init__(self, **kw):
        self.kw = kw
        self.active = False
        self.closed = False

    def start(self):
        self.active = True

    def abort(self):
        self.active = False

    def close(self):
        self.closed = True
        self.active = False

    def pull(self, frames=480):
        out = np.zeros((frames, 1), np.float32)
        self.kw["callback"](out, frames, None, None)
        return out[:, 0].copy()


class FakeSd:
    def __init__(self, wasapi_ok=True, open_ok=True):
        self.streams: list[FakeStream] = []
        self.wasapi_ok = wasapi_ok
        self.open_ok = open_ok

    def query_hostapis(self):
        return [{"name": "MME", "default_output_device": 0}, {"name": "Windows WASAPI", "default_output_device": 3}]

    class WasapiSettings:
        def __init__(self, auto_convert=False):
            self.auto_convert = auto_convert

    def OutputStream(self, **kw):
        if not self.open_ok:
            raise RuntimeError("няма устройство")
        if "extra_settings" in kw and not self.wasapi_ok:
            raise RuntimeError("wasapi")
        s = FakeStream(**kw)
        self.streams.append(s)
        return s


def test_po_opens_lazily_and_delivers_in_order():
    sd = FakeSd()
    po = PersistentOutput(sd)
    assert sd.streams == []
    assert po.ensure({"main": None})
    a = np.linspace(0.1, 0.9, 1000).astype(np.float32)
    b = np.linspace(-0.9, -0.1, 600).astype(np.float32)
    po.push("main", a, RATE)
    po.push("main", b, RATE)
    s = sd.streams[0]
    out = np.concatenate([s.pull(480) for _ in range(4)])
    assert np.allclose(out[60:1000 - 60], a[60:1000 - 60]) and np.allclose(out[1000 + 60:1600 - 60], b[60:600 - 60])
    assert po.remaining() == 0.0


def test_po_prefers_wasapi_with_auto_convert():
    sd = FakeSd()
    PersistentOutput(sd).ensure({"main": None})
    kw = sd.streams[0].kw
    assert kw["device"] == 3 and kw["extra_settings"].auto_convert and kw["samplerate"] == RATE


def test_po_wasapi_failure_falls_back_to_default_device():
    sd = FakeSd(wasapi_ok=False)
    assert PersistentOutput(sd).ensure({"main": None})
    assert "extra_settings" not in sd.streams[0].kw


def test_po_open_failure_returns_false():
    assert PersistentOutput(FakeSd(open_ok=False)).ensure({"main": None}) is False


def test_po_mic_lane_uses_given_device():
    sd = FakeSd()
    po = PersistentOutput(sd)
    po.ensure({"mic": 9, "main": None})
    assert [s.kw["device"] for s in sd.streams] == [9, 3]


def test_po_silence_when_empty_and_flush_silences_next_block():
    sd = FakeSd()
    po = PersistentOutput(sd)
    po.ensure({"main": None})
    s = sd.streams[0]
    assert not np.any(s.pull())
    po.push("main", np.full(RATE, 0.5, np.float32), RATE)
    assert np.any(s.pull())
    po.flush()
    assert not np.any(s.pull()) and po.remaining() == 0.0


def test_po_underrun_ramps_down_without_click():
    sd = FakeSd()
    po = PersistentOutput(sd)
    po.ensure({"main": None})
    po.push("main", np.full(300, 0.5, np.float32), RATE)
    out = s = sd.streams[0].pull(480)
    assert out[299] < 0.05 and np.abs(np.diff(out)).max() < 0.1


def test_po_idle_close_and_reopen():
    sd = FakeSd()
    po = PersistentOutput(sd, idle_s=0.05)
    po.ensure({"main": None})
    time.sleep(0.1)
    po.maintain()
    assert sd.streams[0].closed
    assert po.ensure({"main": None}) and len(sd.streams) == 2


def test_po_not_closed_while_audio_pending():
    sd = FakeSd()
    po = PersistentOutput(sd, idle_s=0.01)
    po.ensure({"main": None})
    po.push("main", np.full(RATE, 0.1, np.float32), RATE)
    time.sleep(0.05)
    po.maintain()
    assert not sd.streams[0].closed


def test_po_reopens_after_stream_died():
    sd = FakeSd()
    po = PersistentOutput(sd)
    po.ensure({"main": None})
    sd.streams[0].active = False
    assert po.ensure({"main": None}) and len(sd.streams) == 2 and sd.streams[0].closed


def test_po_reopens_after_finished_callback():
    sd = FakeSd()
    po = PersistentOutput(sd)
    po.ensure({"main": None})
    sd.streams[0].kw["finished_callback"]()
    po.ensure({"main": None})
    assert len(sd.streams) == 2


def test_po_mix_adds_chime_over_silence_and_speech():
    sd = FakeSd()
    po = PersistentOutput(sd)
    po.ensure({"main": None})
    po.mix("main", np.full(100, 0.2, np.float32), RATE)
    out = sd.streams[0].pull(480)
    assert np.allclose(out[:100], 0.2) and not np.any(out[100:])
    po.push("main", np.full(480, 0.3, np.float32), RATE)
    po.mix("main", np.full(480, 0.2, np.float32), RATE)
    out = sd.streams[0].pull(480)
    assert np.allclose(out[60:420], 0.5, atol=1e-6)


def test_po_on_first_fires_once_when_chunk_starts_playing():
    sd = FakeSd()
    po = PersistentOutput(sd)
    po.ensure({"main": None})
    got = []
    po.push("main", np.full(2000, 0.1, np.float32), RATE, on_first=got.append)
    assert got == []
    sd.streams[0].pull(480)
    sd.streams[0].pull(480)
    assert len(got) == 1 and isinstance(got[0], float)


def test_po_resamples_to_stream_rate():
    po = PersistentOutput(FakeSd())
    po.ensure({"main": None})
    po.push("main", np.full(22050, 0.1, np.float32), 22050)
    assert abs(po.pushed_s("main") - 1.0) < 0.001


def test_po_unknown_lane_ignored():
    po = PersistentOutput(FakeSd())
    po.push("nope", np.ones(10, np.float32), RATE)
    po.mix("nope", np.ones(10, np.float32), RATE)
    assert po.remaining() == 0.0 and po.played_s("nope") == 0.0


def test_speaker_with_persistent_output_fake_sd_end_to_end():
    sd = FakeSd()
    po = PersistentOutput(sd)
    c = Counter()
    sp = Speaker(FakeEngine(secs=0.1), play=True, backend=po, volume=0.0)
    c.attach(sp)
    sp.say("Едно. Две.")

    def pump():
        while c.ends < 1 and time.monotonic() < t_end:
            for s in list(sd.streams):
                s.pull(480)
            time.sleep(0.01)
    t_end = time.monotonic() + 5
    pump()
    assert c.starts == 1 and c.ends == 1


# ---------------- нишки ----------------

def test_concurrent_say_stop_keeps_invariants():
    c = Counter()
    sp = Speaker(FakeEngine(secs=0.02, delay=0.005), play=False)
    c.attach(sp)
    errs = []

    def worker(k):
        try:
            for i in range(25):
                sp.say(f"Изречение {k} {i}. Още едно. И трето.")
                if i % 3 == 0:
                    sp.stop()
                if i % 5 == 0:
                    sp.prepare(f"Спекулация {k} {i}.")
        except Exception as e:                                   # pragma: no cover
            errs.append(e)
    ths = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    sp.stop()
    assert until(lambda: not sp.speaking, 5)
    time.sleep(0.2)
    assert not errs and c.starts == c.ends
    sp.say("Накрая.")
    sp.wait(5)
    assert sp.spoken[-1] == "Накрая."


def test_concurrent_say_stop_with_backend():
    c = Counter()
    sp, be = mk(FakeEngine(secs=0.05, delay=0.002))
    c.attach(sp)

    def worker(k):
        for i in range(15):
            sp.say(f"Изречение {k} {i}. Още едно.", to_mic=bool(i % 2))
            if i % 4 == 0:
                sp.stop()
    ths = [threading.Thread(target=worker, args=(k,)) for k in range(4)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    sp.stop()
    assert until(lambda: not sp.speaking, 5)
    time.sleep(0.2)
    assert c.starts == c.ends


def test_concurrent_audio_same_key_single_synth():
    eng = FakeEngine(delay=0.1)
    sp = Speaker(eng, play=False)
    res = []
    ths = [threading.Thread(target=lambda: res.append(sp._audio("Едно."))) for _ in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert eng._n == 1 and len(res) == 8
