"""Слушане (разделяне на фрази) и говорене (опашка, прекъсване, уста) – без микрофон и високоговорители."""

import threading
import time

import numpy as np
import pytest

from pixie.listen import FRAME, Segmenter, level
from pixie.speak import Speaker, envelope


def frames(pattern: str, loud: int = 8000) -> list[bytes]:
    """'s' = говор (силен шум), '.' = тишина. Всеки знак е 30 ms."""
    rng = np.random.default_rng(1)
    out = []
    for ch in pattern:
        if ch == "s":
            a = (rng.standard_normal(FRAME) * loud).clip(-32767, 32767).astype(np.int16)
        else:
            a = np.zeros(FRAME, dtype=np.int16)
        out.append(a.tobytes())
    return out


def energy_vad(frame: bytes) -> bool:
    return level(frame) > 0.05


def run(pattern: str, **kw) -> list[np.ndarray]:
    seg = Segmenter(energy_vad, **kw)
    got = []
    for f in frames(pattern):
        r = seg.push(f)
        if r is not None:
            got.append(r)
    return got


def test_one_phrase():
    got = run("." * 20 + "s" * 40 + "." * 40)
    assert len(got) == 1
    # пред-запис (300 ms) + говор + края на тишината
    assert len(got[0]) >= 40 * FRAME


def test_two_phrases_with_pause():
    got = run("." * 10 + "s" * 30 + "." * 40 + "s" * 30 + "." * 40)
    assert len(got) == 2


def test_short_pause_stays_one_phrase():
    got = run("." * 10 + "s" * 20 + "." * 10 + "s" * 20 + "." * 40)
    assert len(got) == 1


def test_click_is_ignored():
    assert run("." * 10 + "s" * 2 + "." * 60) == []


def test_short_blip_below_min_is_dropped():
    assert run("." * 10 + "s" * 6 + "." * 40) == []


def test_silence_only():
    assert run("." * 300) == []


