"""Измерва колко бързо реагира Сора: от края на изречението до действието / първата дума.

  .venv\\Scripts\\python tests\\bench_latency.py [--runs 1] [--real-llm]

Изреченията се правят с гласовете на bgmtts3 (без звук), подават се с реална скорост през същия път като
микрофона (Listener.feed), разпознават се с истинския Whisper на видеокартата. Всичко друго е фалшиво –
нищо не се натиска, отваря или изговаря."""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

# (изречение, очаквано намерение, категория)
CASES = [
    ("Сора, пауза.", "media_pause", "instant"),
    ("Сора, надолу.", "scroll", "instant"),
    ("Сора, спри звука.", "mute", "instant"),
    ("Сора, следваща песен.", "media_next", "instant"),
    ("Сора, назад.", "back", "instant"),
    ("Сора, колко е часът?", "time", "spoken"),
    ("Сора, усили звука.", "volume_up", "spoken"),
    ("Сора, звука на трийсет.", "volume_set", "spoken"),
    ("Сора, отвори Ютуб.", "open_site", "spoken"),
    ("Колко е часът, Сора?", "time", "spoken"),
    ("Сора, потърси рецепта за палачинки.", "search", "free"),
    ("Сора, как си днес?", "chat", "chat"),
    ("Сора, разкажи ми нещо за облаците.", "chat", "chat"),
]
NOT_FOR_HER = ["Утре ще ходим на кино с приятели.", "Днес времето е много хубаво навън."]


