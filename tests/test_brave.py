"""Връзката с Brave: ключ, отказ на чужди, заявки с фалшиво разширение, избор на таб, видео."""

import asyncio
import json
import threading
import time

import pytest

from pixie import brave as B


def test_ensure_token_writes_config(tmp_path):
    ext = tmp_path / "ext"
    ext.mkdir()
    tok = B.ensure_token(9999, data=tmp_path, ext_dir=ext)
    assert len(tok) >= 32
    js = (ext / "config.js").read_text(encoding="utf-8")
    assert tok in js and "9999" in js
    assert B.ensure_token(9999, data=tmp_path, ext_dir=ext) == tok      # същият ключ втори път


class FakeExtension:
    """Като bg.js: свързва се с ключа и отговаря на командите с подготвени данни."""

    def __init__(self, port, token, origin="chrome-extension://abcdefghijklmnop", answers=None):
        self.port, self.token, self.origin = port, token, origin
        self.answers = answers or {}
        self.got = []
        self.status = None
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main())

    async def _main(self):
        from websockets.asyncio.client import connect
        try:
            async with connect(f"ws://127.0.0.1:{self.port}/brave?token={self.token}",
                               additional_headers={"Origin": self.origin}) as ws:
                self.status = "open"
                self.ready.set()
                async for raw in ws:
                    m = json.loads(raw)
                    self.got.append(m)
                    ans = self.answers.get(m["cmd"])
                    if callable(ans):
                        ans = ans(m.get("args") or {})
                    if isinstance(ans, Exception):
                        await ws.send(json.dumps({"id": m["id"], "ok": False, "error": str(ans)}))
                    else:
                        await ws.send(json.dumps({"id": m["id"], "ok": True, "result": ans}))
        except Exception as exc:
            self.status = f"refused: {type(exc).__name__}"
            self.ready.set()


def wait_connected(link, t=5):
    end = time.monotonic() + t
    while not link.connected and time.monotonic() < end:
        time.sleep(0.05)
    return link.connected


@pytest.fixture
def link():
    l = B.BraveLink(port=18777, token="t" * 40)
    yield l
    l.shutdown()
    time.sleep(0.2)


TABS = [
    {"id": 1, "index": 0, "windowId": 7, "title": "Lofi music – YouTube", "url": "https://www.youtube.com/watch?v=x",
     "active": False, "audible": True},
    {"id": 2, "index": 1, "windowId": 7, "title": "GitHub – Alex", "url": "https://github.com/Alex",
     "active": True, "audible": False},
    {"id": 3, "index": 2, "windowId": 7, "title": "Gmail – Входяща поща", "url": "https://mail.google.com/mail/u/0",
     "active": False, "audible": False},
    {"id": 4, "index": 0, "windowId": 9, "title": "Discord", "url": "https://discord.com/app", "active": True,
     "audible": False},
]


def test_wrong_token_refused(link):
    ext = FakeExtension(18777, "грешен")
    ext.ready.wait(5)
    assert ext.status.startswith("refused") and not link.connected


def test_wrong_origin_refused(link):
    ext = FakeExtension(18777, "t" * 40, origin="https://evil.example")
    ext.ready.wait(5)
    assert ext.status.startswith("refused") and not link.connected


def test_call_roundtrip_and_errors(link):
    ext = FakeExtension(18777, "t" * 40, answers={"tabs.list": TABS, "tabs.close": RuntimeError("няма такъв таб")})
    assert wait_connected(link)
    assert link.call("tabs.list") == TABS
    with pytest.raises(RuntimeError, match="няма такъв таб"):
        link.call("tabs.close", id=99)
    assert ext.got[0]["cmd"] == "tabs.list"


def test_call_when_not_connected_raises(link):
    with pytest.raises(ConnectionError):
        link.call("tabs.list")


@pytest.mark.parametrize("q,tab_id", [
    ("ютуб", 1), ("youtube", 1), ("гитхъб", 2), ("github", 2), ("пощата", 3), ("имейла", 3), ("gmail", 3),
    ("дискорд", 4), (1, 1), (2, 2), (3, 3), (-1, 3), (9, None), ("фейсбук", None), ("", None),
])
def test_pick_tab(q, tab_id):
    # активният таб е в прозорец 9 → номерата се броят там; затова за номерата правим прозорец 7 активен
    tabs = [dict(t) for t in TABS]
    if isinstance(q, int):
        for t in tabs:
            t["active"] = t["id"] == 2
    t = B.pick_tab(tabs, q)
    assert (t["id"] if t else None) == tab_id


def test_youtube_tab_prefers_audible():
    tabs = [dict(TABS[0], audible=False), dict(TABS[1]), dict(TABS[0], id=5, audible=True)]
    assert B.youtube_tab(tabs)["id"] == 5
    assert B.youtube_tab([TABS[1]]) is None


class FakeLink:
    def __init__(self, tabs):
        self.tabs = tabs
        self.calls = []
        self.vol = 70
        self.connected = True

    def call(self, cmd, timeout=20, **args):
        self.calls.append((cmd, args))
        if cmd == "tabs.list":
            return self.tabs
        if cmd == "video.volume":
            if args.get("level") is not None:
                self.vol = args["level"]
            return self.vol
        if cmd == "tabs.open":
            return {"id": 50, "url": args["url"]}
        if cmd == "google.results":
            return [{"href": "https://a.bg/1", "title": "Първи"}, {"href": "https://www.google.com/x", "title": "G"}]
        if cmd == "page.html":
            return {"title": "Статия", "url": "https://a.bg/1",
                    "html": "<html><body><article><p>" + "Много интересен текст за четене. " * 20 + "</p></article></body></html>"}
        return True


def test_brave_browser_volume_and_tabs():
    bb = B.BraveBrowser(FakeLink(TABS))
    v, t = bb.video_volume(level=30)
    assert v == 30 and t["id"] == 1
    v, _ = bb.video_volume(delta=-15)
    assert v == 15
    v, _ = bb.video_volume(delta=-50)
    assert v == 0                                  # не пада под 0
    assert bb.go_tab("гитхъб")["id"] == 2
    assert ("tabs.activate", {"id": 2}) in bb.link.calls


def test_brave_browser_open_existing_site_switches_tab():
    bb = B.BraveBrowser(FakeLink(TABS))
    bb.open("https://www.youtube.com")
    assert ("tabs.activate", {"id": 1}) in bb.link.calls
    bb.open("https://www.reddit.com")
    assert any(c[0] == "tabs.open" for c in bb.link.calls)


def test_brave_browser_search_and_read():
    bb = B.BraveBrowser(FakeLink(TABS))
    res = bb.search("палачинки")
    assert res == [{"title": "Първи", "url": "https://a.bg/1"}]
    assert bb.open_result(1)["url"] == "https://a.bg/1"
    title, text = bb.read_page()
    assert title == "Статия" and "интересен текст" in text


def test_brave_browser_no_youtube():
    bb = B.BraveBrowser(FakeLink([TABS[1]]))
    assert bb.video_volume(level=20) == (None, None)
    assert bb.video("pause") is None
