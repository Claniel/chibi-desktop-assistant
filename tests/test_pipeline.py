"""Цялата верига с истински модели: глас (Piper) → 30 ms кадри → webrtcvad → Whisper → име → команда → действие."""

import numpy as np
import pytest
import webrtcvad

from pixie.assistant import Assistant
from pixie.config import DEFAULTS
from pixie.listen import FRAME, RATE, Segmenter
from pixie.speak import BgmttsEngine
from pixie.stt import Whisper

from test_assistant import FakeApps, FakeBrowser, FakeLLM, FakePC, FakeSpeaker, FakeUI
from test_stt_roundtrip import to16k

pytestmark = pytest.mark.slow


@pytest.fixture(scope="module")
def voice():
    return BgmttsEngine("woman3")   # истински български изговор (Piper „Dimitar“ казва „Буанк“)


@pytest.fixture(scope="module")
def whisper():
    return Whisper("large-v3-turbo", "auto", 6, "bg")


def phrases_from(audio16k: np.ndarray) -> list[np.ndarray]:
    vad = webrtcvad.Vad(2)
    seg = Segmenter(lambda f: vad.is_speech(f, RATE))
    pcm = (np.clip(audio16k, -1, 1) * 32767).astype(np.int16)
    pcm = np.concatenate([pcm, np.zeros(RATE, dtype=np.int16)])
    out = []
    for i in range(0, len(pcm) - FRAME, FRAME):
        r = seg.push(pcm[i:i + FRAME].tobytes())
        if r is not None:
            out.append(r)
    return out


def assistant(whisper):
    sp = FakeSpeaker()
    a = Assistant(dict(DEFAULTS), sp, whisper, whisper, FakeLLM(), FakeBrowser(), FakeApps(), FakePC(), FakeUI())
    return a, sp


def speak_into(a, voice, text):
    audio, sr = voice.synth(text)
    got = phrases_from(to16k(audio, sr))
    assert len(got) >= 1, "VAD не намери говор"
    for p in got:
        a.on_phrase(p)
    a.q.join()


def test_time_by_voice(voice, whisper):
    a, sp = assistant(whisper)
    speak_into(a, voice, "Сора, колко е часът?")
    assert any("Часът е" in s for s in sp.said), sp.said


def test_search_by_voice(voice, whisper):
    a, sp = assistant(whisper)
    speak_into(a, voice, "Сора, потърси рецепта за мусака.")
    calls = [c for c in a.browser.calls if c[0] == "search"]
    assert calls and "мусака" in calls[0][1], a.browser.calls


def test_not_addressed_by_voice(voice, whisper):
    a, sp = assistant(whisper)
    speak_into(a, voice, "Утре ще ходим на кино с приятели.")
    assert sp.said == [] and a.browser.calls == []


def test_name_then_command_by_voice(voice, whisper):
    a, sp = assistant(whisper)
    speak_into(a, voice, "Сора.")
    assert sp.said == [] and a._awake()
    speak_into(a, voice, "Отвори Ютуб.")
    assert ("open", "https://www.youtube.com") in a.browser.calls
