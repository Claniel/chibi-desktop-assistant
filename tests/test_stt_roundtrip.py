"""Истински модели: Piper казва фраза → Whisper я чува → името и командата се разпознават.
Мери и колко бързо става (процесор)."""

import time

import numpy as np
import pytest

from pixie.commands import parse
from pixie.config import DEFAULTS
from pixie.speak import BgmttsEngine
from pixie.stt import Whisper
from pixie.text import split_wake

pytestmark = pytest.mark.slow

PHRASES = [
    ("Сора, отвори Ютуб.", "open_site"),
    ("Сора, колко е часът?", "time"),
    ("Сора, потърси рецепта за палачинки.", "search"),
    ("Сора, усили звука.", "volume_up"),
    ("Сора, сложи таймер за пет минути.", "timer"),
    ("Сора, прочети статията.", "read"),
    ("Сора, отвори втория резултат.", "open_result"),
    ("Сора, спри.", "stop"),
    ("Сора, иди вляво.", "pixie_side"),
    ("Сора, отвори Дискорд.", "open_app"),
]
NOT_ADDRESSED = ["Днес времето е много хубаво.", "Отиди до магазина и купи хляб.", "Какво ще правим довечера?"]


def to16k(audio: np.ndarray, sr: int) -> np.ndarray:
    n = int(len(audio) * 16000 / sr)
    x = np.linspace(0, len(audio) - 1, n)
    out = np.interp(x, np.arange(len(audio)), audio).astype(np.float32)
    pad = np.zeros(3200, dtype=np.float32)
    return np.concatenate([pad, out, pad])


@pytest.fixture(scope="module")
def voice():
    return BgmttsEngine("woman3")   # истински български изговор (Piper „Dimitar“ казва „Буанк“)


@pytest.fixture(scope="module")
def fast():
    return Whisper("small", "auto", 4, "bg")


@pytest.fixture(scope="module")
def full():
    return Whisper("large-v3-turbo", "auto", 6, "bg")


def test_fast_model_hears_name(voice, fast):
    hits, times = 0, []
    for text, _ in PHRASES:
        a, sr = voice.synth(text)
        t = time.monotonic()
        heard_text = fast.transcribe(to16k(a, sr))
        times.append(time.monotonic() - t)
        heard, _ = split_wake(heard_text, DEFAULTS["wake_words"])
        hits += heard
        print(f"  small: {text!r} → {heard_text!r} {'✓' if heard else '✗'}")
    print(f"  small: име {hits}/{len(PHRASES)}, средно {np.mean(times[1:]):.2f} s на фраза")
    assert hits >= len(PHRASES) - 2


def test_fast_model_no_false_name(voice, fast):
    for text in NOT_ADDRESSED:
        a, sr = voice.synth(text)
        heard_text = fast.transcribe(to16k(a, sr))
        heard, _ = split_wake(heard_text, DEFAULTS["wake_words"])
        assert not heard, heard_text


def test_full_model_understands_commands(voice, full):
    ok, times = 0, []
    for text, intent in PHRASES:
        a, sr = voice.synth(text)
        t = time.monotonic()
        heard_text = full.transcribe(to16k(a, sr), beam=2)
        times.append(time.monotonic() - t)
        _, rest = split_wake(heard_text, DEFAULTS["wake_words"])
        cmd = parse(rest)
        got = cmd.intent if cmd else None
        ok += got == intent
        print(f"  turbo: {text!r} → {heard_text!r} → {got}")
    print(f"  turbo: команди {ok}/{len(PHRASES)}, средно {np.mean(times[1:]):.2f} s на фраза")
    assert ok >= len(PHRASES) - 2