def test_max_length_cut():
    got = run("s" * 700 + "." * 40, max_ms=6000)
    assert len(got) >= 2
    assert all(len(g) <= 6000 // 30 * FRAME + FRAME for g in got)


def test_preroll_included():
    seg = Segmenter(energy_vad)
    pat = "." * 20 + "s" * 30 + "." * 30
    out = None
    for f in frames(pat):
        out = seg.push(f) if out is None else out
    # кадрите преди старта (до 300 ms) са включени → в началото има тишина
    assert out is not None and np.abs(out[:FRAME]).max() == 0


def test_level():
    assert level(np.zeros(480, dtype=np.int16).tobytes()) == 0
    assert level((np.ones(480) * 16384).astype(np.int16).tobytes()) == pytest.approx(0.5, abs=0.01)


# ---------------------------------------------------------------- говорене


class FakeEngine:
    def __init__(self, secs=0.05):
        self.secs = secs
        self.calls = []
        self.speed = 1.0

    def synth(self, text):
        self.calls.append(text)
        time.sleep(self.secs)
        sr = 16000
        t = np.linspace(0, self.secs, int(sr * self.secs), endpoint=False)
        return (np.sin(2 * np.pi * 220 * t) * 0.5).astype(np.float32), sr


def test_envelope_range():
    sr = 16000
    a = np.concatenate([np.zeros(sr // 2), np.sin(np.linspace(0, 400, sr)) * 0.5]).astype(np.float32)
    env = envelope(a, sr)
    assert env.min() >= 0 and env.max() <= 1
    assert env[:10].max() < 0.05 and env[-10:].mean() > 0.5


def test_envelope_empty():
    assert envelope(np.zeros(0, dtype=np.float32), 16000).size == 0


def test_speaker_says_sentences_in_order():
    eng = FakeEngine()
    mouth = []
    started, ended = threading.Event(), threading.Event()
    sp = Speaker(eng, on_mouth=mouth.append, on_start=started.set, on_end=ended.set, play=False)
    sp.say("Първо. Второ! Трето?")
    assert ended.wait(5)
    assert sp.spoken == ["Първо.", "Второ!", "Трето?"]
    assert started.is_set()
    assert mouth[-1] == 0.0


def test_speaker_stop_clears_queue():
    eng = FakeEngine(secs=0.01)
    sp = Speaker(eng, play=False)
    sp.stop()
    sp.say(" ".join(f"Изречение {i}." for i in range(50)))
    time.sleep(0.02)
    sp.stop()
    time.sleep(0.3)
    assert len(sp.spoken) < 50
    sp.say("Ново.")
    sp.wait(3)
    assert sp.spoken[-1] == "Ново."


def test_speaker_survives_engine_error():
    class Bad(FakeEngine):
        def synth(self, text):
            if "лошо" in text.lower():
                raise RuntimeError("boom")
            return super().synth(text)
    sp = Speaker(Bad(), play=False)
    sp.say("Добре. Лошо. Пак добре.")
    sp.wait(3)
    assert sp.spoken == ["Добре.", "Пак добре."]


@pytest.mark.slow
def test_piper_real_voice():
    from pixie.speak import PiperEngine
    eng = PiperEngine("bg_BG-dimitar-medium.onnx")
    a, sr = eng.synth("Здравей, аз съм Сора.")
    assert sr == 22050 and len(a) > sr * 0.8
    assert np.abs(a).max() > 0.05


@pytest.mark.slow
@pytest.mark.parametrize("voice", ["woman1", "woman2", "woman3"])
def test_bgmtts_female_voices(voice):
    from pixie.speak import BgmttsEngine
    eng = BgmttsEngine(voice)
    t = time.monotonic()
    a, sr = eng.synth("Здравей, аз съм Сора. Отварям Ютуб.")
    took = time.monotonic() - t
    assert sr == 24000 and len(a) > sr and np.abs(a).max() > 0.05
    # женски глас: основният тон е над 140 Hz (автокорелация върху звучните части)
    seg = a[: sr * 2].astype(np.float64)
    frame = int(sr * 0.04)
    f0s = []
    for i in range(0, len(seg) - frame, frame):
        x = seg[i:i + frame] - seg[i:i + frame].mean()
        if np.abs(x).max() < 0.05:
            continue
        ac = np.correlate(x, x, "full")[frame - 1:]
        lo, hi = sr // 400, sr // 70
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] > 0.3 * ac[0]:
            f0s.append(sr / lag)
    assert f0s and np.median(f0s) > 140, np.median(f0s) if f0s else None


def test_make_engine_falls_back_to_piper(monkeypatch):
    from pixie import speak
    monkeypatch.setattr(speak, "MODELS", speak.MODELS / "no-such-dir")
    eng = speak.make_engine({"tts_engine": "bgmtts"})
    assert isinstance(eng, speak.PiperEngine)


def test_stop_always_reopens_ears():
    """Прекъсване по средата трябва да извика on_end (иначе асистентът остава „глух“)."""
    ends = []
    sp = Speaker(FakeEngine(secs=0.05), on_end=lambda: ends.append(1), play=False)
    sp.say("Едно. Две. Три. Четири. Пет.")
    time.sleep(0.08)
    sp.stop()
    time.sleep(0.4)
    assert ends and not sp.speaking


def test_end_called_after_engine_error_on_last_sentence():
    class Bad(FakeEngine):
        def synth(self, text):
            if "лошо" in text.lower():
                raise RuntimeError("boom")
            return super().synth(text)
    ends = []
    sp = Speaker(Bad(), on_end=lambda: ends.append(1), play=False)
    sp.say("Добре. Лошо.")
    time.sleep(0.5)
    assert ends and not sp.speaking


def test_deafen_is_capped():
    from pixie.listen import Listener
    l = Listener.__new__(Listener)
    l.deaf_until = 0.0
    Listener.deafen(l, 600)
    assert l.deaf_until - time.monotonic() <= 60.5



def test_speaker_marks_mic_sentences():
    sp = Speaker(FakeEngine(), play=False)
    sp.say("За мен.")
    sp.say("За всички. Здравейте!", to_mic=True)
    sp.wait(5)
    assert sp.spoken_mic == ["За всички.", "Здравейте!"]
    assert sp.spoken == ["За мен.", "За всички.", "Здравейте!"]
