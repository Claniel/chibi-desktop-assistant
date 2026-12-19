"""Мерене на мозъка (истинският модел, горещ): време до действието, до първото изречение, общо – за LLM.respond.

  python tests/bench_llm.py                          # respond върху ~12 изречения → data/bench/llm.json
  python tests/bench_llm.py --engine vulkan|cuda     # зареждане, TTFT и tok/s на 5 топли заявки → data/bench/llm_engine.json
        [--priority below|normal] [--port 8781]

Пуска свой llama-server на порт 8781–8789 и го спира накрая. Преди това гледай свободната видео памет."""

from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from pixie.llm import LLM, persona  # noqa: E402
from router_cases import CASES  # noqa: E402

MODEL = "gemma-4-E4B-it-Q4_K_M.gguf"
OUT = ROOT / "data" / "bench"


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(st.median(xs), 3) if xs else None


def pick(n=12):
    """Равномерна извадка от router_cases (без повторения на действие повече от два пъти)."""
    out, seen = [], {}
    for c in CASES:
        a = sorted(c.ok)[0]
        if seen.get(a, 0) >= (5 if a == "chat" else 2) or c.kind == "garbage":
            continue
        seen[a] = seen.get(a, 0) + 1
        out.append(c)
    chats = [c for c in out if "chat" in c.ok][:4]
    rest = [c for c in out if c not in chats]
    step = max(len(rest) // (n - len(chats)), 1)
    return chats + rest[::step][:n - len(chats)]


def bench_respond(llm: LLM) -> dict:
    cases = pick()
    llm.ensure()
    for _ in range(2):                                      # загряване (кеш, графики)
        list(llm.respond("как си днес"))
    rows = []
    for c in cases:
        t0 = time.monotonic()
        ta = ts = None
        action = None
        nsay = 0
        for kind, p in llm.respond(c.said, c.context):
            now = time.monotonic() - t0
            if kind == "action" and ta is None:
                ta, action = now, p["action"]
            elif kind == "say":
                nsay += 1
                if ts is None:
                    ts = now
        total = time.monotonic() - t0
        rows.append({"said": c.said, "action": action, "ok": action in c.ok, "t_action": round(ta or 0, 3),
                     "t_first_sentence": None if ts is None else round(ts, 3), "total": round(total, 3), "says": nsay,
                     "cache_n": llm.last_timings.get("cache_n"), "prompt_n": llm.last_timings.get("prompt_n")})
        print(f"{c.said[:42]:44} {str(action):12} act {ta or 0:.3f}  sent1 {ts if ts is None else round(ts, 3)}  tot {total:.3f}")
    chat = [r for r in rows if r["action"] == "chat"]
    res = {"rows": rows, "median_t_action": med([r["t_action"] for r in rows]),
           "median_t_first_sentence": med([r["t_first_sentence"] for r in chat]),
           "median_total": med([r["total"] for r in rows]), "server": Path(llm.server).parent.name}
    print({k: v for k, v in res.items() if k != "rows"})
    return res


def bench_engine(llm: LLM) -> dict:
    t = time.monotonic()
    ok = llm.ensure(120)
    load = time.monotonic() - t
    if not ok:
        return {"ok": False}
    msgs = [{"role": "system", "content": persona("pixie")}, {"role": "user", "content": "Разкажи ми за морето в три изречения."}]
    ttft, tps, pps = [], [], []
    for i in range(6):                                      # първата е загряване
        t0 = time.monotonic()
        first = None
        for _ in llm._deltas({"messages": msgs, "max_tokens": 80, "temperature": 0.0}):
            if first is None:
                first = time.monotonic() - t0
        if i:
            ttft.append(first)
            tm = llm.last_timings
            tps.append(tm.get("predicted_per_second"))
            pps.append(tm.get("prompt_per_second"))
    return {"ok": True, "server": Path(llm.server).parent.name, "load_s": round(load, 2), "ttft_median": med(ttft),
            "ttft_all": [round(x, 3) for x in ttft], "tok_s_median": med(tps), "prompt_tok_s_median": med(pps)}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["vulkan", "cuda"])
    ap.add_argument("--priority", choices=["below", "normal"], default="below")
    ap.add_argument("--port", type=int, default=8781)
    a = ap.parse_args()
    if a.priority == "normal":
        LLM.PRIORITY = 0x00000020
    llm = LLM(MODEL, port=a.port, idle_unload_s=3600, server_kind=a.engine)
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        if a.engine:
            res = bench_engine(llm)
            res["priority"] = a.priority
            print(res)
            f = OUT / "llm_engine.json"
            allr = json.loads(f.read_text("utf-8")) if f.exists() else []
            allr.append(res)
            f.write_text(json.dumps(allr, ensure_ascii=False, indent=1), "utf-8")
        else:
            res = bench_respond(llm)
            (OUT / "llm.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
    finally:
        llm.shutdown()


if __name__ == "__main__":
    main()
