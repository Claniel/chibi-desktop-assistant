"""Истинският модел (Gemma 4 E4B през llama.cpp): пускане, разпределяне, разговор, спиране при тишина."""

import re
import time

import pytest

from pixie.llm import LLM, speakable, now_text
from datetime import datetime

CYR = re.compile(r"[а-яА-Я]")


def test_speakable_strips_emoji_markdown_think():
    t = speakable("<think>хм</think>**Здравей**! 😀 Ето:\n- първо\n- второ ✨ `код`")
    assert "😀" not in t and "*" not in t and "think" not in t and "`" not in t and "✨" not in t
    assert "Здравей" in t and "първо" in t


def test_now_text_bulgarian():
    d, tm = now_text(datetime(2026, 12, 16, 9, 5))
    assert d == "сряда, 16 декември 2026" and tm == "9:05"


@pytest.fixture(scope="module")
def llm():
    m = LLM("gemma-4-E4B-it-Q4_K_M.gguf", port=8766, idle_unload_s=600)
    yield m
    m.shutdown()


pytestmark_slow = pytest.mark.slow


@pytest.mark.slow
def test_starts_and_is_healthy(llm):
    t = time.monotonic()
    assert llm.ensure()
    assert llm.running
    print(f"  моделът тръгна за {time.monotonic() - t:.1f} s")


ROUTES = [
    ("намери ми как се прави баница", {"search"}),
    ("искам да гледам смешни котки в ютуб", {"youtube"}),
    ("разкажи ми виц", {"chat"}),
    ("как си днес", {"chat"}),
    ("отвори ми програмата за чат с приятели дискорд", {"open_app"}),
    ("сложи ми таймер за десет минути за макароните", {"timer"}),
    ("колко е 25 по 4", {"chat"}),
    ("прочети ми какво пише на страницата", {"read"}),
    ("дай ми кратко резюме на тази статия", {"summarize"}),
    ("отвори сайта на bbc", {"open_site", "search"}),
    ("искам звукът да е на 30", {"volume_set"}),
    ("напиши в чата добро утро на всички", {"type"}),
]


@pytest.mark.slow
@pytest.mark.parametrize("said,ok", ROUTES)
def test_route(llm, said, ok):
    r = llm.route(said)
    print(f"  {said!r} → {r}")
    assert r["action"] in ok


@pytest.mark.slow
def test_route_fields(llm):
    r = llm.route("сложи ми таймер за десет минути")
    assert r["action"] == "timer" and int(r.get("number", 0)) == 600
    r = llm.route("напиши в чата добро утро на всички")
    assert r["action"] == "type" and "добро утро" in r.get("query", "").lower()


@pytest.mark.slow
def test_chat_bulgarian_short_no_emoji(llm):
    t = time.monotonic()
    first = None
    parts = []
    for s in llm.chat_stream([{"role": "user", "content": "Здравей! Коя си ти?"}]):
        if first is None:
            first = time.monotonic() - t
        parts.append(s)
    answer = " ".join(parts)
    print(f"  първо изречение след {first:.2f} s: {answer}")
    assert CYR.search(answer)
    assert len(answer) < 600
    assert speakable(answer) == answer
    assert first < 5


@pytest.mark.slow
def test_chat_knows_date(llm):
    ans = llm.chat([{"role": "user", "content": "Коя година сме? Отговори само с числото."}])
    low = ans.lower()
    assert str(datetime.now().year) in ans or "двадесет и шест" in low or "две хиляди" in low, ans


@pytest.mark.slow
def test_summarize(llm):
    text = ("Палачинките са тънки питки от брашно, мляко и яйца. Пекат се на горещ тиган с малко олио. "
            "В България се ядат с мед, сирене, шоколад или сладко. Тестото трябва да почине половин час. ") * 3
    s = llm.summarize(text)
    print("  обобщение:", s)
    assert CYR.search(s) and 20 < len(s) < 700


@pytest.mark.slow
def test_idle_unload_frees_and_restarts():
    m = LLM("gemma-4-E4B-it-Q4_K_M.gguf", port=8767, idle_unload_s=1)
    try:
        assert m.ensure()
        deadline = time.monotonic() + 20
        while m.running and time.monotonic() < deadline:
            time.sleep(0.5)
        assert not m.running, "моделът не се спря при тишина"
        assert m.ensure() and m.starts == 2
    finally:
        m.shutdown()


@pytest.mark.slow
def test_respond_streams_action_then_sentences(llm):
    t = time.monotonic()
    ev = []
    for kind, p in llm.respond("как си днес"):
        ev.append((kind, p, time.monotonic() - t))
    assert ev[0][0] == "action" and ev[0][1]["action"] == "chat"
    says = [e for e in ev if e[0] == "say"]
    assert says and all(CYR.search(e[1]) and speakable(e[1]) == e[1] for e in says)
    assert ev[0][2] <= says[0][2]
    print(f"  действие след {ev[0][2]:.2f} s, първо изречение след {says[0][2]:.2f} s")


@pytest.mark.slow
def test_respond_non_chat_has_no_say_and_fields(llm):
    ev = list(llm.respond("сложи ми таймер за десет минути за макароните"))
    assert [k for k, _ in ev] == ["action"] and ev[0][1]["action"] == "timer" and int(ev[0][1]["number"]) == 600


@pytest.mark.slow
def test_respond_close_aborts_quickly(llm):
    g = llm.respond("разкажи ми дълъг виц")
    next(g)
    t = time.monotonic()
    g.close()
    assert time.monotonic() - t < 1.0
    assert list(llm.respond("стоп"))[0][1]["action"] in ("stop", "none")      # сървърът още работи


@pytest.mark.slow
def test_respond_router_cases_accuracy(llm):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from router_cases import CASES, score
    results = []
    for c in CASES:
        a = next(iter(llm.respond(c.said, c.context)), ("action", {"action": "none"}))[1]
        results.append((c, a))
    s = score(results)
    print(f"  точност на действието {s['action_acc']:.1%} (с полетата {s['full_acc']:.1%}) от {s['n']}; {s['confusion']}")
    assert s["action_acc"] >= 0.85
