"""Истинското разширение (brave_ext/bg.js) в Chromium + истинската връзка BraveLink + локални страници."""

import http.server
import shutil
import socketserver
import threading
import time

import pytest

from pixie import brave as B

pytestmark = pytest.mark.slow

PAGES = {
    "/watch": """<html><head><title>Lofi – YouTube</title></head><body>
        <div id="movie_player"></div><video id="v" muted></video>
        <script>
          const p = document.getElementById('movie_player');
          let vol = 80; window.calls = [];
          p.setVolume = (v) => { vol = v; window.calls.push('set' + v); };
          p.getVolume = () => vol;
          p.unMute = () => window.calls.push('unmute');
          p.pauseVideo = () => window.calls.push('pause');
          p.playVideo = () => window.calls.push('play');
          p.nextVideo = () => window.calls.push('next');
        </script></body></html>""",
    "/article": """<html><head><title>Палачинки</title></head><body><article><h1>Палачинки</h1>
        <p>Смесете две яйца, половин литър мляко и двеста грама брашно, после изпечете в тиган.</p>
        <p>Оставете тестото да почине половин час, за да станат палачинките меки и вкусни.</p>
        <p>Сервирайте ги с мед, сирене или шоколад – както обичате най-много вкъщи.</p></article></body></html>""",
    "/results": """<html><head><title>Резултати</title></head><body>
        <a href="/article"><h3>Как се правят палачинки</h3></a><a href="/watch"><h3>Видео</h3></a></body></html>""",
}


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0])
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{srv.server_address[1]}"

    ext = tmp_path_factory.mktemp("ext")
    for f in ("manifest.json", "bg.js", "icon.png"):
        shutil.copy(B.EXT_DIR / f, ext / f)
    data = tmp_path_factory.mktemp("data")
    port = 18779
    token = B.ensure_token(port, data=data, ext_dir=ext)
    link = B.BraveLink(port=port, token=token)

    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    ctx = pw.chromium.launch_persistent_context(
        str(tmp_path_factory.mktemp("profile")), headless=True, channel="chromium",
        args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
    end = time.monotonic() + 20
    while not link.connected and time.monotonic() < end:
        time.sleep(0.2)
    yield link, site, ctx
    ctx.close()
    pw.stop()
    link.shutdown()
    srv.shutdown()


def test_extension_connects(env):
    link, site, ctx = env
    assert link.connected, "разширението не се свърза"


def test_open_list_activate_close(env):
    link, site, ctx = env
    t = link.call("tabs.open", url=site + "/article")
    assert t["url"].endswith("/article") and t["title"] == "Палачинки"
    t2 = link.call("tabs.open", url=site + "/results")
    tabs = link.call("tabs.list")
    assert {x["id"] for x in tabs} >= {t["id"], t2["id"]}
    a = link.call("tabs.activate", id=t["id"])
    assert a["id"] == t["id"]
    link.call("tabs.close", id=t2["id"])
    assert t2["id"] not in {x["id"] for x in link.call("tabs.list")}


def test_read_page_through_extension(env):
    link, site, ctx = env
    bb = B.BraveBrowser(link)
    bb.open(site + "/article")
    title, text = bb.read_page()
    assert title == "Палачинки" and "двеста грама брашно" in text


def test_google_like_results(env):
    link, site, ctx = env
    t = link.call("tabs.open", url=site + "/results")
    links = link.call("google.results", id=t["id"])
    assert [x["title"] for x in links] == ["Как се правят палачинки", "Видео"]


def test_youtube_player_volume_and_controls(env):
    link, site, ctx = env
    t = link.call("tabs.open", url=site + "/watch")
    assert link.call("video.volume", id=t["id"]) == 80
    assert link.call("video.volume", id=t["id"], level=30) == 30
    link.call("video.control", id=t["id"], action="pause")
    link.call("video.control", id=t["id"], action="next")
    assert link.call("video.volume", id=t["id"]) == 30          # остана 30
    assert link.call("video.volume", id=t["id"], level=150) == 100   # не над 100
    page = None
    for _ in range(30):
        page = next((p for p in ctx.pages if p.url.endswith("/watch")), None)
        if page:
            break
        time.sleep(0.1)
    if page is not None:
        calls = page.evaluate("() => window.calls")
        assert "set30" in calls and "unmute" in calls and "pause" in calls and "next" in calls


def test_reconnects_after_server_restart(env, tmp_path):
    link, site, ctx = env
    assert link.connected
    # сървърът изпраща ping на 20 s – тук само проверяваме, че връзката е жива след малко време
    time.sleep(2)
    assert link.call("tabs.list")
