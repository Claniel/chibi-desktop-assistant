"""Измерва говоренето при сила 0 (цифрова тишина): време от say() до първия обратен извик на звуковата карта
и закъснението на stop(). Пише data/bench/tts.json. Пускане: python tests/bench_tts.py [етикет]
Към „CABLE Input“ не се праща нищо (to_mic не се ползва)."""
from __future__ import annotations

import json
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sounddevice as sd  # noqa: E402

from pixie import speak  # noqa: E402
from pixie.config import load  # noqa: E402

T_FIRST: list[float] = []
ENGINE = sys.argv[2] if len(sys.argv) > 2 else ""      # напр. bgmtts2
USE_CB = False     # true, когато Speaker има on_first_audio (тогава времето идва от него)
_real = sd.OutputStream


class Probe(_real):
    """Същият OutputStream, но записва кога е дошъл първият обратен извик."""

    def __init__(self, *a, callback=None, **kw):
        def cb(outdata, frames, t, status):
            if not T_FIRST and not USE_CB:
                T_FIRST.append(time.monotonic())
            callback(outdata, frames, t, status)
        super().__init__(*a, callback=cb, **kw)


def run(label: str, n: int = 5) -> dict:
    sd.OutputStream = Probe
    cfg = load()
    eng = speak.make_engine(cfg if not ENGINE else {**cfg, "tts_engine": ENGINE})
    sp = speak.Speaker(eng, volume=0.0, mic_monitor=False)
    global USE_CB
    if hasattr(sp, "on_first_audio"):
        USE_CB = True
        sp.on_first_audio = lambda ts: T_FIRST.append(ts)
    sp.wait(1)
    eng.synth("Добре.")                                # загряване на модела
    cases = {"cached_short": "Добре.", "six_words": "Отварям ти ютуб и пускам любимата ти песен.",
             "long": "Така, нека видя какво има по темата, защото първо трябва да събера информацията, "
                     "после ще ти кажа накратко най-важното, без излишни приказки и без да се бавя."}
    out: dict = {"label": label, "runs": n, "engine": type(eng).__name__}
    for name, text in cases.items():
        times = []
        for _ in range(n):
            T_FIRST.clear()
            if name != "cached_short" and hasattr(sp, "_cache"):
                sp._cache.clear()                       # синтезът да е истински, не от кеша
            if name == "cached_short" and hasattr(sp, "prepare"):
                sp.prepare(text)
                time.sleep(1.5)
            t0 = time.monotonic()
            sp.say(text)
            end = time.monotonic() + 8
            while not T_FIRST and time.monotonic() < end:
                time.sleep(0.002)
            times.append((T_FIRST[0] - t0) * 1000 if T_FIRST else float("nan"))
            sp.stop()
            sp.wait(2)
            time.sleep(0.3)
        out[name + "_ms"] = round(statistics.median(times), 1)
        out[name + "_all"] = [round(x, 1) for x in times]
    stops = []
    for _ in range(n):
        T_FIRST.clear()
        sp.say(cases["long"])
        end = time.monotonic() + 8
        while not T_FIRST and time.monotonic() < end:
            time.sleep(0.002)
        time.sleep(0.2)
        t0 = time.monotonic()
        sp.stop()
        while sp.speaking and time.monotonic() - t0 < 3:
            time.sleep(0.001)
        stops.append((time.monotonic() - t0) * 1000)
        time.sleep(0.3)
    out["stop_ms"] = round(statistics.median(stops), 1)
    out["stop_all"] = [round(x, 1) for x in stops]
    sd.OutputStream = _real
    return out


if __name__ == "__main__":
    label = sys.argv[1] if len(sys.argv) > 1 else "run"
    res = run(label)
    d = ROOT / "data" / "bench"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "tts.json"
    try:
        allr = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        allr = {}
    allr[label] = res
    f.write_text(json.dumps(allr, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