def to16k(audio: np.ndarray, sr: int) -> np.ndarray:
    n = int(len(audio) * 16000 / sr)
    out = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio)
    return (np.clip(out, -1, 1) * 32767 * 0.8).astype(np.int16)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--real-llm", action="store_true")
    ap.add_argument("--voices", default="woman1,woman3,man1")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    from test_assistant import FakeApps, FakeBrowser, FakeLLM, FakePC, FakeSpeaker, FakeUI

    from pixie import config
    from pixie.assistant import Assistant
    from pixie.listen import FRAME, Listener
    from pixie.speak import BgmttsEngine
    from pixie.stt import Whisper

    cfg = dict(config.DEFAULTS)
    stt = Whisper(cfg["stt_model"], cfg["stt_device"], cfg["stt_threads"] + 2, cfg["language"])
    stt.transcribe(np.zeros(16000, dtype=np.float32), check=False)
    print("Whisper на", stt.device)

    class Sp(FakeSpeaker):
        def __init__(self):
            super().__init__()
            self.t_say: list[float] = []

        def say(self, text, to_mic=False):
            self.t_say.append(time.monotonic())
            super().say(text, to_mic)

    llm = None
    if args.real_llm:
        from pixie.llm import LLM
        llm = LLM(cfg["llm_model"], 8773, cfg["llm_ctx"], cfg["llm_gpu_layers"], 600)
        llm.ensure()
        llm.route("здравей")
    sp = Sp()
    a = Assistant(cfg, sp, stt, stt, llm or FakeLLM(answer="Добре съм, благодаря."), FakeBrowser(), FakeApps(),
                  FakePC(), FakeUI())
    a.fast = True
    lis = Listener(a.on_phrase, None, cfg.get("vad_level", 3), on_event=a.on_listen_event,
                   min_ms=a.min_voiced_ms, end_silence_ms=int(cfg.get("end_silence_ms", 600)),
                   quiet_db=float(cfg.get("quiet_db", -35)))
    lis.start(mic=False)

    voices = [BgmttsEngine(v, 1.0) for v in args.voices.split(",")]
    clips = []
    for text, intent, cat in CASES:
        for eng in voices:
            au, sr = eng.synth(text)
            clips.append((text, intent, cat, eng.voice, to16k(au, sr)))
    for text in NOT_FOR_HER:
        au, sr = voices[0].synth(text)
        clips.append((text, None, "ignore", voices[0].voice, to16k(au, sr)))

    silence = np.zeros(FRAME, dtype=np.int16).tobytes()

    def play(pcm: np.ndarray) -> float:
        """Подава клипа с реална скорост; връща кога е подаден краят на говора."""
        frames = [pcm[i:i + FRAME].tobytes() for i in range(0, len(pcm) - FRAME + 1, FRAME)]
        seq = [silence] * 13 + frames + [silence] * 60
        # краят на ГОВОРА (клиповете от синтезатора завършват с ~0,75 s тишина) – последният кадър със звук
        loud = [i for i, f in enumerate(frames) if np.abs(np.frombuffer(f, dtype=np.int16)).max() > 650]
        last = loud[-1] if loud else len(frames) - 1
        t0 = time.monotonic()
        t_end = 0.0
        for i, f in enumerate(seq):
            due = t0 + (i + 1) * 0.03
            d = due - time.monotonic()
            if d > 0:
                time.sleep(d)
            lis.feed(f, time.monotonic())
            if i == 13 + last:
                t_end = time.monotonic()
        return t_end

    rows = []
    wrong = 0
    for run in range(args.runs):
        for text, intent, cat, voice, pcm in clips:
            n_lat, n_say = len(a.latency), len(sp.t_say)
            n_handled = len(a.handled)
            a.awake_until = 0.0
            a.history.clear()
            t_end = play(pcm)
            lis.drain(5)
            a.q.join()
            new = list(a.latency)[n_lat:]
            got = [c.intent for c in a.handled[n_handled:]]
            says = sp.t_say[n_say:]
            if intent is None:
                if got:
                    wrong += 1
                    print(f"  ГРЕШКА: {text!r} не е към нея, а изпълни {got}")
                continue
            ok = bool(got) and got[0] == intent
            if not ok:
                wrong += 1
            u = new[0] if new else {}
            t_act = u.get("t_action") or 0.0
            row = {"text": text, "voice": voice, "cat": cat, "want": intent, "got": got, "ok": ok,
                   "how": u.get("how", ""),
                   "action_ms": round((t_act - t_end) * 1000) if t_act else None,
                   "action_vad_ms": round((t_act - u["t_end"]) * 1000) if t_act and u.get("t_end") else None,
                   "say_ms": round((says[0] - t_end) * 1000) if says else None,
                   "wake_early": bool(u.get("t_wake") and u["t_wake"] < t_end)}
            rows.append(row)
            print(f"  {'✓' if ok else '✗'} {cat:8s} {voice:7s} действие {str(row['action_ms']):>5} ms  "
                  f"глас {str(row['say_ms']):>5} ms  [{row['how']}] {text}  → {got}")

    def stats(vals):
        vals = sorted(v for v in vals if v is not None)
        if not vals:
            return None
        return {"n": len(vals), "p50": round(statistics.median(vals)),
                "p95": vals[min(len(vals) - 1, int(len(vals) * 0.95))], "max": vals[-1]}

    out = {"wrong": wrong, "total": len(rows), "by_cat": {}}
    print("\nОбобщение (ms след края на изречението):")
    for cat in ("instant", "spoken", "free", "chat"):
        r = [x for x in rows if x["cat"] == cat and x["ok"]]
        out["by_cat"][cat] = {"action": stats(x["action_ms"] for x in r), "say": stats(x["say_ms"] for x in r),
                              "action_vad": stats(x["action_vad_ms"] for x in r)}
        print(f"  {cat:8s} действие {out['by_cat'][cat]['action']}  първа дума {out['by_cat'][cat]['say']}")
    out["wake_early"] = sum(x["wake_early"] for x in rows)
    print(f"  името хванато още докато се говори: {out['wake_early']}/{len(rows)};  грешни: {wrong}")
    (ROOT / "data" / "bench").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "bench" / "latency.json").write_text(
        json.dumps({"summary": out, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    lis.stop()
    a.shutdown()
    if llm is not None:
        llm.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
