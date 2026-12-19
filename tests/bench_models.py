"""Сравнява малките модели: скорост, видео памет и отговори на български (ръчен преглед)."""

import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "bin" / "llama" / "llama-server.exe"
PROMPTS = [
    "Здравей! Коя си ти и какво можеш да правиш? Отговори с 2 изречения.",
    "Разкажи ми кратък виц за котки.",
    "Обясни с 3 изречения какво е черна дупка.",
    "Потребителят каза: 'а можеш ли да ми намериш рецепта за палачинки и да ми я прочетеш'. "
    "Върни САМО JSON с ключове action (search|open_site|read|chat) и query.",
]
SYSTEM = "Ти си Сора, весело аниме асистентче. Отговаряй кратко, на естествен български език."


def vram() -> int:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True).stdout.strip()
    return int(out.splitlines()[0]) if out else -1


def bench(model: str) -> None:
    base = vram()
    p = subprocess.Popen([str(SERVER), "-m", str(ROOT / "models" / "llm" / model), "--port", "8799",
                          "-ngl", "99", "-c", "4096", "--jinja", "--reasoning-budget", "0"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    t0 = time.time()
    try:
        for _ in range(240):
            try:
                if httpx.get("http://127.0.0.1:8799/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        print(f"\n===== {model}  load {time.time() - t0:.1f}s  VRAM +{vram() - base} MB")
        for q in PROMPTS:
            t = time.time()
            r = httpx.post("http://127.0.0.1:8799/v1/chat/completions", timeout=120, json={
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": q}],
                "max_tokens": 200, "temperature": 0.6, "chat_template_kwargs": {"enable_thinking": False}})
            d = r.json()
            txt = d["choices"][0]["message"]["content"].strip()
            toks = d.get("usage", {}).get("completion_tokens", 0)
            dt = time.time() - t
            print(f"--- [{dt:.1f}s, {toks / max(dt, 1e-3):.0f} tok/s] {q[:50]}\n{txt}")
    finally:
        p.terminate()
        p.wait(10)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for m in sys.argv[1:]:
        bench(m)
