"""Браузърът с истински Chrome (скрит) и локален тестов сайт – без интернет."""

import http.server
import os
import socketserver
import threading
from pathlib import Path

import pytest

from pixie.browser import Browser, extract_article, google_results_from_links, is_blocked_url

PAGES = {
    "/results": """<html><head><title>резултати</title></head><body>
        <a href="https://www.google.com/preferences"><h3>Настройки на Google</h3></a>
        <div><a href="/article"><h3>Как се правят палачинки</h3></a></div>
        <div><a href="/second"><h3>Втора статия за палачинки</h3></a></div>
        <div><a href="/article#x"><h3>Как се правят палачинки (дубликат)</h3></a></div>
        <a href="/nolink">без заглавие</a>
        <input name="q" id="q"></body></html>""",
    "/article": """<html><head><title>Палачинки – рецепта</title></head><body>
        <nav>Начало | Рецепти | Контакти</nav>
        <article><h1>Палачинки</h1>
        <p>Палачинките са едно от най-обичаните сладки изкушения в България. Правят се бързо и лесно.</p>
        <p>Смесете две яйца, половин литър прясно мляко и двеста грама брашно. Добавете щипка сол.</p>
        <p>Оставете тестото да почине около половин час, за да станат палачинките по-меки и еластични.</p>
        <p>Изпечете ги в добре загрят тиган с малко олио и ги сервирайте с мед, сирене или шоколад.</p>
        </article><footer>© 2026 Рецепти ООД. Всички права запазени.</footer>
        <div style="height:4000px"></div><p id="end">край</p></body></html>""",
    "/second": "<html><head><title>Втора</title></head><body><p>Втора страница.</p></body></html>",
    "/empty": "<html><head><title>Празна</title></head><body><img src='x.png'></body></html>",
}


class Handler(http.server.BaseHTTPRequestHandler):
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
def site():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture(scope="module")
def br(tmp_path_factory):
    b = Browser("chrome", profile=tmp_path_factory.mktemp("profile"), headless=True)
    yield b
    b.shutdown()


def test_results_filter():
    links = [
        {"href": "https://www.google.com/search?q=x", "title": "Google"},
        {"href": "https://a.bg/1", "title": "  А   резултат "},
        {"href": "https://a.bg/1#frag", "title": "дубликат"},
        {"href": "javascript:void(0)", "title": "js"},
        {"href": "https://b.bg/2", "title": ""},
        {"href": "https://webcache.googleusercontent.com/x", "title": "кеш"},
        {"href": "https://c.bg/3", "title": "В"},
    ]
    assert google_results_from_links(links) == [{"title": "А резултат", "url": "https://a.bg/1"},
                                                {"title": "В", "url": "https://c.bg/3"}]


def test_blocked_url():
    assert is_blocked_url("https://www.google.com/sorry/index?continue=x")
    assert not is_blocked_url("https://www.google.com/search?q=sorry")


def test_extract_article_drops_menus():
    text = extract_article(PAGES["/article"])
    assert "Смесете две яйца" in text and "Контакти" not in text


@pytest.mark.slow
def test_open_and_collect_results(br, site):
    br.open(site + "/results")
    page = br.page
    br.results = br._run(br._collect_results(page))
    titles = [r["title"] for r in br.results]
    assert titles == ["Как се правят палачинки", "Втора статия за палачинки"]


@pytest.mark.slow
def test_open_result_and_read(br, site):
    br.open(site + "/results")
    br.results = br._run(br._collect_results(br.page))
    item = br.open_result(1)
    assert item["title"] == "Как се правят палачинки"
    title, text = br.read_page()
    assert title == "Палачинки – рецепта"
    assert "двеста грама брашно" in text and "Всички права" not in text


@pytest.mark.slow
def test_open_last_and_bad_index(br, site):
    br.results = [{"title": "a", "url": site + "/article"}, {"title": "b", "url": site + "/second"}]
    assert br.open_result(-1)["title"] == "b"
    assert br.open_result(5) is None
    assert br.open_result(0) is None


@pytest.mark.slow
def test_read_empty_page_falls_back(br, site):
    br.open(site + "/empty")
    title, text = br.read_page()
    assert title == "Празна" and len(text) < 80


@pytest.mark.slow
def test_scroll_back_forward_reload(br, site):
    br.open(site + "/article")
    br.scroll("down")
    y = br._run(br.page.evaluate("() => window.scrollY"))
    assert y > 0
    br.scroll("bottom")
    assert br._run(br.page.evaluate("() => window.scrollY")) > y
    br.scroll("top")
    br.open(site + "/second")
    br.back()
    assert br.current_url().endswith("/article")
    br.forward()
    assert br.current_url().endswith("/second")
    br.reload()
    assert br.current_url().endswith("/second")


@pytest.mark.slow
def test_tabs_and_reopen_after_close(br, site):
    br.open(site + "/second")
    br.close()
    assert not br.is_open
    br.open(site + "/article")             # отваря се наново
    assert br.is_open and br.current_url().endswith("/article")


@pytest.mark.slow
def test_typing_into_page(br, site):
    br.open(site + "/results")
    br._run(br.page.focus("#q"))
    br.press("a")
    val = br._run(br.page.input_value("#q"))
    assert val == "a"


