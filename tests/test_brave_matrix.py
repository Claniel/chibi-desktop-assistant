"""Матрица за връзката с Brave: pixie/brave.py, чистите части на pixie/browser.py и разширението в brave_ext/.

Всичко е офлайн и без истински браузър:
- BraveBrowser се тества с фалшива връзка (FakeBrave), която се държи като bg.js, но в паметта;
- BraveLink – с фалшиво разширение през локален WebSocket (портове 18801–18830);
- bg.js се изпълнява в изолиран vm на node-а, който идва с Playwright, с фалшиви chrome.* и WebSocket.

Случаите с xfail(strict=True, reason="BUG: …") са истински грешки в продукта – не ги махай, оправи кода."""

import ast
import asyncio
import inspect
import itertools
import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from hypothesis.configuration import set_hypothesis_home_dir

from pixie import brave as B
from pixie import browser as W
from pixie.config import DATA, DEFAULTS

ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "brave_ext"

set_hypothesis_home_dir(DATA / "hypothesis")       # кешът му отива при тестовите данни, не в корена на проекта
# без база с примери и без случайност: всеки път едни и същи примери
HYP = settings(max_examples=120, deadline=None, derandomize=True, database=None)


def tab(id, title, url, index=None, win=1, active=False, audible=False):
    """Таб във вида, в който го праща разширението (short() в bg.js)."""
    return {"id": id, "index": id - 1 if index is None else index, "windowId": win, "title": title, "url": url,
            "active": active, "audible": audible, "muted": False}


def tid(t):
    return t["id"] if t else None


def wait_until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return bool(cond())


# ======================================================================= pick_tab

# едно обикновено „бюро“: един прозорец, седем таба, гледаме резултатите от Гугъл (таб 4), Ютуб свири (таб 1)
DESK = [
    tab(1, "Lofi hip hop radio – beats to relax/study to - YouTube", "https://www.youtube.com/watch?v=jfKfPfyJRdk",
        audible=True),
    tab(2, "octocat/hello-world: My first repository", "https://github.com/octocat/hello-world"),
    tab(3, "Входящи (3) – Gmail", "https://mail.google.com/mail/u/0/#inbox"),
    tab(4, "палачинки рецепта – Търсене в Google",
        "https://www.google.com/search?q=%D0%BF%D0%B0%D0%BB%D0%B0%D1%87%D0%B8%D0%BD%D0%BA%D0%B8", active=True),
    tab(5, "Discord | #general | Приятели", "https://discord.com/channels/1/2"),
    tab(6, "България – Уикипедия", "https://bg.wikipedia.org/wiki/%D0%91%D1%8A%D0%BB%D0%B3%D0%B0%D1%80%D0%B8%D1%8F"),
    tab(7, "Нов раздел", "brave://newtab/"),
]


@pytest.mark.parametrize("query,tab_id", [
    # името на сайта, както го казваме (кирилица) и както се пише (латиница)
    ("ютуб", 1), ("youtube", 1), ("ютюб", 1), ("тубата", 1), ("you tube", 1), ("Ютуб.", 1), ("ЮТУБ", 1),
    ("гитхъб", 2), ("github", 2), ("гитхаб", 2), ("гит хъб", 2),
    ("пощата", 3), ("пощата ми", 3), ("имейла", 3), ("мейла", 3), ("gmail", 3), ("джимейл", 3),
    ("гугъл", 4), ("google", 4),
    ("дискорд", 5), ("discord", 5),
    ("уикипедия", 6), ("уики", 6), ("wikipedia", 6),
])
def test_pick_tab_site_alias(query, tab_id):
    assert tid(B.pick_tab(DESK, query)) == tab_id


@pytest.mark.parametrize("query,tab_id", [
    ("lofi", 1),                # дума от заглавието
    ("лофи", 1),                # същата дума, но чута на кирилица
    ("beats to relax", 1),      # няколко думи подред
    ("hello-world", 2),
    ("octocat", 2),
    ("входящи", 3),
    ("палачинки", 4),
    ("търсене", 4),
    ("general", 5),
    ("приятели", 5),
    ("българия", 6),            # заглавието е с главна буква
    ("нов раздел", 7),
])
def test_pick_tab_title_substring(query, tab_id):
    assert tid(B.pick_tab(DESK, query)) == tab_id


@pytest.mark.parametrize("query,tab_id", [
    ("github.com", 2),
    ("mail.google.com", 3),
    ("discord.com", 5),
    ("wikipedia.org", 6),          # без поддомейна bg.
    ("youtube.com", 1),
    ("github точка com", 2),       # адрес, издиктуван с думи
    ("newtab", 7),                 # част от адреса на вътрешна страница
])
def test_pick_tab_host_fragment(query, tab_id):
    assert tid(B.pick_tab(DESK, query)) == tab_id


@pytest.mark.parametrize("n,tab_id", [(1, 1), (2, 2), (4, 4), (7, 7), (-1, 7), (8, None), (99, None), (0, None),
                                      (-2, None)])
def test_pick_tab_number_in_active_window(n, tab_id):
    assert tid(B.pick_tab(DESK, n)) == tab_id


# два прозореца; активният таб (22) е във втория
TWO_WINDOWS = [
    tab(11, "A", "https://a.example/", index=0, win=1),
    tab(12, "B", "https://b.example/", index=1, win=1),
    tab(13, "C", "https://c.example/", index=2, win=1),
    tab(21, "D", "https://d.example/", index=0, win=2),
    tab(22, "E", "https://e.example/", index=1, win=2, active=True),
]


@pytest.mark.parametrize("n,tab_id", [(1, 21), (2, 22), (-1, 22), (3, None)])
def test_pick_tab_number_counts_only_the_window_of_the_active_tab(n, tab_id):
    assert tid(B.pick_tab(TWO_WINDOWS, n)) == tab_id


@pytest.mark.parametrize("n,tab_id", [(1, 21), (2, 22), (-1, 22), (3, None)])
def test_pick_tab_number_with_interleaved_windows(n, tab_id):
    """Редът в списъка не е по прозорци – пак броим само в прозореца на активния таб."""
    mixed = [TWO_WINDOWS[i] for i in (3, 0, 4, 1, 2)]
    assert tid(B.pick_tab(mixed, n)) == tab_id


@pytest.mark.parametrize("n,tab_id", [(1, 11), (2, 12), (3, 13), (-1, 13)])
def test_pick_tab_number_follows_tab_strip_order_not_list_order(n, tab_id):
    shuffled = [tab(13, "C", "https://c.example/", index=2), tab(11, "A", "https://a.example/", index=0, active=True),
                tab(12, "B", "https://b.example/", index=1)]
    assert tid(B.pick_tab(shuffled, n)) == tab_id


@pytest.mark.parametrize("n,tab_id", [(1, 5), (-1, 5), (2, None)])
def test_pick_tab_number_with_single_tab(n, tab_id):
    assert tid(B.pick_tab([tab(5, "Само един", "https://one.example/", index=0, active=True)], n)) == tab_id


YT_A = tab(1, "Песен А – YouTube", "https://www.youtube.com/watch?v=a")
YT_B = tab(2, "Песен Б – YouTube", "https://www.youtube.com/watch?v=b")


@pytest.mark.parametrize("tabs,tab_id", [
    pytest.param([dict(YT_A, active=True), dict(YT_B, audible=True)], 2, id="audible-beats-active"),
    pytest.param([YT_A, dict(YT_B, active=True)], 2, id="active-beats-plain"),
    pytest.param([YT_A, YT_B], 1, id="no-flags-first-wins"),
    pytest.param([dict(YT_A, audible=True), dict(YT_B, audible=True, active=True)], 2,
                 id="audible-and-active-beats-audible"),
    pytest.param([dict(YT_A, windowId=1, active=True), dict(YT_B, windowId=2, active=True, audible=True)], 2,
                 id="two-windows-audible-wins"),
    pytest.param([tab(1, "Как се прави ютуб канал – форум", "https://forum.example/t/1", audible=True, active=True),
                  YT_B], 2, id="site-beats-title-mention"),
])
def test_pick_tab_tie_breakers(tabs, tab_id):
    assert tid(B.pick_tab(tabs, "ютуб")) == tab_id


@pytest.mark.parametrize("query", ["фейсбук", "нетфликс", "туич", "стийм", "нещо съвсем друго", "", None, "   ",
                                   "?!…", "..."])
def test_pick_tab_no_match_returns_none(query):
    assert B.pick_tab(DESK, query) is None


@pytest.mark.parametrize("query", ["ютуб", "", None, 1, -1, 0])
def test_pick_tab_empty_list(query):
    assert B.pick_tab([], query) is None


def test_pick_tab_returns_the_same_dict_object():
    """Връща самия таб от списъка (не копие) – после му ползваме id-то."""
    assert B.pick_tab(DESK, "дискорд") is DESK[4]
    assert B.pick_tab(DESK, 2) is DESK[1]


@pytest.mark.parametrize("tabs,query,tab_id", [
    pytest.param([{"id": 1, "index": 0, "windowId": 1, "url": "https://www.youtube.com/", "active": True},
                  {"id": 2, "index": 1, "windowId": 1, "url": "https://github.com/"}], "гитхъб", 2, id="no-title"),
    pytest.param([{"id": 1, "index": 0, "windowId": 1, "title": "Нов раздел", "active": True},
                  {"id": 2, "index": 1, "windowId": 1, "title": "Discord"}], "дискорд", 2, id="no-url"),
    pytest.param([{"id": 1, "index": 0, "windowId": 1, "title": "", "url": ""},
                  {"id": 2, "index": 1, "windowId": 1, "title": "YouTube", "url": "https://www.youtube.com/"}],
                 "ютуб", 2, id="blank-loading-tab"),
    pytest.param([{"id": 1, "title": "YouTube", "url": "https://www.youtube.com/"}], "ютуб", 1, id="only-id-title-url"),
    pytest.param([{"id": 1, "index": 0, "title": "A", "url": "https://a.example/", "active": True},
                  {"id": 2, "index": 1, "title": "B", "url": "https://b.example/"}], 2, 2, id="no-windowId"),
    pytest.param([{"id": 1, "index": 0, "windowId": 1, "title": "A", "url": "https://a.example/"},
                  {"id": 2, "index": 1, "windowId": 1, "title": "B", "url": "https://b.example/"}], -1, 2,
                 id="no-active-no-audible"),
    pytest.param([{"id": 1, "index": 0, "windowId": 1, "title": "PDF", "url": "file:///C:/docs/a.pdf", "active": True},
                  {"id": 2, "index": 1, "windowId": 1, "title": "Разширения", "url": "brave://extensions/"},
                  {"id": 3, "index": 2, "windowId": 1, "title": "", "url": "about:blank"}], "разширения", 2,
                 id="internal-and-file-urls"),
    pytest.param([{"id": 1, "windowId": 1, "title": "A", "url": "https://a.example/", "active": True},
                  {"id": 2, "windowId": 1, "title": "B", "url": "https://b.example/"}], 1, 1, id="no-index"),
])
def test_pick_tab_tabs_with_missing_fields(tabs, query, tab_id):
    assert tid(B.pick_tab(tabs, query)) == tab_id


# ---- грешно избран таб е по-лошо от „не намирам такъв таб“ (особено при „затвори таба с …“)

GITHUB = tab(1, "GitHub", "https://github.com/", active=True)
CREATOR_HUB = tab(1, "Creator Hub - Dashboard", "https://create.roblox.com/dashboard/creations", active=True)
FIGMA = tab(1, "Figma", "https://www.figma.com/files", active=True)
ROBLOX = tab(1, "Roblox", "https://www.roblox.com/home", active=True)


@pytest.mark.parametrize("query,tabs", [
    pytest.param("ютуб", [GITHUB], id="youtube-is-not-github"),
    pytest.param("картите", [CREATOR_HUB], id="maps-is-not-creator-hub"),
    pytest.param("филма", [FIGMA], id="filma-is-not-figma"),
    pytest.param("x", [ROBLOX], id="x-is-not-roblox"),
])
def test_pick_tab_must_not_guess_a_different_site(query, tabs):
    assert B.pick_tab(tabs, query) is None


GMAIL = tab(1, "Входящи (3) – Gmail", "https://mail.google.com/mail/u/0/#inbox")
GOOGLE = tab(2, "палачинки – Търсене в Google", "https://www.google.com/search?q=x")
DOCS = tab(3, "Документ без име – Google Документи", "https://docs.google.com/document/d/abc/edit")
MAPS = tab(3, "Google Карти", "https://www.google.com/maps/@42.69,23.32,13z")


def test_pick_tab_exact_host_beats_subdomain():
    """„отиди на таба с гугъл“, докато пиша в Гугъл Документи → таба с търсачката, не този, в който вече съм."""
    assert tid(B.pick_tab([GMAIL, GOOGLE, dict(DOCS, active=True)], "гугъл")) == 2


def test_pick_tab_site_with_path_finds_that_page():
    assert tid(B.pick_tab([GMAIL, dict(GOOGLE, active=True), MAPS], "картите")) == 3


def test_pick_tab_site_tab_beats_mention_in_title():
    tabs = [tab(1, "Roblox Studio tutorial – YouTube", "https://www.youtube.com/watch?v=r"),
            tab(2, "Roblox", "https://www.roblox.com/home"), tab(3, "GitHub", "https://github.com/", active=True)]
    assert tid(B.pick_tab(tabs, "roblox")) == 2           # на латиница е вярно и сега
    assert tid(B.pick_tab(tabs, "роблокс")) == 2


def test_pick_tab_cyrillic_name_of_site_on_subdomain():
    tabs = [dict(GITHUB), tab(2, "Blinding Lights • The Weeknd", "https://open.spotify.com/track/abc")]
    assert tid(B.pick_tab(tabs, "spotify")) == 2          # на латиница е вярно и сега
    assert tid(B.pick_tab(tabs, "спотифай")) == 2


def test_pick_tab_exact_word_in_title_beats_fuzzy_site_guess():
    tabs = [tab(1, "Reddit - Dive into anything", "https://www.reddit.com/"),
            tab(2, "Кредит за жилище – Банка", "https://bank.example/kredit", active=True)]
    assert tid(B.pick_tab(tabs, "кредит")) == 2


def test_pick_tab_number_given_as_text():
    tabs = [tab(1, "(2) Discord | #general", "https://discord.com/channels/1/2", active=True),
            tab(2, "GitHub", "https://github.com/"), tab(3, "Gmail", "https://mail.google.com/")]
    assert tid(B.pick_tab(tabs, "2")) == 2


_WORDS = ["ютуб", "youtube", "гитхъб", "github", "поща", "gmail", "дискорд", "новини", "music", "лофи", "а", "x", "3",
          "таб", "google.com", "с", "уики", "", "-1"]
_HOSTS = ["www.youtube.com", "music.youtube.com", "github.com", "mail.google.com", "www.google.com", "discord.com",
          "bg.wikipedia.org", "open.spotify.com", "example.org", ""]
_TAB = st.fixed_dictionaries({
    "id": st.integers(1, 9999), "index": st.integers(0, 30), "windowId": st.integers(1, 3),
    "title": st.lists(st.sampled_from(_WORDS), max_size=4).map(" ".join),
    "url": st.sampled_from(_HOSTS).map(lambda h: f"https://{h}/x" if h else ""),
    "active": st.booleans(), "audible": st.booleans(),
})
_TABS = st.lists(_TAB, max_size=8)
_QUERY = st.lists(st.sampled_from(_WORDS), max_size=3).map(" ".join)


@HYP
@given(_TABS, _QUERY)
def test_pick_tab_text_never_invents_a_tab(tabs, query):
    """Каквото и да питаме – или нищо, или един от подадените табове; празна заявка не избира нищо."""
    t = B.pick_tab(tabs, query)
    assert t is None or any(t is x for x in tabs)
    if not query.strip():
        assert t is None


@HYP
@given(_TABS, st.integers(-3, 12))
def test_pick_tab_number_is_position_in_active_window(tabs, n):
    t = B.pick_tab(tabs, n)
    if not tabs:
        assert t is None
        return
    active = next((x for x in tabs if x["active"]), tabs[0])
    strip = sorted((x for x in tabs if x["windowId"] == active["windowId"]), key=lambda x: x["index"])
    assume(len({x["index"] for x in strip}) == len(strip))     # в истински прозорец няма два таба на едно място
    if n == -1:
        assert t is strip[-1]
    elif 1 <= n <= len(strip):
        assert t is strip[n - 1]
    else:
        assert t is None


# ======================================================================= youtube_tab

GH = tab(9, "GitHub", "https://github.com/", active=True)
TWITCH = tab(8, "Twitch", "https://www.twitch.tv/somebody")


@pytest.mark.parametrize("tabs,tab_id", [
    pytest.param([dict(YT_A, active=True), dict(YT_B, audible=True)], 2, id="audible-youtube-beats-active"),
    pytest.param([GH, YT_A, dict(YT_B, audible=True)], 2, id="audible-youtube-beats-first"),
    pytest.param([YT_A, dict(YT_B, active=True)], 2, id="active-youtube-beats-first"),
    pytest.param([GH, YT_A, YT_B], 1, id="first-youtube-when-none-audible-or-active"),
    pytest.param([dict(YT_A, audible=True), dict(YT_B, audible=True, active=True)], 1, id="two-audible-first-wins"),
    pytest.param([GH, tab(3, "Видео", "https://youtu.be/dQw4w9WgXcQ")], 3, id="youtu.be"),
    pytest.param([GH, tab(3, "YouTube Music", "https://music.youtube.com/watch?v=m")], 3, id="music.youtube.com"),
    pytest.param([GH, tab(3, "YouTube", "https://m.youtube.com/watch?v=m")], 3, id="m.youtube.com"),
    pytest.param([GH, dict(TWITCH, audible=True)], 8, id="no-youtube-audible-other-tab"),
    pytest.param([GH, dict(TWITCH, audible=True), tab(7, "Netflix", "https://www.netflix.com/watch/1", audible=True)],
                 8, id="no-youtube-first-audible"),
    pytest.param([YT_A, dict(TWITCH, audible=True, active=True)], 1, id="paused-youtube-beats-audible-other-site"),
    pytest.param([GH, TWITCH], None, id="no-youtube-nothing-audible"),
    pytest.param([], None, id="no-tabs"),
    pytest.param([{"id": 1, "url": None}, {"id": 2}, {"id": 3, "url": "https://www.youtube.com/"}], 3,
                 id="tabs-without-url"),
    pytest.param([{"id": 1}, {"id": 2, "audible": True}], 2, id="audible-tab-without-url"),
    pytest.param([tab(1, "youtube.com - Търсене в Google", "https://www.google.com/search?q=youtube.com", active=True),
                  tab(2, "Lofi - YouTube", "https://www.youtube.com/watch?v=a")], 2, id="google-search-for-youtube.com"),
    pytest.param([tab(1, "Вход", "https://accounts.example/login?next=https%3A%2F%2Fwww.youtube.com%2F&u=youtu.be",
                      active=True), dict(TWITCH, audible=True)], 8, id="youtube-only-in-url-parameter"),
])
def test_youtube_tab(tabs, tab_id):
    assert tid(B.youtube_tab(tabs)) == tab_id


@HYP
@given(_TABS)
def test_youtube_tab_invariants(tabs):
    t = B.youtube_tab(tabs)
    assert t is None or any(t is x for x in tabs)
    on_yt = [x for x in tabs if "youtube.com" in x["url"]]
    if on_yt:
        assert t in on_yt                                   # има Ютуб → винаги таб на Ютуб
        if any(x["audible"] for x in on_yt):
            assert t["audible"]                             # … и то свирещ, ако има такъв
    elif not any(x["audible"] for x in tabs):
        assert t is None


# ======================================================================= BraveBrowser с фалшива връзка


class FakeBrave:
    """Като bg.js, но в паметта: помни табовете и отговаря на същите команди (без WebSocket и без браузър)."""

    def __init__(self, tabs=(), links=None, pages=None, volumes=None, connected=True):
        self.tabs = [dict(t) for t in tabs]
        self.connected = connected
        self.calls = []                      # (команда, аргументи) – всичко, което BraveBrowser е пратил
        self.links = links                   # какво връща google.results
        self.pages = dict(pages or {})       # id на таб или адрес → html
        self.volumes = dict(volumes or {})   # id на таб → сила на видеото; таб извън речника няма видео
        self.play_first = True
        self.next_id = 50
        first_active = next((t for t in self.tabs if t.get("active")), None)
        self.window = first_active["windowId"] if first_active else 1     # последно фокусираният прозорец

    def sent(self, cmd):
        return [args for c, args in self.calls if c == cmd]

    def call(self, cmd, timeout=20, **args):
        if not self.connected:
            raise ConnectionError("разширението за Brave не е свързано")
        self.calls.append((cmd, args))
        return getattr(self, "_" + cmd.replace(".", "_"))(**args)

    def _get(self, id=None):
        """Като tabOf() в bg.js: по id (несъществуващ → грешка като в Chrome), иначе активният таб."""
        if id:
            t = next((t for t in self.tabs if t["id"] == id), None)
            if t is None:
                raise RuntimeError(f"No tab with id: {id}.")
            return t
        mine = [t for t in self.tabs if t.get("active") and t["windowId"] == self.window]
        return (mine or [t for t in self.tabs if t.get("active")])[0]

    def _activate(self, t):
        for x in self.tabs:
            if x["windowId"] == t["windowId"]:
                x["active"] = False
        t["active"] = True
        self.window = t["windowId"]

    def _tabs_list(self):
        return [dict(t) for t in self.tabs]

    def _tabs_activate(self, id):
        t = self._get(id)
        before = dict(t)
        self._activate(t)
        return before

    def _tabs_close(self, id=None):
        t = self._get(id)
        self.tabs.remove(t)
        return dict(t)

    def _tabs_open(self, url, wait=True):
        t = tab(self.next_id, "", url, index=sum(1 for x in self.tabs if x["windowId"] == self.window),
                win=self.window)
        self.next_id += 1
        self.tabs.append(t)
        self._activate(t)
        return dict(t)

    def _tabs_navigate(self, url, id=None, wait=True):
        t = self._get(id)
        t["url"] = url
        self._activate(t)
        return dict(t)

    def _tabs_back(self, id=None):
        self._get(id)
        return True

    _tabs_forward = _tabs_reload = _tabs_back

    def _page_html(self, id=None):
        t = self._get(id)
        html = self.pages.get(t["id"], self.pages.get(t["url"], ""))
        return {"id": t["id"], "title": t["title"], "url": t["url"], "html": html}

    def _page_scroll(self, dir="down", id=None):
        self._get(id)
        return True

    def _google_results(self, id=None):
        self._get(id)
        return self.links

    def _video_volume(self, id=None, level=None):
        t = self._get(id)
        if t["id"] not in self.volumes:
            return None
        if level is not None:
            self.volumes[t["id"]] = level
        return self.volumes[t["id"]]

    def _video_control(self, action, seconds=0, id=None):
        t = self._get(id)
        if t["id"] not in self.volumes:
            return None
        return {"paused": action == "pause", "time": max(0, 20 + seconds)}

    def _youtube_play_first(self, id=None):
        self._get(id)
        return self.play_first


def brave(tabs=DESK, lang="bg", **kw):
    link = FakeBrave(tabs, **kw)
    return B.BraveBrowser(link, lang=lang), link


def article_html(tag):
    """Статия с меню и футър. tag прави текста единствен – виж теста за повторното четене."""
    return f"""<html><head><title>Статия {tag}</title></head><body>
<nav><a href="/">Начало</a> <a href="/novini">Новини</a> <a href="/kontakti">Контакти</a></nav>
<article><h1>Статия {tag}</h1>
<p>Първият абзац на статия {tag} разказва как се приготвя тесто за палачинки с две яйца, мляко и брашно.</p>
<p>Вторият абзац на статия {tag} обяснява защо тестото трябва да почине половин час, преди да се пече.</p>
<p>Третият абзац на статия {tag} съветва палачинките да се сервират топли, с мед, сирене или шоколад.</p>
</article><footer>© 2026 Примерен сайт {tag}. Всички права запазени.</footer></body></html>"""


def test_new_brave_browser_state():
    bb, link = brave()
    assert bb.is_open is True and bb.available is True
    assert bb.results == [] and bb.last_tab is None
    assert link.calls == []                      # създаването не праща нищо


# ---- open

@pytest.mark.parametrize("url", ["https://www.youtube.com", "https://www.youtube.com/", "https://youtube.com",
                                 "https://WWW.YouTube.com"])
def test_open_bare_host_switches_to_the_open_tab(url):
    bb, link = brave()
    assert bb.open(url) == DESK[0]["url"]
    assert link.sent("tabs.activate") == [{"id": 1}]
    assert not link.sent("tabs.open") and len(link.tabs) == len(DESK)


@pytest.mark.parametrize("url", [
    "https://github.com/trending",
    "https://www.youtube.com/results?search_query=x",
    "https://bg.wikipedia.org/wiki/%D0%9F%D0%B0%D0%BB%D0%B0%D1%87%D0%B8%D0%BD%D0%BA%D0%B0",
])
def test_open_deep_link_opens_new_tab_even_if_the_site_is_open(url):
    bb, link = brave()
    assert bb.open(url) == url
    assert link.sent("tabs.open") == [{"url": url}]
    assert not link.sent("tabs.activate")


def test_open_site_that_is_not_open_makes_new_tab():
    bb, link = brave()
    assert bb.open("https://www.reddit.com") == "https://www.reddit.com"
    assert link.sent("tabs.open") == [{"url": "https://www.reddit.com"}]
    assert not link.sent("tabs.activate")


@pytest.mark.parametrize("url,other", [
    ("https://www.google.com", "https://mail.google.com/mail/u/0/"),      # Gmail не е „Гугъл“
    ("https://www.youtube.com", "https://music.youtube.com/"),
    ("https://github.com", "https://gist.github.com/octocat"),
])
def test_open_bare_host_does_not_reuse_a_subdomain_tab(url, other):
    bb, link = brave([tab(1, "Друг сайт", other, active=True)])
    bb.open(url)
    assert link.sent("tabs.open") == [{"url": url}] and not link.sent("tabs.activate")


@pytest.mark.parametrize("lang", ["bg", "en"])
def test_open_without_url_opens_google_in_the_search_language(lang):
    bb, link = brave([tab(1, "GitHub", "https://github.com/", active=True)], lang=lang)
    url = bb.open()
    assert link.sent("tabs.open") == [{"url": url}]
    parts = urlsplit(url)
    assert (parts.scheme, parts.hostname) == ("https", "www.google.com") and parse_qs(parts.query) == {"hl": [lang]}


def test_open_without_url_goes_to_the_open_google_tab():
    bb, link = brave()
    assert bb.open() == DESK[3]["url"]
    assert link.sent("tabs.activate") == [{"id": 4}] and not link.sent("tabs.open")


def test_open_google_does_not_land_on_google_maps():
    bb, link = brave([tab(1, "GitHub", "https://github.com/", active=True),
                      tab(2, "Google Карти", "https://www.google.com/maps/@42.69,23.32,13z")])
    bb.open("https://www.google.com")
    active = next(t for t in link.tabs if t["active"])
    assert not urlsplit(active["url"]).path.startswith("/maps")


# ---- search / youtube

LINKS = [
    {"href": "https://recepti.example/palachinki", "title": "Палачинки – класическа рецепта"},
    {"href": "https://www.google.com/preferences", "title": "Настройки"},
    {"href": "https://gotvach.example/r/1", "title": "  Тънки \n палачинки "},
    {"href": "https://recepti.example/palachinki#komentari", "title": "Коментари"},
    {"href": "https://bg.wikipedia.org/wiki/%D0%9F%D0%B0%D0%BB%D0%B0%D1%87%D0%B8%D0%BD%D0%BA%D0%B0",
     "title": "Палачинка – Уикипедия"},
]
RESULTS = [
    {"title": "Палачинки – класическа рецепта", "url": "https://recepti.example/palachinki"},
    {"title": "Тънки палачинки", "url": "https://gotvach.example/r/1"},
    {"title": "Палачинка – Уикипедия",
     "url": "https://bg.wikipedia.org/wiki/%D0%9F%D0%B0%D0%BB%D0%B0%D1%87%D0%B8%D0%BD%D0%BA%D0%B0"},
]


def test_search_opens_google_and_keeps_only_real_results():
    bb, link = brave(links=LINKS)
    assert bb.search("палачинки рецепта") == RESULTS
    assert bb.results == RESULTS
    (opened,) = link.sent("tabs.open")
    parts = urlsplit(opened["url"])
    assert (parts.scheme, parts.hostname, parts.path) == ("https", "www.google.com", "/search")
    assert parse_qs(parts.query) == {"q": ["палачинки рецепта"], "hl": ["bg"]}
    assert link.sent("google.results") == [{"id": 50}]          # резултатите се четат от таба с търсенето


@pytest.mark.parametrize("query", ["C++ & C# 100%?", "цена #1 = 5 лв / кг", "„Под игото“ + автор", "a+b=c&d",
                                   "   интервали   "])
def test_search_query_survives_url_encoding(query):
    bb, link = brave(links=[])
    bb.search(query)
    url = link.sent("tabs.open")[0]["url"]
    assert parse_qs(urlsplit(url).query, keep_blank_values=True)["q"] == [query]
    assert " " not in url and "#" not in url


@pytest.mark.parametrize("links", [None, []])
def test_search_without_results_forgets_the_old_ones(links):
    bb, link = brave(links=links)
    bb.results = [{"title": "стар", "url": "https://old.example/"}]
    assert bb.search("нещо") == [] and bb.results == []


def test_search_uses_the_configured_language():
    bb, link = brave(links=[], lang="en")
    bb.search("pancakes")
    assert parse_qs(urlsplit(link.sent("tabs.open")[0]["url"]).query)["hl"] == ["en"]


def test_second_search_replaces_results_and_tab():
    bb, link = brave(links=LINKS)
    bb.search("първо")
    link.links = [{"href": "https://b.example/2", "title": "Друго"}]
    assert bb.search("второ") == [{"title": "Друго", "url": "https://b.example/2"}]
    assert link.sent("google.results") == [{"id": 50}, {"id": 51}]      # всяко търсене чете своя таб
    assert bb.open_result(1) == {"title": "Друго", "url": "https://b.example/2"}
    urls = [t["url"] for t in link.tabs]
    assert "https://b.example/2" in urls and RESULTS[0]["url"] not in urls


def test_youtube_search_opens_results_page():
    bb, link = brave()
    url = bb.youtube("лофи музика & chill")
    parts = urlsplit(url)
    assert (parts.scheme, parts.hostname, parts.path) == ("https", "www.youtube.com", "/results")
    assert parse_qs(parts.query) == {"search_query": ["лофи музика & chill"]}
    assert link.sent("tabs.open") == [{"url": url}]


def test_youtube_play_first_without_tab_does_nothing():
    bb, link = brave()
    assert bb.youtube_play_first() is False
    assert link.calls == []


@pytest.mark.parametrize("found", [True, False])
def test_youtube_play_first_clicks_in_the_tab_it_opened(found):
    bb, link = brave()
    link.play_first = found
    bb.youtube("лофи")
    assert bb.youtube_play_first() is found
    assert link.sent("youtube.play_first") == [{"id": 50}]


# ---- open_result

def open_urls(link):
    return {t["id"]: t["url"] for t in link.tabs}


def untouched(link):
    """Табовете, които човекът си е имал преди командата, са си със същите адреси."""
    urls = open_urls(link)
    return all(urls.get(t["id"]) == t["url"] for t in DESK)


@pytest.mark.parametrize("n,index", [(1, 0), (2, 1), (3, 2), (-1, 2)])
def test_open_result_opens_the_chosen_result(n, index):
    bb, link = brave(links=LINKS)
    bb.search("палачинки")
    assert bb.open_result(n) == RESULTS[index]
    assert RESULTS[index]["url"] in open_urls(link).values()
    assert untouched(link)
    assert bb.results == RESULTS                                # списъкът остава – може да се отвори и друг резултат


@pytest.mark.parametrize("n", [0, 4, 99, -2, -99])
def test_open_result_out_of_range(n):
    bb, link = brave(links=LINKS)
    bb.search("палачинки")
    before = list(link.calls)
    assert bb.open_result(n) is None
    assert link.calls == before                                 # нищо не се отваря


@pytest.mark.parametrize("n", [1, -1])
def test_open_result_before_any_search(n):
    bb, link = brave()
    assert bb.open_result(n) is None and link.calls == []


def test_open_result_without_a_search_tab_opens_a_new_one():
    bb, link = brave()
    bb.results = list(RESULTS)                                  # резултати има, но няма таб от търсене
    assert bb.open_result(2) == RESULTS[1]
    assert RESULTS[1]["url"] in open_urls(link).values() and untouched(link)


@pytest.mark.parametrize("switch", [
    pytest.param(lambda bb: bb.go_tab("гитхъб"), id="after-go_tab"),
    pytest.param(lambda bb: bb.open("https://www.youtube.com"), id="after-open-existing-site"),
])
def test_open_result_does_not_overwrite_another_tab(switch):
    """„потърси палачинки“ → сменям таба с глас → „отвори първия резултат“: другите ми табове остават каквито са."""
    bb, link = brave(links=LINKS)
    bb.search("палачинки")
    switch(bb)
    assert bb.open_result(1) == RESULTS[0]
    assert RESULTS[0]["url"] in open_urls(link).values()
    assert untouched(link)


def test_open_result_after_the_search_tab_was_closed_by_hand():
    bb, link = brave(links=LINKS)
    bb.search("палачинки")
    link.tabs = [t for t in link.tabs if t["id"] != 50]
    assert bb.open_result(1) == RESULTS[0]
    assert RESULTS[0]["url"] in [t["url"] for t in link.tabs]


# ---- read_page

def test_search_then_open_result_then_read_reads_the_opened_page():
    """„потърси палачинки“ → „прочети първия резултат“: чете се страницата на резултата, не тази с търсенето."""
    bb, link = brave(links=LINKS, pages={RESULTS[0]["url"]: article_html("от първия резултат")})
    bb.search("палачинки")
    assert bb.open_result(1) == RESULTS[0]
    title, text = bb.read_page()
    assert "Вторият абзац на статия от първия резултат" in text


def test_read_page_extracts_the_article_of_the_active_tab():
    bb, link = brave(pages={4: article_html("за четене")})
    title, text = bb.read_page()
    assert title == DESK[3]["title"]
    assert "Първият абзац на статия за четене" in text and "Третият абзац на статия за четене" in text
    assert "Контакти" not in text and "Всички права" not in text
    assert [a.get("id") in (None, 4) for a in link.sent("page.html")] == [True]     # чете активния таб


@pytest.mark.parametrize("html", [
    "",
    "<html><head><title>Празна</title></head><body></body></html>",
    "<html><body><img src='x.png'><script>var a = 'текст в скрипт';</script></body></html>",
], ids=["empty-reply", "empty-body", "image-and-script-only"])
def test_read_page_without_text(html):
    bb, link = brave(pages={4: html})
    assert bb.read_page() == (DESK[3]["title"], "")


def test_read_page_tolerates_reply_without_fields():
    class Bare(FakeBrave):
        def _page_html(self, id=None):
            return {}
    assert B.BraveBrowser(Bare(DESK)).read_page() == ("", "")


def test_read_page_same_article_again_and_again():
    """„прочети статията“ няколко пъти (или „обобщи“ и после „прочети“) – текстът трябва да е все същият."""
    bb, link = brave(pages={4: article_html("за повторно четене")})
    texts = [bb.read_page()[1] for _ in range(5)]
    assert len(texts[0]) > 150
    assert [len(t) for t in texts] == [len(texts[0])] * 5


# ---- скролване, история, табове

@pytest.mark.parametrize("direction", ["down", "up", "top", "bottom"])
def test_scroll_passes_the_direction(direction):
    bb, link = brave()
    bb.scroll(direction)
    assert link.calls == [("page.scroll", {"dir": direction})]


@pytest.mark.parametrize("method,cmd", [("back", "tabs.back"), ("forward", "tabs.forward"),
                                        ("reload", "tabs.reload")])
def test_history_commands_go_to_the_active_tab(method, cmd):
    bb, link = brave()
    getattr(bb, method)()
    ((sent_cmd, args),) = link.calls
    assert sent_cmd == cmd and args.get("id") in (None, 4)      # без id разширението взима активния таб


def test_new_tab_opens_google_without_waiting_for_it_to_load():
    bb, link = brave()
    bb.new_tab()
    (args,) = link.sent("tabs.open")
    assert urlsplit(args["url"]).hostname == "www.google.com" and args["wait"] is False
    assert len(link.tabs) == len(DESK) + 1


def test_close_tab_without_argument_closes_the_active_tab():
    bb, link = brave()
    assert bb.close_tab()["id"] == 4
    assert [t["id"] for t in link.tabs] == [1, 2, 3, 5, 6, 7]


@pytest.mark.parametrize("query,tab_id", [("ютуб", 1), ("пощата", 3), ("discord", 5), (2, 2), (7, 7), (-1, 7)])
def test_close_tab_by_name_or_number(query, tab_id):
    bb, link = brave()
    assert bb.close_tab(query)["id"] == tab_id
    assert link.sent("tabs.close") == [{"id": tab_id}]
    assert sorted(t["id"] for t in link.tabs) == sorted({1, 2, 3, 4, 5, 6, 7} - {tab_id})


@pytest.mark.parametrize("query", ["фейсбук", "нещо друго", 0, 99, -5, "", "   "])
def test_close_tab_without_match_closes_nothing(query):
    """„Не намирам такъв таб“ не значи „затвори текущия“ – по-добре нищо, отколкото грешен таб."""
    bb, link = brave()
    assert bb.close_tab(query) is None
    assert not link.sent("tabs.close") and len(link.tabs) == len(DESK)


def test_close_tab_does_not_close_a_lookalike_site():
    bb, link = brave([t for t in DESK if t["id"] != 1])
    assert bb.close_tab("ютуб") is None
    assert not link.sent("tabs.close") and 2 in [t["id"] for t in link.tabs]


def test_close_does_not_touch_your_browser():
    """Твоя Brave не го затваряме – close() съществува само за да съвпада с Browser."""
    bb, link = brave()
    bb.close()
    assert link.calls == [] and len(link.tabs) == len(DESK)


@pytest.mark.parametrize("query,tab_id", [("гитхъб", 2), ("уикипедия", 6), ("входящи", 3), (3, 3), (-1, 7), (4, 4)])
def test_go_tab_activates_the_tab(query, tab_id):
    bb, link = brave()
    assert bb.go_tab(query)["id"] == tab_id
    assert link.sent("tabs.activate") == [{"id": tab_id}]
    assert [t["id"] for t in link.tabs if t["active"]] == [tab_id]


@pytest.mark.parametrize("query", ["фейсбук", 0, 99, ""])
def test_go_tab_without_match_changes_nothing(query):
    bb, link = brave()
    assert bb.go_tab(query) is None
    assert not link.sent("tabs.activate")
    assert [t["id"] for t in link.tabs if t["active"]] == [4]


# ---- звук и управление на видеото

def test_video_volume_absolute():
    bb, link = brave(volumes={1: 70})
    v, t = bb.video_volume(level=30)
    assert (v, t["id"]) == (30, 1) and link.volumes == {1: 30}


@pytest.mark.parametrize("start,delta,expected", [
    (70, 15, 85), (70, -15, 55),
    (30, -50, 0), (10, -10, 0), (0, -10, 0),           # не пада под 0
    (80, 50, 100), (90, 10, 100), (100, 10, 100),      # не минава 100
    (40, 0, 40),
])
def test_video_volume_delta_and_clamping(start, delta, expected):
    bb, link = brave(volumes={1: start})
    v, t = bb.video_volume(delta=delta)
    assert (v, t["id"]) == (expected, 1)
    assert link.sent("video.volume")[-1] == {"id": 1, "level": expected}


@pytest.mark.parametrize("level,expected", [(0, 0), (1, 1), (100, 100), (150, 100), (-20, 0)])
def test_video_volume_absolute_clamping(level, expected):
    """Нулата е истинска стойност („звука на нула“), не „без стойност“."""
    bb, link = brave(volumes={1: 70})
    assert bb.video_volume(level=level)[0] == expected
    assert link.sent("video.volume") == [{"id": 1, "level": expected}]


def test_video_volume_without_arguments_only_reads():
    bb, link = brave(volumes={1: 70})
    v, t = bb.video_volume()
    assert (v, t["id"]) == (70, 1) and link.volumes == {1: 70}
    assert all(a.get("level") is None for a in link.sent("video.volume"))


@pytest.mark.parametrize("kw", [{"level": 30}, {"delta": 10}, {}], ids=["level", "delta", "read-only"])
def test_video_volume_tab_without_video(kw):
    bb, link = brave(volumes={})
    v, t = bb.video_volume(**kw)
    assert v is None and t["id"] == 1                  # табът го има, видео в него няма


@pytest.mark.parametrize("kw", [{"level": 30}, {"delta": -10}, {}], ids=["level", "delta", "read-only"])
def test_video_volume_no_youtube_and_nothing_playing(kw):
    bb, link = brave([t for t in DESK if t["id"] != 1])
    assert bb.video_volume(**kw) == (None, None)
    assert not link.sent("video.volume")


def test_video_volume_falls_back_to_the_playing_tab():
    bb, link = brave([dict(GH), dict(TWITCH, audible=True)], volumes={8: 60})
    v, t = bb.video_volume(delta=-20)
    assert (v, t["id"]) == (40, 8) and link.volumes == {8: 40}


def test_video_volume_targets_the_playing_youtube_tab():
    bb, link = brave([dict(YT_A, active=True), dict(YT_B, audible=True)], volumes={1: 50, 2: 50})
    bb.video_volume(level=20)
    assert link.volumes == {1: 50, 2: 20}


@HYP
@given(st.integers(0, 100), st.one_of(st.tuples(st.just("level"), st.integers(-500, 500)),
                                      st.tuples(st.just("delta"), st.integers(-500, 500))))
def test_video_volume_never_leaves_0_100(start, change):
    kind, amount = change
    bb, link = brave(volumes={1: start})
    v, _ = bb.video_volume(**{kind: amount})
    assert v == max(0, min(100, amount if kind == "level" else start + amount))
    assert all(a.get("level") is None or 0 <= a["level"] <= 100 for a in link.sent("video.volume"))


@pytest.mark.parametrize("action", ["pause", "play", "toggle", "next", "prev", "mute", "unmute"])
def test_video_action_goes_to_the_youtube_tab(action):
    bb, link = brave(volumes={1: 70})
    assert bb.video(action)["id"] == 1
    (args,) = link.sent("video.control")
    assert (args["id"], args["action"]) == (1, action)


@pytest.mark.parametrize("seconds", [30, -10, 600])
def test_video_seek_passes_the_seconds(seconds):
    bb, link = brave(volumes={1: 70})
    assert bb.video("seek", seconds)["id"] == 1
    (args,) = link.sent("video.control")
    assert (args["id"], args["action"], args["seconds"]) == (1, "seek", seconds)


def test_video_without_youtube_and_nothing_playing():
    bb, link = brave([t for t in DESK if t["id"] != 1])
    assert bb.video("pause") is None
    assert not link.sent("video.control")


def test_video_falls_back_to_the_playing_tab():
    bb, link = brave([dict(GH), dict(TWITCH, audible=True)], volumes={8: 60})
    assert bb.video("pause")["id"] == 8
    assert link.sent("video.control")[0]["id"] == 8


def test_video_on_tab_without_video_reports_nothing_done():
    """Ютуб е на начална страница (без видео), музиката е другаде: „пауза“ трябва да стигне до медийния клавиш,
    а асистентът пада към него само ако video() върне None."""
    bb, link = brave(volumes={})
    assert bb.video("pause") is None


# ---- без връзка с разширението

NEEDS_LINK = [
    ("tabs", lambda bb: bb.tabs()),
    ("open", lambda bb: bb.open("https://www.reddit.com")),
    ("open-default", lambda bb: bb.open()),
    ("search", lambda bb: bb.search("палачинки")),
    ("youtube", lambda bb: bb.youtube("лофи")),
    ("read_page", lambda bb: bb.read_page()),
    ("scroll", lambda bb: bb.scroll("down")),
    ("back", lambda bb: bb.back()),
    ("forward", lambda bb: bb.forward()),
    ("reload", lambda bb: bb.reload()),
    ("new_tab", lambda bb: bb.new_tab()),
    ("close_tab", lambda bb: bb.close_tab()),
    ("close_tab-by-name", lambda bb: bb.close_tab("ютуб")),
    ("go_tab", lambda bb: bb.go_tab(1)),
    ("video_volume", lambda bb: bb.video_volume(level=10)),
    ("video", lambda bb: bb.video("pause")),
]


@pytest.mark.parametrize("action", [a for _, a in NEEDS_LINK], ids=[n for n, _ in NEEDS_LINK])
def test_not_connected_raises_connection_error(action):
    bb, link = brave(connected=False)
    with pytest.raises(ConnectionError):
        action(bb)
    assert link.calls == []


def test_not_connected_flags_and_methods_that_need_no_link():
    bb, link = brave(connected=False)
    assert bb.is_open is False and bb.available is False
    assert bb.current_url() == ""                  # не гърми – асистентът го пита за контекст преди всяка команда
    assert bb.youtube_play_first() is False        # няма отворен от нея таб → не опитва
    assert bb.open_result(1) is None               # няма резултати → не опитва
    bb.close()


def test_current_url_is_the_active_tab():
    bb, link = brave()
    assert bb.current_url() == DESK[3]["url"]


def test_current_url_without_active_tab():
    bb, link = brave([dict(t, active=False) for t in DESK])
    assert bb.current_url() == ""


def test_current_url_swallows_extension_errors():
    class Broken(FakeBrave):
        def _tabs_list(self):
            raise RuntimeError("грешка в разширението")
    assert B.BraveBrowser(Broken(DESK)).current_url() == ""


def test_tabs_is_empty_list_when_extension_answers_null():
    class Null(FakeBrave):
        def _tabs_list(self):
            return None
    assert B.BraveBrowser(Null(DESK)).tabs() == []


SHARED_API = ["open", "search", "youtube", "youtube_play_first", "open_result", "read_page", "scroll", "back",
              "forward", "reload", "new_tab", "close_tab", "close", "current_url"]


@pytest.mark.parametrize("name", SHARED_API)
def test_brave_browser_has_the_same_methods_as_browser(name):
    """Асистентът вика едни и същи методи върху „web“ – било то твоят Brave или нейният Chrome."""
    def required(fn):
        params = list(inspect.signature(fn).parameters.values())[1:]            # без self
        return [p.name for p in params if p.default is p.empty and p.kind is p.POSITIONAL_OR_KEYWORD]

    mine, hers = getattr(B.BraveBrowser, name), getattr(W.Browser, name)
    assert callable(mine) and callable(hers)
    assert len(required(mine)) == len(required(hers))          # вика се с еднакъв брой задължителни аргументи
    assert isinstance(B.BraveBrowser.is_open, property) and isinstance(W.Browser.is_open, property)


# ======================================================================= ensure_token


def token_dirs(tmp_path):
    ext = tmp_path / "ext"
    ext.mkdir()
    return tmp_path / "data", ext


def config_of(ext):
    """Каквото bg.js ще прочете от config.js: {"port": …, "token": …}."""
    m = re.fullmatch(r"self\.PIXIE_CFG = (\{.*\});\n", (ext / "config.js").read_text(encoding="utf-8"))
    assert m, "config.js не е във вида self.PIXIE_CFG = {…};"
    return json.loads(m.group(1))


def test_ensure_token_creates_a_long_random_token(tmp_path):
    data, ext = token_dirs(tmp_path)
    tok = B.ensure_token(8777, data=data, ext_dir=ext)
    assert re.fullmatch(r"[A-Za-z0-9_-]{32,}", tok)              # минава през адреса без кодиране
    assert (data / "brave_token").read_text(encoding="utf-8").strip() == tok
    assert config_of(ext) == {"port": 8777, "token": tok}


def test_ensure_token_is_created_only_once(tmp_path):
    data, ext = token_dirs(tmp_path)
    assert B.ensure_token(8777, data=data, ext_dir=ext) == B.ensure_token(8777, data=data, ext_dir=ext)


def test_ensure_token_differs_between_installations(tmp_path):
    """Три различни папки с данни (и без папка на разширението) → три различни ключа."""
    tokens = {B.ensure_token(8777, data=tmp_path / name, ext_dir=tmp_path / name / "ext") for name in "абв"}
    assert len(tokens) == 3


@pytest.mark.parametrize("old", ["", "   \n", "кратък", "a" * 31], ids=["empty", "whitespace", "short",
                                                                         "31-chars"])
def test_ensure_token_replaces_a_short_one(tmp_path, old):
    data, ext = token_dirs(tmp_path)
    data.mkdir()
    (data / "brave_token").write_text(old, encoding="utf-8")
    tok = B.ensure_token(8777, data=data, ext_dir=ext)
    assert re.fullmatch(r"[A-Za-z0-9_-]{32,}", tok) and tok != old
    assert (data / "brave_token").read_text(encoding="utf-8") == tok
    assert config_of(ext)["token"] == tok


@pytest.mark.parametrize("stored", ["a" * 32, "  " + "b" * 40 + " \r\n"], ids=["exactly-32",
                                                                               "padded-with-newline"])
def test_ensure_token_keeps_a_long_one(tmp_path, stored):
    data, ext = token_dirs(tmp_path)
    data.mkdir()
    (data / "brave_token").write_bytes(stored.encode("utf-8"))
    assert B.ensure_token(8777, data=data, ext_dir=ext) == stored.strip()
    assert config_of(ext)["token"] == stored.strip()


def test_ensure_token_does_not_rewrite_unchanged_files(tmp_path):
    """config.js се пипа само при промяна – иначе Brave ще вижда „променено“ разширение при всяко пускане."""
    data, ext = token_dirs(tmp_path)
    tok = B.ensure_token(8777, data=data, ext_dir=ext)
    long_ago = 1_600_000_000
    for f in (data / "brave_token", ext / "config.js"):
        os.utime(f, (long_ago, long_ago))
    assert B.ensure_token(8777, data=data, ext_dir=ext) == tok
    assert int((ext / "config.js").stat().st_mtime) == long_ago
    assert int((data / "brave_token").stat().st_mtime) == long_ago


@pytest.mark.parametrize("port", [1024, 9000, 65535])
def test_ensure_token_rewrites_config_when_the_port_changes(tmp_path, port):
    data, ext = token_dirs(tmp_path)
    tok = B.ensure_token(8777, data=data, ext_dir=ext)
    assert B.ensure_token(port, data=data, ext_dir=ext) == tok          # ключът остава
    assert config_of(ext) == {"port": port, "token": tok}


def test_ensure_token_repairs_a_stale_config(tmp_path):
    data, ext = token_dirs(tmp_path)
    (ext / "config.js").write_text('self.PIXIE_CFG = {"port": 1, "token": "стар"};\n', encoding="utf-8")
    tok = B.ensure_token(8777, data=data, ext_dir=ext)
    assert config_of(ext) == {"port": 8777, "token": tok}


def test_ensure_token_tolerates_a_missing_extension_folder(tmp_path):
    missing = tmp_path / "няма такава папка"
    tok = B.ensure_token(8777, data=tmp_path / "data", ext_dir=missing)
    assert len(tok) >= 32 and not missing.exists()                     # ключ има, папка не се измисля
    assert (tmp_path / "data" / "brave_token").read_text(encoding="utf-8") == tok


def test_ensure_token_escapes_the_token_for_javascript(tmp_path):
    """Ръчно сложен ключ с кавички и наклонени черти не чупи config.js."""
    data, ext = token_dirs(tmp_path)
    data.mkdir()
    weird = 'q"\\</script>\'' + "z" * 30
    (data / "brave_token").write_text(weird, encoding="utf-8")
    assert B.ensure_token(8777, data=data, ext_dir=ext) == weird
    assert config_of(ext) == {"port": 8777, "token": weird}
    assert (ext / "config.js").read_text(encoding="utf-8").count("\n") == 1


@pytest.mark.parametrize("raw", [
    pytest.param(b"\xff\xfe\x00\x01\x80garbage" * 4, id="binary-garbage"),
    pytest.param(("c" * 40 + "\r\n").encode("utf-16"), id="utf16-from-powershell"),
    pytest.param(b"\xef\xbb\xbf" + b"d" * 40, id="utf8-with-bom"),
])
def test_ensure_token_recovers_from_a_damaged_token_file(tmp_path, raw):
    data, ext = token_dirs(tmp_path)
    data.mkdir()
    (data / "brave_token").write_bytes(raw)
    tok = B.ensure_token(8777, data=data, ext_dir=ext)
    assert re.fullmatch(r"[A-Za-z0-9_-]{32,}", tok)
    assert config_of(ext)["token"] == tok


def test_ensure_token_rewrites_an_unreadable_config(tmp_path):
    data, ext = token_dirs(tmp_path)
    (ext / "config.js").write_bytes(b"\xff\xfe\x00broken")
    tok = B.ensure_token(8777, data=data, ext_dir=ext)
    assert config_of(ext) == {"port": 8777, "token": tok}


# ======================================================================= BraveLink с фалшиво разширение

TOKEN = "T0ken-" + "k" * 40
ORIGIN = "chrome-extension://" + "a" * 32
_PORTS = itertools.cycle(range(18801, 18831))


def can_bind(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def free_port():
    for _ in range(30):
        port = next(_PORTS)
        if can_bind(port):
            return port
    raise RuntimeError("няма свободен порт между 18801 и 18830")


def stop_link(link):
    """shutdown() + довършване на висящите задачи в спрения цикъл (иначе asyncio мърмори при изход от Python)."""
    thread, loop = getattr(link, "_thread", None), getattr(link, "_loop", None)
    if thread is None or thread.is_alive():
        link.shutdown()
    try:
        if thread is not None:
            thread.join(3)
        if loop is None or loop.is_running() or loop.is_closed():
            return
        tasks = list(asyncio.all_tasks(loop))
        for t in tasks:
            t.cancel()
        if tasks:
            loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
    except Exception:
        pass


def start_link(token=TOKEN):
    """BraveLink на свободен порт от нашия диапазон (18801–18830). Ключът винаги се подава – така истинският
    brave_ext/config.js никога не се пипа."""
    for _ in range(5):
        port = free_port()
        link = B.BraveLink(port=port, token=token)
        try:
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
            return link
        except OSError:
            stop_link(link)
    raise RuntimeError("BraveLink не тръгна на нито един порт")


def echo(ext, msg):
    return {"id": msg["id"], "ok": True, "result": {"cmd": msg["cmd"], "args": msg["args"]}}


class FakeExt:
    """Разширението от другата страна: свързва се като bg.js и отговаря с handler(ext, съобщение) → отговор или None."""

    def __init__(self, port, handler=None, token=TOKEN, origin=ORIGIN):
        self.port, self.handler = port, handler or echo
        self.got = []
        self.ws = None
        self.error = None
        self.opened = threading.Event()
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(token, origin), daemon=True)
        self.thread.start()

    def _run(self, token, origin):
        from websockets.sync.client import connect
        try:
            with connect(f"ws://127.0.0.1:{self.port}/brave?token={token}", additional_headers={"Origin": origin},
                         open_timeout=5, close_timeout=1, max_size=None, proxy=None) as ws:
                self.ws = ws
                self.opened.set()
                for raw in ws:
                    msg = json.loads(raw)
                    self.got.append(msg)
                    out = self.handler(self, msg)
                    if out is not None:
                        ws.send(json.dumps(out))
        except Exception as exc:              # отказана или прекъсната връзка
            self.error = exc
        finally:
            self.closed.set()
            self.opened.set()

    def reply(self, msg, result):
        self.ws.send(json.dumps({"id": msg["id"], "ok": True, "result": result}))

    def close(self):
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass
        self.thread.join(3)


def attach(link, handler=None):
    ext = FakeExt(link.port, handler)
    assert ext.opened.wait(5) and ext.ws is not None, f"фалшивото разширение не се свърза: {ext.error!r}"
    assert wait_until(lambda: link.connected), "връзката не отчете свързаното разширение"
    return ext


@pytest.fixture(scope="module")
def link():
    """Една връзка за целия файл; всеки тест закача свое фалшиво разширение с plug()."""
    lk = start_link()
    yield lk
    stop_link(lk)


@pytest.fixture
def plug(link):
    made = []

    def make(handler=None):
        made.append(attach(link, handler))
        return made[-1]

    yield make
    for ext in made:
        ext.close()
    assert wait_until(lambda: not link.connected), "връзката остана закачена след теста"


@pytest.fixture
def own_link():
    """Отделна връзка за тестовете, които я спират или искат чисто начало."""
    made = []

    def make(**kw):
        made.append(start_link(**kw))
        return made[-1]

    yield make
    for lk in made:
        stop_link(lk)


def handshake(port, query="", origin=ORIGIN, path="/brave"):
    """Опит за свързване с даден ключ и Origin. Връща HTTP статуса; 101 = прието."""
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect
    headers = {} if origin is None else {"Origin": origin}
    try:
        with connect(f"ws://127.0.0.1:{port}{path}{query}", additional_headers=headers, open_timeout=5,
                     close_timeout=1, proxy=None):
            return 101
    except InvalidStatus as exc:
        return exc.response.status_code


@pytest.mark.parametrize("query,origin", [
    pytest.param("?token=wrong-" + "k" * 40, ORIGIN, id="wrong-token"),
    pytest.param("", ORIGIN, id="no-token"),
    pytest.param("?token=", ORIGIN, id="empty-token"),
    pytest.param("?token=" + TOKEN[:-1], ORIGIN, id="token-missing-last-char"),
    pytest.param("?token=" + TOKEN + "k", ORIGIN, id="token-with-extra-char"),
    pytest.param("?token=" + TOKEN.swapcase(), ORIGIN, id="token-swapped-case"),
    pytest.param("?key=" + TOKEN, ORIGIN, id="token-in-other-parameter"),
    pytest.param("?token=wrong&token=" + TOKEN, ORIGIN, id="right-token-is-second"),
    pytest.param("?token=" + TOKEN, "https://evil.example", id="https-site-with-right-token"),
    pytest.param("?token=" + TOKEN, "http://127.0.0.1:8777", id="local-http-page"),
    pytest.param("?token=" + TOKEN, None, id="no-origin"),
    pytest.param("?token=" + TOKEN, "null", id="Origin-null"),
    pytest.param("?token=" + TOKEN, "moz-extension://abcdef", id="other-browser-extension"),
    pytest.param("?token=" + TOKEN, "https://evil.example/chrome-extension://x", id="chrome-extension-in-the-middle"),
    pytest.param("?token=%D0%B3%D1%80%D0%B5%D1%88%D0%B5%D0%BD", ORIGIN, id="non-ascii-token"),
])
def test_handshake_refused_with_403(link, query, origin):
    assert handshake(link.port, query, origin) == 403
    assert not link.connected


@pytest.mark.parametrize("origin", [ORIGIN, "chrome-extension://" + "b" * 32], ids=["our-id", "another-id"])
def test_handshake_accepted_for_an_extension_with_the_token(link, origin):
    """Идентификаторът на разширението се сменя при всяко „Зареди разопаковано“ – важен е ключът."""
    assert handshake(link.port, "?token=" + TOKEN, origin) == 101
    assert wait_until(lambda: not link.connected)


# ---- заявки и отговори

def test_call_sends_id_cmd_args_and_returns_the_result(link, plug):
    ext = plug()
    args = {"id": 7, "url": "https://пример.бг/страница?а=1", "wait": False, "нищо": None,
            "вложено": {"списък": [1, 2.5, "три"]}}
    assert link.call("tabs.navigate", **args) == {"cmd": "tabs.navigate", "args": args}
    (msg,) = ext.got
    assert set(msg) == {"id", "cmd", "args"} and isinstance(msg["id"], int)


def test_call_without_arguments_sends_an_empty_object(link, plug):
    ext = plug()
    link.call("tabs.list")
    assert ext.got[0]["args"] == {}


@pytest.mark.parametrize("value", [{"a": [1, {"б": None}]}, [1, "две", 3.5], "текст с „кавички“ и \\ черта", 0, False,
                                   None, "", [], {}],
                         ids=["object", "list", "text", "zero", "false", "null", "empty-text", "empty-list",
                              "empty-object"])
def test_call_returns_any_json_value_unchanged(link, plug, value):
    plug(lambda ext, msg: {"id": msg["id"], "ok": True, "result": value})
    out = link.call("x")
    assert out == value and type(out) is type(value)


def test_call_ok_reply_without_result_gives_none(link, plug):
    plug(lambda ext, msg: {"id": msg["id"], "ok": True})
    assert link.call("tabs.back") is None


def test_twenty_parallel_calls_get_their_own_answers(link, plug):
    """Отговорите идват разбъркани и със закъснение – всеки чакащ получава своя (по id)."""
    rnd = random.Random(20261216)
    delays = [rnd.uniform(0, 0.15) for _ in range(20)]

    def later(ext, msg):
        n = msg["args"]["n"]
        threading.Timer(delays[n], ext.reply, (msg, {"n": n, "sq": n * n})).start()

    ext = plug(later)
    with ThreadPoolExecutor(20) as pool:
        out = list(pool.map(lambda n: link.call("sq", timeout=5, n=n), range(20)))
    assert out == [{"n": n, "sq": n * n} for n in range(20)]
    assert len({m["id"] for m in ext.got}) == 20
    assert all(m["args"] == {"n": m["args"]["n"]} for m in ext.got)      # timeout не се праща на разширението
    assert not getattr(link, "_pending", None)


def test_parallel_errors_and_results_do_not_mix(link, plug):
    def handler(ext, msg):
        n = msg["args"]["n"]
        if n % 2:
            return {"id": msg["id"], "ok": False, "error": f"грешка {n}"}
        return {"id": msg["id"], "ok": True, "result": n}

    def one(n):
        try:
            return link.call("x", timeout=5, n=n)
        except RuntimeError as exc:
            return str(exc)

    plug(handler)
    with ThreadPoolExecutor(20) as pool:
        out = list(pool.map(one, range(20)))
    assert out == [f"грешка {n}" if n % 2 else n for n in range(20)]


def test_call_ids_never_repeat(link, plug):
    ext = plug()
    for _ in range(5):
        link.call("tabs.list")
    ids = [m["id"] for m in ext.got]
    assert len(set(ids)) == 5 and ids == sorted(ids)


def test_error_reply_raises_runtime_error_with_the_message(link, plug):
    ext = plug(lambda ext, msg: {"id": msg["id"], "ok": False, "error": "No tab with id: 99."})
    with pytest.raises(RuntimeError, match="No tab with id: 99"):
        link.call("tabs.close", id=99)
    assert not getattr(link, "_pending", None)
    ext.handler = echo
    assert link.call("tabs.list")["cmd"] == "tabs.list"          # грешката не разваля връзката


@pytest.mark.parametrize("reply", [{"ok": False}, {"ok": False, "error": ""}, {"ok": False, "error": None}, {},
                                   {"result": "уж резултат"}],
                         ids=["no-text", "empty-text", "null-text", "id-only", "result-without-ok"])
def test_reply_that_is_not_ok_raises_with_some_text(link, plug, reply):
    plug(lambda ext, msg: dict(reply, id=msg["id"]))
    with pytest.raises(RuntimeError) as err:
        link.call("x")
    assert str(err.value).strip()


def test_timeout_raises_and_cleans_the_pending_map(link, plug):
    plug(lambda ext, msg: None)                        # разширението мълчи
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        link.call("page.html", timeout=0.25)
    assert 0.2 <= time.monotonic() - t0 < 2.0
    assert not getattr(link, "_pending", None)
    assert link.connected                              # бавна команда не къса връзката


def test_late_answer_after_a_timeout_is_dropped(link, plug):
    ext = plug(lambda ext, msg: None)
    with pytest.raises(TimeoutError):
        link.call("slow", timeout=0.2)
    late = ext.got[-1]
    ext.handler = echo
    ext.reply(late, "закъснял отговор")
    assert link.call("next")["cmd"] == "next"          # следващата команда получава своя отговор, не закъснелия
    assert link.connected


@pytest.mark.parametrize("frame", [
    "{това не е json",
    json.dumps({"hello": "brave", "version": "1.0.0"}),            # така bg.js се представя при свързване
    json.dumps({"id": 987654, "ok": True, "result": "чужд"}),
    json.dumps({"id": "1", "ok": True, "result": "id като текст"}),
    b"\x00\x01\xff binary",
], ids=["not-json", "hello-from-bg.js", "unknown-id", "string-id", "binary-frame"])
def test_unexpected_frames_are_ignored(link, plug, frame):
    ext = plug()
    ext.ws.send(frame)
    assert link.call("still.alive")["cmd"] == "still.alive"
    assert not ext.closed.is_set()


@pytest.mark.parametrize("frame", ["[1, 2, 3]", "null"], ids=["list", "null"])
def test_server_survives_json_that_is_not_an_object(link, plug, frame):
    """Каквото и да стане с тази връзка, сървърът остава жив и разширението може да се закачи пак."""
    ext = plug()
    ext.ws.send(frame)
    ext.close()
    assert wait_until(lambda: not link.connected)
    plug()
    assert link.call("after")["cmd"] == "after"


def test_big_page_comes_back_intact(link, plug):
    """1 000 000 знака на кирилица (2 MB в UTF-8) – колкото една наистина голяма страница."""
    html = "я" * 1_000_000
    plug(lambda ext, msg: {"id": msg["id"], "ok": True, "result": {"html": html}})
    assert link.call("page.html")["html"] == html


# ---- прекъсвания

def _hang_up(ext, msg):
    ext.ws.close()


def _reset(ext, msg):
    """Рязко прекъсване (RST), без прощален кадър – като убит браузър."""
    sock = ext.ws.socket
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
    sock.close()


@pytest.mark.parametrize("drop", [_hang_up, _reset], ids=["clean-close", "reset"])
def test_disconnect_mid_call_does_not_hang(link, plug, drop):
    plug(drop)
    t0 = time.monotonic()
    with pytest.raises(Exception):
        link.call("page.html", timeout=0.4)
    assert time.monotonic() - t0 < 2.5
    assert wait_until(lambda: not link.connected)
    assert not getattr(link, "_pending", None)
    with pytest.raises(ConnectionError):
        link.call("tabs.list")


def test_disconnect_mid_call_fails_fast(link, plug):
    """Напр. „затвори таба“ на последния таб: Brave се затваря, преди разширението да отговори."""
    plug(_hang_up)
    t0 = time.monotonic()
    with pytest.raises(Exception):
        link.call("tabs.close", timeout=1.2)
    assert time.monotonic() - t0 < 0.6


def test_call_after_the_extension_left_raises_and_reconnect_works(link, plug):
    ext = plug()
    assert link.call("a")["cmd"] == "a"
    ext.close()
    assert wait_until(lambda: not link.connected)
    with pytest.raises(ConnectionError):
        link.call("b")
    plug()
    assert link.call("c")["cmd"] == "c"


def test_second_connection_replaces_the_first(link, plug):
    """Service worker-ът се е рестартирал и се свързва наново – старата връзка се затваря, новата поема командите."""
    old = plug(lambda ext, msg: {"id": msg["id"], "ok": True, "result": "старото"})
    assert link.call("who") == "старото"
    new = plug(lambda ext, msg: {"id": msg["id"], "ok": True, "result": "новото"})
    assert old.closed.wait(3), "старата връзка не беше затворена"
    assert link.connected
    assert link.call("who") == "новото"
    assert len(old.got) == 1 and len(new.got) == 1


def test_plain_http_and_garbage_do_not_hurt_the_server(link, plug):
    """Любопитна програма или страница, която чука на порта без WebSocket: отказ, а разширението после си работи."""
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", link.port, timeout=3)
    conn.request("GET", "/brave?token=" + TOKEN)
    assert conn.getresponse().status == 403            # обикновена заявка няма Origin на разширение
    conn.close()
    with socket.create_connection(("127.0.0.1", link.port), timeout=3) as raw:
        raw.sendall(b"\x00\x01 not http at all\r\n\r\n")
        raw.settimeout(3)
        try:
            raw.recv(4096)                             # сървърът отговаря с грешка или просто затваря
        except OSError:
            pass
    assert not link.connected
    plug()
    assert link.call("alive")["cmd"] == "alive"


def test_call_when_nothing_ever_connected(own_link):
    lk = own_link()
    assert lk.connected is False and lk.connected_once is False
    t0 = time.monotonic()
    with pytest.raises(ConnectionError):
        lk.call("tabs.list")
    assert time.monotonic() - t0 < 0.5


def test_refused_attempts_do_not_count_as_connected(own_link):
    lk = own_link()
    assert handshake(lk.port, "?token=nope") == 403
    assert handshake(lk.port, "?token=" + TOKEN, "https://evil.example") == 403
    assert lk.connected is False and lk.connected_once is False
    ext = attach(lk)
    assert lk.connected_once is True
    ext.close()
    assert wait_until(lambda: not lk.connected)
    assert lk.connected_once is True                   # „свързвала се е поне веднъж“ остава


def test_token_from_the_url_is_decoded_before_comparing(own_link):
    """bg.js праща ключа с encodeURIComponent – ръчно зададен ключ с интервали и знаци също трябва да минава."""
    from urllib.parse import quote
    token = "a+b/c=d e&f?g#h%" + "x" * 24
    lk = own_link(token=token)
    assert handshake(lk.port, "?token=" + quote(token, safe="")) == 101


def _lan_addresses():
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({i[4][0] for i in infos if not i[4][0].startswith("127.")})


def test_listens_on_loopback_only(own_link):
    """Сървърът се вижда само от този компютър – на другите мрежови адреси портът е затворен."""
    lk = own_link()
    others = _lan_addresses()
    if not others:
        pytest.skip("няма друг мрежов адрес освен 127.0.0.1")
    with socket.socket() as s:
        s.settimeout(0.4)
        reachable = s.connect_ex((others[0], lk.port)) == 0
    assert not reachable, "портът се вижда и извън 127.0.0.1"


def test_busy_port_does_not_crash(own_link):
    """Асистентът е пуснат втори път (или друга програма държи порта): без изключение, просто няма връзка."""
    first = own_link()
    t0 = time.monotonic()
    second = B.BraveLink(port=first.port, token=TOKEN)
    try:
        assert time.monotonic() - t0 < 4
        assert second.connected is False
        with pytest.raises(ConnectionError):
            second.call("tabs.list")
        ext = attach(first)                            # първата продължава да работи
        assert first.call("ok")["cmd"] == "ok" and second.connected is False
        ext.close()
        assert wait_until(lambda: not first.connected)
    finally:
        stop_link(second)


def test_shutdown_is_quick_and_frees_the_port(own_link):
    lk = own_link()
    ext = attach(lk)
    assert lk.call("x")["cmd"] == "x"
    t0 = time.monotonic()
    lk.shutdown()
    assert time.monotonic() - t0 < 2
    assert wait_until(lambda: can_bind(lk.port)), "портът остана зает след shutdown()"
    stop_link(lk)
    ext.close()
    again = B.BraveLink(port=lk.port, token=TOKEN)     # следващото пускане слуша на същия порт веднага
    try:
        ext2 = attach(again)
        assert again.call("y")["cmd"] == "y"
        ext2.close()
    finally:
        stop_link(again)


def test_shutdown_without_any_connection(own_link):
    lk = own_link()
    t0 = time.monotonic()
    lk.shutdown()
    assert time.monotonic() - t0 < 2
    assert wait_until(lambda: can_bind(lk.port))


def test_shutdown_closes_the_connection(own_link):
    """Гонка е – в единични случаи връзката успява да се затвори, затова проверяваме осем пъти подред."""
    for _ in range(8):
        lk = own_link()
        ext = attach(lk)
        lk.shutdown()
        told = ext.closed.wait(0.3)
        still_connected = lk.connected
        stop_link(lk)
        ext.close()
        assert told, "разширението не разбра, че връзката е спряна"
        assert not still_connected, "след shutdown() връзката още се води свързана"


def test_explicit_token_never_calls_ensure_token(monkeypatch, own_link):
    """Тестовете (и всеки, който подава ключ) не пипат истинския brave_ext/config.js."""
    def boom(*a, **k):
        raise AssertionError("ensure_token не бива да се вика, когато ключът е подаден")

    monkeypatch.setattr(B, "ensure_token", boom)
    lk = own_link()
    assert lk.token == TOKEN and handshake(lk.port, "?token=" + TOKEN) == 101


def test_default_token_is_written_for_the_extension(monkeypatch, tmp_path):
    """Без подаден ключ BraveLink го взима от ensure_token за своя порт – и го записва в config.js на разширението."""
    data, ext_dir = token_dirs(tmp_path)
    real = B.ensure_token
    monkeypatch.setattr(B, "DATA", data)               # двойна защита: и да се извика истинската функция
    monkeypatch.setattr(B, "EXT_DIR", ext_dir)         # с подразбиранията, пак пише само във временната папка
    monkeypatch.setattr(B, "ensure_token", lambda port, *a, **k: real(port, data=data, ext_dir=ext_dir))
    port = free_port()
    lk = B.BraveLink(port=port)
    try:
        assert config_of(ext_dir) == {"port": port, "token": lk.token}
        assert handshake(port, "?token=" + lk.token) == 101
    finally:
        stop_link(lk)


# ======================================================================= browser.py – чистите части

@pytest.mark.parametrize("links,expected", [
    pytest.param([], [], id="empty-page"),
    pytest.param([{"href": "https://a.bg/1", "title": "Първи"}, {"href": "https://b.bg/2", "title": "Втори"},
                  {"href": "https://c.bg/3", "title": "Трети"}],
                 [{"title": "Първи", "url": "https://a.bg/1"}, {"title": "Втори", "url": "https://b.bg/2"},
                  {"title": "Трети", "url": "https://c.bg/3"}], id="order-kept"),
    pytest.param([{"href": "https://a.bg/1", "title": "Статия"}, {"href": "https://a.bg/1#komentari", "title": "Коментари"}],
                 [{"title": "Статия", "url": "https://a.bg/1"}], id="same-page-with-fragment"),
    pytest.param([{"href": "https://a.bg/1#chast-2", "title": "Втора част"}, {"href": "https://a.bg/1", "title": "Статия"}],
                 [{"title": "Втора част", "url": "https://a.bg/1#chast-2"}], id="fragment-first"),
    pytest.param([{"href": "https://a.bg/1?p=1", "title": "Страница 1"},
                  {"href": "https://a.bg/1?p=2", "title": "Страница 2"}],
                 [{"title": "Страница 1", "url": "https://a.bg/1?p=1"},
                  {"title": "Страница 2", "url": "https://a.bg/1?p=2"}], id="different-query-strings"),
    pytest.param([{"href": "https://a.bg/1", "title": "Заглавие"},
                  {"href": "https://a.bg/1", "title": "Същото с друго име"}],
                 [{"title": "Заглавие", "url": "https://a.bg/1"}], id="same-url-twice"),
    pytest.param([{"href": h, "title": "Гугъл"} for h in (
        "https://www.google.com/search?q=x", "https://google.com", "https://www.google.bg/preferences",
        "https://accounts.google.com/ServiceLogin", "https://support.google.com/websearch", "https://maps.google.bg/",
        "https://translate.google.com/translate?u=https://a.bg", "https://webcache.googleusercontent.com/search?q=cache:x",
        "https://lh3.googleusercontent.com/img", "https://encrypted-tbn0.gstatic.com/images?q=x")],
                 [], id="google-owned-hosts"),
    pytest.param([{"href": "https://www.google.com/url?q=https://a.bg/1&sa=U", "title": "Пренасочване"}], [],
                 id="google-redirect"),
    pytest.param([{"href": "https://a.bg/1", "title": ""}, {"href": "https://a.bg/2", "title": "   \n\t"},
                  {"href": "https://a.bg/3", "title": None}, {"href": "https://a.bg/4"}], [], id="no-title"),
    pytest.param([{"href": "", "title": "Празен"}, {"href": None, "title": "Няма"}, {"title": "Липсва"}, {}], [],
                 id="no-href"),
    pytest.param([{"href": h, "title": "Не е уеб"} for h in (
        "javascript:void(0)", "mailto:a@b.bg", "ftp://a.bg/f", "chrome://settings", "about:blank",
        "data:text/html,<p>x</p>", "/relative/path", "#top")], [], id="non-http-schemes"),
    pytest.param([{"href": "  https://a.bg/1  ", "title": "\n Първи \t резултат\xa0тук  "}],
                 [{"title": "Първи резултат тук", "url": "https://a.bg/1"}], id="whitespace-normalised"),
    pytest.param([{"href": "https://www.youtube.com/watch?v=1", "title": "Видео"},
                  {"href": "https://bg.wikipedia.org/wiki/%D0%9F", "title": "Уикипедия"},
                  {"href": "http://star-sait.bg/", "title": "Без https"}],
                 [{"title": "Видео", "url": "https://www.youtube.com/watch?v=1"},
                  {"title": "Уикипедия", "url": "https://bg.wikipedia.org/wiki/%D0%9F"},
                  {"title": "Без https", "url": "http://star-sait.bg/"}], id="youtube-wikipedia-and-http-kept"),
    pytest.param([{"href": "https://пример.бг/страница", "title": "Кирилски адрес"}],
                 [{"title": "Кирилски адрес", "url": "https://пример.бг/страница"}], id="cyrillic-url"),
    pytest.param([{"href": "https://a.bg/1", "title": "С излишни полета", "rank": 1, "snippet": "…"}],
                 [{"title": "С излишни полета", "url": "https://a.bg/1"}], id="only-title-and-url"),
    pytest.param([{"href": f"https://s{i}.bg/", "title": f"Резултат {i}"} for i in range(30)],
                 [{"title": f"Резултат {i}", "url": f"https://s{i}.bg/"} for i in range(30)], id="thirty-results"),
    pytest.param([{"href": "https://translate.yandex.com/", "title": "Яндекс Преводач"},
                  {"href": "https://a.bg/1", "title": "Друг"}],
                 [{"title": "Яндекс Преводач", "url": "https://translate.yandex.com/"},
                  {"title": "Друг", "url": "https://a.bg/1"}], id="foreign-translate-host"),
])
def test_google_results_from_links(links, expected):
    assert W.google_results_from_links(links) == expected


_HREFS = ["https://a.bg/1", "https://a.bg/1#x", "https://a.bg/2?q=1", "https://b.bg/", " https://c.bg/3 ",
          "https://www.google.com/search?q=1", "https://accounts.google.com/x", "https://www.google.bg/",
          "https://lh3.googleusercontent.com/i", "https://www.gstatic.com/x", "javascript:void(0)", "", "/rel",
          "https://bg.wikipedia.org/wiki/A", "https://www.youtube.com/watch?v=1", "mailto:a@b.bg"]
_GOOGLE = ("google.com", "google.bg", "googleusercontent.com", "gstatic.com")
_LINKS = st.lists(st.fixed_dictionaries({"href": st.sampled_from(_HREFS),
                                         "title": st.sampled_from(["Първи", "  Втори \n ред ", "", "   ", "Трети"])}),
                  max_size=12)


@HYP
@given(_LINKS)
def test_google_results_invariants(links):
    out = W.google_results_from_links(links)
    pages = [r["url"].split("#")[0] for r in out]
    assert len(pages) == len(set(pages))                                  # всяка страница най-много веднъж
    for r in out:
        assert set(r) == {"title", "url"}
        assert r["url"].startswith(("http://", "https://")) and r["url"] == r["url"].strip()
        assert r["title"] and r["title"] == " ".join(r["title"].split())
        assert not urlsplit(r["url"]).hostname.endswith(_GOOGLE)
    order = [a["href"].strip() for a in links]
    positions = [order.index(r["url"]) for r in out]
    assert positions == sorted(positions)                                 # в реда на страницата
    for a in links:                                                       # и нищо истинско не се губи
        href = a["href"].strip()
        if href.startswith("http") and a["title"].strip() and not urlsplit(href).hostname.endswith(_GOOGLE):
            assert href.split("#")[0] in pages


@pytest.mark.parametrize("url,blocked", [
    ("https://www.google.com/sorry/index?continue=https://www.google.com/search%3Fq%3Dx&q=EgQ", True),
    ("https://www.google.bg/sorry/index?continue=x", True),
    ("https://ipv4.google.com/sorry/index?continue=x", True),
    ("https://www.google.com/sorry", True),
    ("https://www.google.com/search?q=sorry", False),
    ("https://www.google.com/search?q=%2Fsorry%2F", False),
    ("https://www.youtube.com/results?search_query=sorry", False),
    ("https://genius.com/Justin-bieber-sorry-lyrics", False),
    ("https://bg.wikipedia.org/wiki/Sorry", False),
    ("", False),
    (None, False),
])
def test_is_blocked_url(url, blocked):
    assert W.is_blocked_url(url) is blocked


# ---- extract_article. Всеки текст тук се извлича само веднъж (виж теста за повторното четене по-долу).

NEWS = """<!doctype html><html lang="bg"><head><meta charset="utf-8"><title>Снегът блокира прохода Шипка – Новини</title>
<style>.menu{color:red} body{font-family:Arial}</style>
<script>window.dataLayer = window.dataLayer || []; var tracker = "ТАЕН_СКРИПТ_В_ГЛАВАТА";</script></head><body>
<header><div class="logo">Новини БГ</div><nav class="menu"><ul><li><a href="/">Начало</a></li>
<li><a href="/bulgaria">България</a></li><li><a href="/sviat">Свят</a></li><li><a href="/sport">Спорт</a></li>
<li><a href="/abonament">Абонамент</a></li></ul></nav></header>
<main><article><h1>Снегът блокира прохода Шипка</h1>
<p>Обилният снеговалеж през нощта затвори прохода Шипка за всички превозни средства, съобщиха от пътното управление.</p>
<p>Над четиридесет снегорина работят по разчистването на пътя, но силният вятър навява преспи и видимостта е малка.</p>
<p>Шофьорите се насочват по обходния маршрут през прохода на Републиката, където движението е бавно, но не е спирано.</p>
<p>Синоптиците очакват снеговалежът да отслабне следобед, а температурите да паднат до минус десет градуса.</p>
</article><aside class="related"><h3>Още по темата</h3><ul><li><a href="/1">Жълт код за сняг в десет области</a></li>
<li><a href="/2">Затвориха училищата в Габрово</a></li></ul></aside></main>
<footer><p>© 2026 Новини БГ ЕООД. Всички права запазени.</p><a href="/reklama">Реклама</a>
<a href="/biskvitki">Политика за бисквитките</a></footer><script>console.log("СКРИПТ_В_КРАЯ");</script></body></html>"""

BLOG = """<html><head><title>My first mechanical keyboard | Dev diary</title></head><body>
<div id="sidebar"><h4>About me</h4><p>I write about hardware.</p><h4>Archive</h4><ul><li><a href="/2025">2025</a></li>
<li><a href="/2024">2024</a></li></ul></div>
<div class="post"><h2 class="post-title">My first mechanical keyboard</h2><div class="post-meta">Posted on March 3</div>
<div class="post-body"><p>Last month I finally built my first mechanical keyboard, and it took a whole weekend of soldering.</p>
<p>The kit came with a hot-swap board, so in theory no soldering was needed, but two of the sockets were loose.</p>
<p>I picked linear switches because I type a lot and the tactile ones made my fingers tired after an hour of work.</p>
<p>If you plan to build one yourself, buy a switch puller and test every single socket before you put the plate on.</p>
</div></div><div class="comments"><h3>3 comments</h3><p>Nice build, which keycaps are those?</p></div>
<div class="footer">Powered by BlogEngine. Theme by Someone.</div></body></html>"""

ENGLISH = """<html lang="en"><head><title>Compiler 2.0 released</title></head><body>
<div class="navbar"><a href="/">Home</a><a href="/blog">Blog</a><a href="/docs">Docs</a></div>
<div class="content"><h1>Compiler 2.0 released</h1>
<p>The team is happy to announce a new major version of the compiler after a long stabilisation period.</p>
<p>This release keeps full backwards compatibility with existing packages while removing several deprecated items.</p>
<p>Build times are improved by roughly thirty percent on large workspaces thanks to the new parallel front end.</p></div>
<div class="cookie-banner">We use cookies to improve your experience. <button>Accept all</button></div></body></html>"""

TABLE = """<html><head><title>Разписание</title></head><body><article><h1>Ново разписание на влаковете</h1>
<p>От понеделник влиза в сила новото разписание на влаковете между София и Пловдив, съобщиха от железниците.</p>
<table><tr><th>Влак</th><th>Тръгва</th><th>Пристига</th></tr><tr><td>БВ 8611</td><td>06:30</td><td>09:05</td></tr>
<tr><td>КПВ 10113</td><td>07:45</td><td>10:58</td></tr></table>
<p>Билети се продават на гарите и онлайн, а пътуващите с велосипед трябва да запазят място предварително.</p>
<p>Очаква се новите мотриси да съкратят времето за пътуване между двата града с около петнадесет минути.</p>
</article></body></html>"""

SCRIPTS = """<html><head><title>Скриптове</title><style>p{color:blue} .x::after{content:"СТИЛ_В_ГЛАВАТА"}</style></head><body>
<article><p>Първият абзац на тази статия е напълно нормален текст, който трябва да бъде прочетен на глас от асистента.</p>
<script>var secret = "СКРИПТ_В_СТАТИЯТА"; document.write("<p>ВМЪКНАТ_ОТ_СКРИПТ</p>");</script>
<p>Вторият абзац идва след скрипта и също трябва да бъде извлечен, без нищо от кода между двата абзаца.</p>
<noscript>Включете JavaScript, за да видите тази страница.</noscript><style>.inline{display:none}</style>
<p>Третият абзац завършва статията с още малко текст, за да е достатъчно дълга за извличане.</p></article></body></html>"""

ENTITIES = """<html><head><title>Знаци</title></head><body><article>
<p>Цената е 5&nbsp;лв &amp; включва &laquo;доставка&raquo; &ndash; до 3 дни &#8212; каза &quot;продавачът&quot; пред медиите вчера.</p>
<p>Втори абзац със знаците &lt;b&gt; и &copy; 2026, за да се види дали кодовете стават нормални знаци в текста.</p>
</article></body></html>"""

COMMENTS = """<html><body><article><h1>Заглавие на статията с коментари</h1>
<p>Основният текст на статията с коментари е тук и е достатъчно дълъг, за да бъде разпознат като съдържание.</p>
<p>Втори абзац от основния текст на статията с коментари, който допълва първия с още подробности по темата.</p>
</article><section id="comments" class="comments"><h2>Коментари</h2>
<div class="comment"><p class="comment-content">КОМЕНТАР_ЕДНО: напълно съм несъгласен с автора!</p></div>
<div class="comment"><p class="comment-content">КОМЕНТАР_ДВЕ: страхотна статия, благодаря.</p></div></section></body></html>"""

LISTS = """<html><body><article><h1>Продукти за гофрети</h1>
<p>За да приготвите гофрети за четирима души, ще ви трябват следните продукти от най-близкия магазин.</p>
<ul><li>три яйца</li><li>чаша прясно мляко</li><li>двеста и петдесет грама брашно</li><li>щипка сол</li></ul>
<p>Смесете всичко в купа и оставете сместа да почине десет минути, преди да я сипете в уреда за гофрети.</p>
</article></body></html>"""

BROKEN = ("<html><body><article><p>Незатворен абзац с достатъчно дълъг текст, за да го вземе извличането като "
          "съдържание на счупената страница.<p>Втори абзац, също незатворен, пак с достатъчно текст вътре за "
          "извличането от счупената страница.</article>")

TEXT_FILE = ("<html><head><meta name=\"color-scheme\" content=\"light dark\"></head><body>"
             "<pre style=\"word-wrap: break-word; white-space: pre-wrap;\">Това е обикновен текстов файл, отворен в "
             "браузъра, с няколко дълги реда текст за четене на глас.\nВтори ред на текстовия файл, който също е "
             "достатъчно дълъг, за да се смята за съдържание.\n</pre></body></html>")


@pytest.mark.parametrize("html,url,has,lacks", [
    pytest.param(NEWS, "https://novini.example/shipka",
                 ["Снегът блокира прохода Шипка", "Над четиридесет снегорина", "минус десет градуса"],
                 ["Абонамент", "Всички права запазени", "Политика за бисквитките", "Жълт код", "ТАЕН_СКРИПТ",
                  "СКРИПТ_В_КРАЯ", "font-family", "dataLayer"], id="news-with-menu-and-footer"),
    pytest.param(BLOG, "https://blog.example/keyboard",
                 ["finally built my first mechanical keyboard", "buy a switch puller"],
                 ["Archive", "About me", "Nice build", "Powered by BlogEngine"], id="blog-div-only"),
    pytest.param(ENGLISH, "", ["happy to announce a new major version", "roughly thirty percent"],
                 ["We use cookies", "Accept all", "Docs"], id="english-with-cookie-banner"),
    pytest.param(TABLE, "https://bdz.example/razpisanie",
                 ["новото разписание на влаковете", "Билети се продават", "петнадесет минути"],
                 ["БВ 8611", "06:30", "Пристига"], id="table-skipped"),
    pytest.param(SCRIPTS, "", ["Първият абзац на тази статия", "Вторият абзац идва след скрипта", "Третият абзац"],
                 ["СКРИПТ_В_СТАТИЯТА", "ВМЪКНАТ_ОТ_СКРИПТ", "СТИЛ_В_ГЛАВАТА", "document.write", "display:none",
                  "Включете JavaScript"], id="scripts-and-styles"),
    pytest.param(ENTITIES, "", ["лв & включва «доставка» – до 3 дни — каза \"продавачът\"", "<b> и © 2026"],
                 ["&amp;", "&nbsp;", "&laquo;", "&#8212;"], id="cyrillic-and-entities"),
    pytest.param(COMMENTS, "", ["Основният текст на статията с коментари", "Втори абзац от основния текст"],
                 ["КОМЕНТАР_ЕДНО", "КОМЕНТАР_ДВЕ"], id="comments-skipped"),
    pytest.param(LISTS, "", ["следните продукти", "три яйца", "щипка сол", "оставете сместа да почине"], ["<li>"],
                 id="list-items"),
    pytest.param(BROKEN, "", ["Незатворен абзац", "Втори абзац, също незатворен"], ["<p>", "</article>"],
                 id="broken-html"),
    pytest.param(TEXT_FILE, "https://raw.example/readme.txt", ["обикновен текстов файл", "Втори ред на текстовия файл"],
                 ["<pre", "word-wrap"], id="text-file-in-browser"),
])
def test_extract_article(html, url, has, lacks):
    text = W.extract_article(html, url)
    for piece in has:
        assert piece in text
    for piece in lacks:
        assert piece not in text
    assert text == text.strip()


def test_extract_article_page_with_only_navigation_has_nothing_to_read():
    """Портал само с меню: под 80 знака асистентът казва „не намирам текст за четене“, вместо да чете менюто."""
    html = """<html><head><title>Портал</title></head><body><nav><ul><li><a href="/a">Начало</a></li>
<li><a href="/b">Новини</a></li><li><a href="/c">Спорт</a></li><li><a href="/d">Контакти</a></li>
<li><a href="/e">За нас</a></li><li><a href="/f">Вход</a></li></ul></nav>
<footer><a href="/g">Общи условия</a></footer></body></html>"""
    assert len(W.extract_article(html)) < 80


def test_extract_article_very_long_page_is_complete():
    paragraphs = 1500
    html = "<html><head><title>Дълга</title></head><body><article><h1>Много дълга статия</h1>" + "".join(
        f"<p>Абзац номер {i} от дългата статия проверява дали извличането се справя с наистина голям текст.</p>"
        for i in range(paragraphs)) + "</article></body></html>"
    t0 = time.monotonic()
    text = W.extract_article(html, "https://dylga.example/statia")
    assert time.monotonic() - t0 < 10
    assert text.count("от дългата статия") == paragraphs
    assert "Абзац номер 0 от" in text and f"Абзац номер {paragraphs - 1} от" in text


@pytest.mark.parametrize("html", ["", "   \n\t ", "<html><head><title>Празна</title></head><body></body></html>",
                                  "<html><body><img src='снимка.png' alt=''><video src='клип.mp4'></video></body></html>"],
                         ids=["empty-string", "whitespace", "empty-body", "image-and-video-only"])
def test_extract_article_nothing_to_extract(html):
    assert W.extract_article(html, "https://prazna.example/") == ""


def test_extract_article_repeated_paragraph_is_read_once():
    """Един и същ абзац десет пъти в страницата (реклама, повторен увод) не се чете десет пъти."""
    html = "<html><body><article>" + (
        "<p>Този рекламен абзац се повтаря на много места в страницата и не бива да се чете отново и отново "
        "на глас.</p>") * 10 + (
        "<p>А това изречение е единствено и стои в края на статията с повторения, затова трябва да остане.</p>"
        "</article></body></html>")
    text = W.extract_article(html)
    assert text.count("рекламен абзац") == 1 and "единствено и стои в края" in text


def test_extract_article_is_repeatable():
    html = article_html("за проверка на повторяемостта")
    lengths = [len(W.extract_article(html, "https://primer.example/statia")) for _ in range(6)]
    assert lengths[0] > 150
    assert lengths == [lengths[0]] * 6



def run_async(coro):
    """Като asyncio.run, но със собствен цикъл – без да пипа текущия цикъл на нишката (заради другите тестове)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---- Browser без истински Chrome: само логиката, която не пипа браузъра

@pytest.fixture
def chromeless(tmp_path):
    b = W.Browser("chrome", profile=tmp_path / "profile", headless=True)
    b.opened = []
    b.open = lambda url=None: b.opened.append(url) or (url or "")       # никога не пускаме истински Chrome
    yield b
    b.shutdown()


def test_browser_object_starts_closed_and_touches_nothing(chromeless, tmp_path):
    assert chromeless.is_open is False and chromeless.results == []
    assert chromeless.current_url() == ""
    assert not (tmp_path / "profile").exists()         # профилът се прави чак при първото отваряне


@pytest.mark.parametrize("n,index", [(1, 0), (2, 1), (-1, 1), (0, None), (3, None), (-2, None)])
def test_browser_open_result_bounds(chromeless, n, index):
    chromeless.results = [{"title": "а", "url": "https://a.example/1"}, {"title": "б", "url": "https://b.example/2"}]
    item = chromeless.open_result(n)
    if index is None:
        assert item is None and chromeless.opened == []
    else:
        assert item == chromeless.results[index] and chromeless.opened == [item["url"]]


def test_browser_open_result_without_results(chromeless):
    assert chromeless.open_result(1) is None and chromeless.open_result(-1) is None
    assert chromeless.opened == []


def test_browser_close_and_shutdown_without_ever_opening(tmp_path):
    b = W.Browser("chrome", profile=tmp_path / "profile", headless=True)
    t0 = time.monotonic()
    b.close()
    b.shutdown()
    assert time.monotonic() - t0 < 5
    assert b.is_open is False and not (tmp_path / "profile").exists()


# ======================================================================= brave_ext/ – проверки по текста на файловете

def ext_text(name):
    return (EXT_DIR / name).read_text(encoding="utf-8")


def sent_commands():
    """Командите, които brave.py праща на разширението: {име: {имена на аргументи}} – от самия код."""
    tree = ast.parse((ROOT / "pixie" / "brave.py").read_text(encoding="utf-8"))
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "call" \
                and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            names = {k.arg for k in node.keywords if k.arg and k.arg != "timeout"}
            out.setdefault(node.args[0].value, set()).update(names)
    return out


def bg_commands():
    """Таблицата COMMANDS в bg.js: {име: текстът на функцията}."""
    src = ext_text("bg.js")
    table = src[src.index("const COMMANDS"):]
    heads = list(re.finditer(r'async\s+"([\w.]+)"\s*\(', table))
    return {m.group(1): table[m.start():heads[i + 1].start() if i + 1 < len(heads) else len(table)]
            for i, m in enumerate(heads)}


try:
    SENT, BG = sent_commands(), bg_commands()
except Exception:                                      # липсващ или неразбираем файл → тестовете по-долу го казват
    SENT, BG = {}, {}


def test_command_tables_were_parsed():
    assert len(SENT) >= 10 and len(BG) >= 10, "не успях да прочета командите от brave.py / bg.js"


@pytest.mark.parametrize("cmd", sorted(SENT) or ["no-commands-parsed"])
def test_command_sent_by_brave_py_is_handled_by_bg_js(cmd):
    """Всяка команда, която brave.py праща, я има в bg.js – и bg.js чете всеки аргумент, който ѝ се подава."""
    assert cmd in BG, f"brave.py праща „{cmd}“, а в COMMANDS на bg.js я няма"
    body = BG[cmd]
    head = body[:body.index(")") + 1]
    for name in sorted(SENT[cmd]):
        reads = re.search(rf"\bargs\.{name}\b", body) or re.search(rf"[{{,]\s*{name}\b", head) \
            or (name == "id" and "tabOf(args)" in body)
        assert reads, f"bg.js не чете аргумента „{name}“ на „{cmd}“"


def test_bg_js_has_no_commands_that_nobody_sends():
    assert sorted(set(BG) - set(SENT)) == []


@pytest.fixture(scope="module")
def manifest():
    return json.loads(ext_text("manifest.json"))


def test_manifest_is_mv3_with_a_plain_service_worker(manifest):
    assert manifest["manifest_version"] == 3
    assert manifest["background"] == {"service_worker": "bg.js"}       # без "type": "module" – bg.js ползва importScripts
    assert (EXT_DIR / "bg.js").is_file()
    assert re.fullmatch(r"\d+(\.\d+){0,3}", manifest["version"])
    assert manifest["name"].strip() and manifest["description"].strip()
    assert int(manifest["minimum_chrome_version"]) >= 116              # от 116 отвореният WebSocket държи worker-а буден


def test_manifest_icons_exist_and_are_png(manifest):
    assert manifest["icons"]
    for size, name in manifest["icons"].items():
        data = (EXT_DIR / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", name
        width, height = struct.unpack(">II", data[16:24])
        assert width == height and width >= int(size), f"{name}: {width}x{height}, а е обявена за {size}"


# API-та на chrome.*, за които се иска разрешение в манифеста (windows и runtime не искат)
NEEDS_PERMISSION = {"tabs", "scripting", "alarms", "storage", "cookies", "history", "downloads", "bookmarks",
                    "webRequest", "webNavigation", "notifications", "nativeMessaging", "debugger", "management",
                    "tabGroups", "sessions", "topSites", "identity", "declarativeNetRequest", "offscreen",
                    "contextMenus", "idle", "power", "proxy", "privacy", "browsingData", "pageCapture", "tabCapture",
                    "desktopCapture", "tts", "search", "contentSettings", "sidePanel", "clipboard"}


def used_chrome_apis():
    return set(re.findall(r"\bchrome\.(\w+)\b", ext_text("bg.js")))


def test_manifest_declares_every_permission_bg_js_needs(manifest):
    needed = used_chrome_apis() & NEEDS_PERMISSION
    assert {"tabs", "scripting", "alarms"} <= needed                   # разборът на bg.js работи
    assert needed <= set(manifest["permissions"])


def test_manifest_has_no_unneeded_permissions(manifest):
    assert sorted(set(manifest["permissions"]) - (used_chrome_apis() & NEEDS_PERMISSION)) == []


def test_manifest_host_permissions_and_risky_keys(manifest):
    """Достъп до страниците ѝ трябва (четене, звук на видеото) – но нищо, което пуска чужд код или чужди връзки."""
    assert manifest["host_permissions"] == ["<all_urls>"]
    for key in ("content_scripts", "externally_connectable", "web_accessible_resources", "content_security_policy",
                "update_url", "optional_permissions", "optional_host_permissions", "sandbox", "oauth2"):
        assert key not in manifest, f"неочакван ключ в манифеста: {key}"
    assert set(manifest) <= {"manifest_version", "name", "short_name", "version", "description",
                             "minimum_chrome_version", "permissions", "host_permissions", "background", "icons"}


def test_extension_folder_has_only_the_expected_code():
    scripts = {p.name for p in EXT_DIR.iterdir() if p.suffix.lower() in (".js", ".mjs", ".html", ".htm", ".wasm")}
    assert scripts <= {"bg.js", "config.js"} and "bg.js" in scripts
    assert re.findall(r"importScripts\s*\(([^)]*)\)", ext_text("bg.js")) == ['"config.js"']


def test_bg_js_connects_only_to_loopback():
    src = ext_text("bg.js")
    sockets = re.findall(r"new\s+WebSocket\s*\(\s*[`\"']([^`\"']*)", src)
    assert sockets and all(s.startswith("ws://127.0.0.1:") for s in sockets)
    urls = re.findall(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'`)]+", src)
    assert urls and all(u.startswith("ws://127.0.0.1") for u in urls), urls       # и в коментарите няма чужди адреси
    assert "localhost" not in src and "0.0.0.0" not in src


def test_manifest_has_no_urls():
    assert re.findall(r"[A-Za-z][A-Za-z0-9+.-]*://", ext_text("manifest.json")) == []


FORBIDDEN_JS = {
    "eval": r"\beval\s*\(",
    "new Function": r"\bnew\s+Function\b|\bFunction\s*\(",
    "string timer": r"\bset(?:Timeout|Interval)\s*\(\s*[\"'`]",
    "fetch": r"\bfetch\s*\(",
    "XMLHttpRequest": r"XMLHttpRequest",
    "sendBeacon": r"sendBeacon",
    "EventSource": r"\bEventSource\b",
    "dynamic import": r"\bimport\s*\(",
    "document.write": r"document\.write",
    "sensitive APIs": r"chrome\.(?:cookies|history|downloads|webRequest|debugger|nativeMessaging|management|"
                        r"bookmarks|identity|browsingData|proxy|privacy)\b",
}


@pytest.mark.parametrize("what", sorted(FORBIDDEN_JS))
def test_bg_js_has_no_remote_or_dynamic_code(what):
    """Никакъв код отвън и никакви заявки към интернет – само WebSocket-ът до асистента."""
    src = ext_text("bg.js")
    assert "new WebSocket" in src                                       # четем правилния файл
    assert re.findall(FORBIDDEN_JS[what], src) == []


def _real_config_is_well_formed():
    """Без да показваме съдържанието (вътре е истинският ключ)."""
    m = re.fullmatch(r"self\.PIXIE_CFG = (\{.*\});\n", ext_text("config.js"))
    if not m:
        return False
    try:
        cfg = json.loads(m.group(1))
    except ValueError:
        return False
    return set(cfg) == {"port", "token"} and isinstance(cfg["port"], int) and 1024 <= cfg["port"] <= 65535 \
        and isinstance(cfg["token"], str) and len(cfg["token"]) >= 32


def test_generated_config_js_is_well_formed():
    """config.js го пише ensure_token при пускане на асистента; ако го има – да е във вида, който bg.js очаква."""
    if not (EXT_DIR / "config.js").exists():
        pytest.skip("config.js още не е създаден (асистентът не е пускан)")
    assert _real_config_is_well_formed(), "brave_ext/config.js не е във вида self.PIXIE_CFG = {port, token}"


# ======================================================================= bg.js в node (vm), без браузър

# Малка „лаборатория“ за bg.js: зарежда файла в изолиран vm контекст с фалшиви chrome.*, WebSocket и таймери и
# изиграва сценарии – все едно асистентът праща команди. Функциите, които bg.js инжектира в страницата, се
# изпълняват в ОТДЕЛЕН контекст с фалшив document (както в истинския браузър – без достъп до променливите на bg.js).
# Връща JSON с наблюденията; очакванията са в тестовете по-долу.
HARNESS_JS = r""""use strict";
// Пуска brave_ext/bg.js в изолиран vm контекст с фалшиви chrome.*, WebSocket и таймери (без браузър, без мрежа).
const vm = require("vm");
const fs = require("fs");
const SRC = fs.readFileSync(process.argv[2], "utf8");
const TOKEN = process.argv[3] || "token";
const tick = () => new Promise((r) => setImmediate(r));
const clone = (o) => JSON.parse(JSON.stringify(o));

function makePage(page) {
  page.calls = [];
  page.timeouts = 0;
  const calls = page.calls;
  let player = null;
  if (page.player) {
    const st = page.player;
    player = {
      setVolume: (v) => { calls.push(["setVolume", v]); st.vol = v; },
      getVolume: () => st.vol,
      unMute: () => { calls.push(["unMute"]); st.muted = false; },
      mute: () => { calls.push(["mute"]); st.muted = true; },
      pauseVideo: () => { calls.push(["pauseVideo"]); if (page.video) page.video.paused = true; },
      playVideo: () => { calls.push(["playVideo"]); if (page.video) page.video.paused = false; },
      nextVideo: () => { calls.push(["nextVideo"]); },
      previousVideo: () => { calls.push(["previousVideo"]); },
    };
  }
  let video = null;
  if (page.video) {
    const st = page.video;
    video = {
      get paused() { return st.paused; },
      get volume() { return st.volume; }, set volume(v) { calls.push(["video.volume", v]); st.volume = v; },
      get muted() { return st.muted; }, set muted(v) { calls.push(["video.muted", v]); st.muted = v; },
      get currentTime() { return st.currentTime; }, set currentTime(v) { calls.push(["video.currentTime", v]); st.currentTime = v; },
      play: () => { calls.push(["video.play"]); st.paused = false; },
      pause: () => { calls.push(["video.pause"]); st.paused = true; },
    };
  }
  let titleTries = 0;
  const document = {
    getElementById: (id) => (id === "movie_player" ? player : null),
    querySelector: (sel) => {
      if (sel === "video") return video;
      if (sel === ".ytp-next-button") return page.nextButton ? { click: () => calls.push(["nextButton.click"]) } : null;
      if (sel.indexOf("a#video-title") >= 0) {
        titleTries++;
        if (page.firstVideoAfter !== undefined && titleTries > page.firstVideoAfter) return { click: () => calls.push(["title.click"]) };
        return null;
      }
      return null;
    },
    querySelectorAll: (sel) => (sel === "a" ? (page.anchors || []).map((a) => ({
      href: a.href,
      querySelector: (s) => (s === "h3" && a.h3 !== undefined ? { innerText: a.h3 } : null),
    })) : []),
    documentElement: { outerHTML: page.html === undefined ? "<html></html>" : page.html },
    body: { scrollHeight: 5000 },
  };
  const window = { scrollTo: (o) => calls.push(["scrollTo", o]), scrollBy: (o) => calls.push(["scrollBy", o]) };
  const history = { back: () => calls.push(["history.back"]) };
  page.ctx = vm.createContext({ document, window, history, innerHeight: 1000,
                                setTimeout: (fn) => { page.timeouts++; setImmediate(fn); } });
  page.tries = () => titleTries;
  return page;
}

function load(opts) {
  opts = opts || {};
  const env = { sockets: [], timers: [], alarms: [], calls: [], imported: [],
                listeners: { alarm: [], startup: [], installed: [], updated: [] } };
  env.windows = clone(opts.windows || [{ id: 1, focused: true }]);
  env.tabs = clone(opts.tabs || [
    { id: 11, index: 0, windowId: 1, title: "Първи", url: "https://a.example/", active: false, audible: false },
    { id: 12, index: 1, windowId: 1, title: "Втори", url: "https://b.example/", active: true, audible: false },
  ]).map((t) => Object.assign({ status: "complete" }, t));
  env.pages = {};
  for (const [id, p] of Object.entries(opts.pages || {})) env.pages[id] = makePage(p);
  env.nextTabId = 100;
  const focusedWin = env.windows.find((w) => w.focused) || env.windows[0];
  env.lastFocused = opts.lastFocused !== undefined ? opts.lastFocused : (focusedWin ? focusedWin.id : undefined);
  const rec = (name, arg) => env.calls.push([name, arg === undefined ? null : clone(arg)]);
  const getTab = (id) => env.tabs.find((t) => t.id === id);
  const need = (id) => { const t = getTab(id); if (!t) throw new Error("No tab with id: " + id + "."); return t; };
  const winInfo = (w) => ({ id: w.id, focused: w.id === env.lastFocused, type: w.type || "normal" });
  const matches = (t, q) => {
    q = q || {};
    if (q.active !== undefined && !!t.active !== q.active) return false;
    if (q.audible !== undefined && !!t.audible !== q.audible) return false;
    if ((q.lastFocusedWindow || q.currentWindow) && t.windowId !== env.lastFocused) return false;
    if (q.windowId !== undefined && t.windowId !== q.windowId) return false;
    return true;
  };

  class FakeWebSocket {
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; this.closeCalls = 0; env.sockets.push(this); }
    send(data) { if (this.readyState !== 1) throw new Error("InvalidStateError: not open"); this.sent.push(data); }
    close() { this.closeCalls++; if (this.readyState < 2) this.readyState = 2; }
  }
  FakeWebSocket.CONNECTING = 0; FakeWebSocket.OPEN = 1; FakeWebSocket.CLOSING = 2; FakeWebSocket.CLOSED = 3;

  const chrome = {
    runtime: {
      getManifest: () => ({ version: "9.9.9" }),
      onStartup: { addListener: (f) => env.listeners.startup.push(f) },
      onInstalled: { addListener: (f) => env.listeners.installed.push(f) },
    },
    alarms: {
      create: (name, o) => { env.alarms.push([name, clone(o)]); },
      onAlarm: { addListener: (f) => env.listeners.alarm.push(f) },
    },
    windows: {
      getLastFocused: async () => { const w = env.windows.find((x) => x.id === env.lastFocused); if (!w) throw new Error("No last-focused window"); return winInfo(w); },
      getCurrent: async () => { const w = env.windows.find((x) => x.id === env.lastFocused); if (!w) throw new Error("No current window"); return winInfo(w); },
      getAll: async () => env.windows.map(winInfo),
      get: async (id) => { const w = env.windows.find((x) => x.id === id); if (!w) throw new Error("No window with id: " + id + "."); return winInfo(w); },
      update: async (id, o) => { rec("windows.update", Object.assign({ id }, o)); if (o && o.focused) env.lastFocused = id; return winInfo(env.windows.find((x) => x.id === id) || { id }); },
    },
    tabs: {
      query: async (q) => { rec("tabs.query", q); return env.tabs.filter((t) => matches(t, q)).map(clone); },
      get: async (id) => clone(need(id)),
      update: async (id, o) => {
        rec("tabs.update", Object.assign({ id }, o));
        const t = need(id);
        if (o.url) { t.url = o.url; if (opts.navigateStatus) t.status = opts.navigateStatus; }
        if (o.active) { env.tabs.forEach((x) => { if (x.windowId === t.windowId) x.active = false; }); t.active = true; }
        return clone(t);
      },
      remove: async (id) => { rec("tabs.remove", id); need(id); env.tabs = env.tabs.filter((t) => t.id !== id); },
      create: async (o) => {
        rec("tabs.create", o);
        const windowId = o.windowId !== undefined ? o.windowId : env.lastFocused;
        const t = { id: env.nextTabId++, index: env.tabs.filter((x) => x.windowId === windowId).length, windowId,
                    title: opts.newTabTitle || "", url: o.url || "chrome://newtab/", active: !!o.active, audible: false,
                    status: opts.newTabStatus || "complete" };
        if (t.active) env.tabs.forEach((x) => { if (x.windowId === windowId) x.active = false; });
        env.tabs.push(t);
        return clone(t);
      },
      goBack: async (id) => { rec("tabs.goBack", id); need(id); },
      goForward: async (id) => { rec("tabs.goForward", id); need(id); },
      reload: async (id) => { rec("tabs.reload", id); need(id); },
      onUpdated: {
        addListener: (f) => env.listeners.updated.push(f),
        removeListener: (f) => { env.listeners.updated = env.listeners.updated.filter((x) => x !== f); },
      },
    },
    scripting: {
      executeScript: async (inj) => {
        rec("scripting.executeScript", { tabId: inj.target.tabId, world: inj.world === undefined ? null : inj.world, args: inj.args === undefined ? null : inj.args });
        const page = env.pages[inj.target.tabId];
        if (!page) throw new Error("Cannot access contents of the page. Extension manifest must request permission to access the respective host.");
        // като в истинския браузър: функцията се праща като текст и се изпълнява в страницата (без достъп до bg.js)
        const f = vm.runInContext("(" + inj.func.toString() + ")", page.ctx);
        const result = await f.apply(null, inj.args || []);
        return [{ result: result === undefined ? null : result }];
      },
    },
  };

  const sandbox = {
    chrome, WebSocket: FakeWebSocket, console: { log() {}, warn() {}, error() {}, info() {}, debug() {} },
    setTimeout: (fn, ms) => { env.timers.push({ fn, ms: ms === undefined ? 0 : ms, fired: false }); return env.timers.length; },
    clearTimeout: () => {},
    importScripts: (...names) => {
      env.imported.push(...names);
      if (opts.config !== null) vm.runInContext("self.PIXIE_CFG = " + JSON.stringify({ port: 18999, token: TOKEN }) + ";", env.ctx);
    },
  };
  env.ctx = vm.createContext(sandbox);
  vm.runInContext("var self = globalThis;", env.ctx);
  vm.runInContext(SRC, env.ctx, { filename: "bg.js" });

  env.open = (i) => { const s = env.sockets[i === undefined ? env.sockets.length - 1 : i]; s.readyState = 1; if (s.onopen) s.onopen({}); return s; };
  env.drop = (s) => { s.readyState = 3; if (s.onclose) s.onclose({ code: 1006 }); };
  env.fire = (i) => { const t = env.timers[i === undefined ? env.timers.length - 1 : i]; t.fired = true; t.fn(); };
  env.pending = () => env.timers.filter((t) => !t.fired).map((t) => t.ms);
  let nextId = 1;
  env.send = (s, cmd, args, id) => { s.onmessage({ data: JSON.stringify({ id: id === undefined ? nextId++ : id, cmd, args }) }); };
  env.rpc = async (s, cmd, args) => {
    const id = nextId++;
    const before = s.sent.length;
    s.onmessage({ data: JSON.stringify(args === undefined ? { id, cmd } : { id, cmd, args }) });
    for (let i = 0; i < 400; i++) {
      const hit = s.sent.slice(before).map((x) => JSON.parse(x)).find((m) => m.id === id);
      if (hit) return hit;
      await tick();
    }
    return { id, timeout: true };
  };
  env.settle = async (n) => { for (let i = 0; i < (n || 20); i++) await tick(); };
  return env;
}

const TWO_WINDOWS = {
  windows: [{ id: 1 }, { id: 2, focused: true }],
  tabs: [
    { id: 11, index: 0, windowId: 1, title: "A", url: "https://a.example/", active: false, audible: false },
    { id: 12, index: 1, windowId: 1, title: "B", url: "https://b.example/", active: true, audible: false },
    { id: 13, index: 2, windowId: 1, title: "C", url: "https://c.example/", active: false, audible: false },
    { id: 21, index: 0, windowId: 2, title: "D", url: "https://d.example/", active: false, audible: false },
    { id: 22, index: 1, windowId: 2, title: "E", url: "https://e.example/", active: true, audible: true },
  ],
};
const YT = () => ({ player: { vol: 80, muted: true }, video: { paused: false, volume: 0.8, muted: true, currentTime: 20 } });
const HTML5 = () => ({ video: { paused: false, volume: 0.5, muted: true, currentTime: 20 } });

const S = {};

S.boot = async () => {
  const env = load();
  return { urls: env.sockets.map((s) => s.url), imported: env.imported, alarms: env.alarms,
           listeners: { alarm: env.listeners.alarm.length, startup: env.listeners.startup.length, installed: env.listeners.installed.length },
           timers: env.pending() };
};
S.boot_no_config = async () => { const env = load({ config: null }); return { urls: env.sockets.map((s) => s.url) }; };
S.hello = async () => { const env = load(); const s = env.open(); return { sent: s.sent.map((x) => JSON.parse(x)) }; };
S.ping = async () => { const env = load(); const s = env.open(); const before = env.calls.length; const r = await env.rpc(s, "ping"); return { reply: r, chrome_calls: env.calls.length - before }; };
S.unknown = async () => { const env = load(); const s = env.open(); return { reply: await env.rpc(s, "no.such.command", {}) }; };
S.bad_json = async () => {
  const env = load(); const s = env.open(); const n = s.sent.length;
  let threw = null;
  try { s.onmessage({ data: "{това не е json" }); } catch (e) { threw = String(e); }
  await env.settle();
  return { threw, replies: s.sent.length - n, after: await env.rpc(s, "ping") };
};
S.error_then_ok = async () => {
  const env = load(); const s = env.open();
  const bad = await env.rpc(s, "tabs.activate", { id: 999 });
  const good = await env.rpc(s, "tabs.activate", { id: 11 });
  return { bad, good };
};
S.tabs_list = async () => {
  const env = load({ tabs: [
    { id: 5, index: 0, windowId: 1, title: "Лофи – YouTube", url: "https://www.youtube.com/watch?v=x", active: true, audible: true, mutedInfo: { muted: true }, favIconUrl: "https://x/i.png", incognito: false },
    { id: 6, index: 1, windowId: 1, active: false },
  ] });
  const s = env.open();
  return { reply: await env.rpc(s, "tabs.list", {}) };
};
S.tabs_list_no_args = async () => { const env = load(); const s = env.open(); return { reply: await env.rpc(s, "tabs.list") }; };
S.tabs_activate = async () => {
  const env = load(TWO_WINDOWS); const s = env.open();
  const reply = await env.rpc(s, "tabs.activate", { id: 13 });
  return { reply, calls: env.calls.filter((c) => c[0] !== "tabs.query"), last_focused: env.lastFocused, active: env.tabs.filter((t) => t.active).map((t) => t.id) };
};
S.tabs_close_id = async () => {
  const env = load(TWO_WINDOWS); const s = env.open();
  const reply = await env.rpc(s, "tabs.close", { id: 11 });
  return { reply, left: env.tabs.map((t) => t.id) };
};
S.tabs_close_active = async () => {
  const env = load(TWO_WINDOWS); const s = env.open();
  const reply = await env.rpc(s, "tabs.close", {});
  return { reply, left: env.tabs.map((t) => t.id) };
};
S.tabs_close_devtools_focused = async () => {
  // последно фокусираният прозорец няма табове (напр. отделен DevTools) → взима се активен таб от друг прозорец
  const env = load(Object.assign({}, TWO_WINDOWS, { windows: [{ id: 1 }, { id: 2 }, { id: 3, focused: true, type: "devtools" }] }));
  const s = env.open();
  const reply = await env.rpc(s, "tabs.close", {});
  return { reply, left: env.tabs.map((t) => t.id) };
};
S.tabs_close_missing = async () => { const env = load(); const s = env.open(); return { reply: await env.rpc(s, "tabs.close", { id: 999 }), left: env.tabs.map((t) => t.id) }; };
S.tabs_open = async () => {
  const env = load(Object.assign({ newTabTitle: "Нова" }, TWO_WINDOWS)); const s = env.open();
  const reply = await env.rpc(s, "tabs.open", { url: "https://www.reddit.com/" });
  return { reply, create: env.calls.filter((c) => c[0] === "tabs.create"), focus: env.calls.filter((c) => c[0] === "windows.update") };
};
S.tabs_open_waits = async () => {
  const env = load({ newTabStatus: "loading" }); const s = env.open();
  const n = s.sent.length;
  env.send(s, "tabs.open", { url: "https://slow.example/" }, 77);
  await env.settle();
  const replied_while_loading = s.sent.length - n;
  const t = env.tabs.find((x) => x.id === 100);
  t.status = "complete"; t.title = "Готова";
  env.listeners.updated.slice().forEach((f) => f(100, { status: "complete" }, clone(t)));
  await env.settle();
  return { replied_while_loading, replies: s.sent.slice(n).map((x) => JSON.parse(x)), listeners_left: env.listeners.updated.length };
};
S.tabs_open_nowait = async () => {
  const env = load({ newTabStatus: "loading" }); const s = env.open();
  const reply = await env.rpc(s, "tabs.open", { url: "https://slow.example/", wait: false });
  return { reply };
};
S.tabs_open_load_timeout = async () => {
  const env = load({ newTabStatus: "loading" }); const s = env.open();
  const n = s.sent.length;
  env.send(s, "tabs.open", { url: "https://never.example/" }, 78);
  await env.settle();
  const waits = env.pending();
  env.timers.filter((t) => !t.fired).forEach((t) => { t.fired = true; t.fn(); });
  await env.settle();
  return { waits, replies: s.sent.slice(n).map((x) => JSON.parse(x)) };
};
S.tabs_navigate = async () => {
  const env = load(TWO_WINDOWS); const s = env.open();
  const reply = await env.rpc(s, "tabs.navigate", { id: 11, url: "https://new.example/x" });
  return { reply, update: env.calls.filter((c) => c[0] === "tabs.update") };
};
S.tabs_navigate_active = async () => {
  const env = load(TWO_WINDOWS); const s = env.open();
  const reply = await env.rpc(s, "tabs.navigate", { url: "https://new.example/y" });
  return { reply };
};
S.tabs_navigate_missing = async () => { const env = load(); const s = env.open(); return { reply: await env.rpc(s, "tabs.navigate", { id: 999, url: "https://x.example/" }) }; };
for (const [cmd, api] of [["tabs.back", "tabs.goBack"], ["tabs.forward", "tabs.goForward"], ["tabs.reload", "tabs.reload"]]) {
  S["nav_" + cmd] = async () => {
    const env = load(TWO_WINDOWS); const s = env.open();
    const active = await env.rpc(s, cmd, {});
    const by_id = await env.rpc(s, cmd, { id: 11 });
    return { active, by_id, calls: env.calls.filter((c) => c[0] === api) };
  };
}
S.page_html = async () => {
  const env = load({ pages: { 12: { html: "<html><body><p>Здравей</p></body></html>" } } }); const s = env.open();
  const reply = await env.rpc(s, "page.html", {});
  return { reply, exec: env.calls.filter((c) => c[0] === "scripting.executeScript") };
};
S.page_html_huge = async () => {
  const env = load({ pages: { 12: { html: "я".repeat(3000500) } } }); const s = env.open();
  const reply = await env.rpc(s, "page.html", {});
  return { ok: reply.ok, length: reply.result ? reply.result.html.length : -1 };
};
S.page_html_restricted = async () => { const env = load(); const s = env.open(); return { reply: await env.rpc(s, "page.html", {}) }; };
for (const dir of ["down", "up", "top", "bottom", "", "sideways"]) {
  S["scroll_" + (dir || "default")] = async () => {
    const env = load({ pages: { 12: {} } }); const s = env.open();
    const reply = await env.rpc(s, "page.scroll", dir ? { dir } : {});
    return { reply, calls: env.pages[12].calls };
  };
}
S.google_results = async () => {
  const env = load({ pages: { 12: { anchors: [
    { href: "https://a.bg/1", h3: "Първи резултат" }, { href: "https://a.bg/menu" }, { href: "https://www.google.com/preferences", h3: "Настройки" },
    { href: "https://b.bg/2", h3: "Втори" } ] } } });
  const s = env.open();
  return { reply: await env.rpc(s, "google.results", { id: 12 }) };
};
const volume = (name, page, args) => {
  S["volume_" + name] = async () => {
    const env = load({ pages: { 12: page() } }); const s = env.open();
    const reply = await env.rpc(s, "video.volume", args);
    const p = env.pages[12];
    return { reply, calls: p.calls, player: p.player || null, video: p.video || null, exec: env.calls.filter((c) => c[0] === "scripting.executeScript") };
  };
};
volume("yt_get", YT, { id: 12 });
volume("yt_get_null", YT, { id: 12, level: null });
volume("yt_set", YT, { id: 12, level: 30 });
volume("yt_set_zero", YT, { id: 12, level: 0 });
volume("yt_set_over", YT, { id: 12, level: 150 });
volume("yt_set_under", YT, { id: 12, level: -5 });
volume("html5_get", HTML5, { id: 12 });
volume("html5_set", HTML5, { id: 12, level: 30 });
volume("html5_set_over", HTML5, { id: 12, level: 250 });
volume("none", () => ({}), { id: 12, level: 30 });
volume("active_tab", YT, { level: 40 });
const control = (name, page, args) => {
  S["control_" + name] = async () => {
    const env = load({ pages: { 12: page() } }); const s = env.open();
    const reply = await env.rpc(s, "video.control", Object.assign({ id: 12 }, args));
    const p = env.pages[12];
    return { reply, calls: p.calls, video: p.video || null, exec: env.calls.filter((c) => c[0] === "scripting.executeScript") };
  };
};
for (const a of ["pause", "play", "toggle", "next", "prev", "mute", "unmute"]) {
  control("yt_" + a, YT, { action: a });
  control("html5_" + a, HTML5, { action: a });
}
control("yt_toggle_paused", () => ({ player: { vol: 80 }, video: { paused: true, volume: 1, muted: false, currentTime: 0 } }), { action: "toggle" });
control("seek_fwd", YT, { action: "seek", seconds: 30 });
control("seek_back_clamped", YT, { action: "seek", seconds: -100 });
control("seek_default", YT, { action: "seek" });
control("html5_next_button", () => Object.assign(HTML5(), { nextButton: true }), { action: "next" });
control("none_pause", () => ({}), { action: "pause" });
control("none_prev", () => ({}), { action: "prev" });
control("unknown_action", YT, { action: "explode" });
S.play_first_found = async () => {
  const env = load({ pages: { 12: { firstVideoAfter: 3 } } }); const s = env.open();
  const reply = await env.rpc(s, "youtube.play_first", { id: 12 });
  return { reply, calls: env.pages[12].calls, tries: env.pages[12].tries() };
};
S.play_first_none = async () => {
  const env = load({ pages: { 12: {} } }); const s = env.open();
  const reply = await env.rpc(s, "youtube.play_first", { id: 12 });
  return { reply, tries: env.pages[12].tries() };
};
S.backoff = async () => {
  const env = load();
  const delays = [];
  for (let i = 0; i < 8; i++) { env.drop(env.sockets[env.sockets.length - 1]); delays.push(env.pending().slice(-1)[0]); env.fire(); }
  const sockets_after_failures = env.sockets.length;
  env.open();
  env.drop(env.sockets[env.sockets.length - 1]);
  const after_success = env.pending().slice(-1)[0];
  return { delays, sockets_after_failures, after_success };
};
S.error_event_closes = async () => {
  const env = load(); const s = env.sockets[0];
  s.onerror({});
  return { close_calls: s.closeCalls };
};
S.alarm_states = async () => {
  const out = {};
  let env = load(); env.listeners.alarm.forEach((f) => f({ name: "pixie-keepalive" })); out.connecting = env.sockets.length;
  env = load(); env.open(); env.listeners.alarm.forEach((f) => f({ name: "pixie-keepalive" })); out.open = env.sockets.length;
  env = load(); env.open(); env.drop(env.sockets[0]); env.listeners.alarm.forEach((f) => f({ name: "pixie-keepalive" })); out.closed = env.sockets.length;
  env = load(); env.listeners.startup.forEach((f) => f()); env.listeners.installed.forEach((f) => f({ reason: "install" })); out.startup = env.sockets.length;
  return out;
};
S.stale_close = async () => {
  // стар сокет в CLOSING → алармата прави нов → чак тогава идва onclose на стария
  const env = load(); const s1 = env.open();
  s1.readyState = 2;
  env.listeners.alarm.forEach((f) => f({ name: "pixie-keepalive" }));
  const s2 = env.sockets[env.sockets.length - 1];
  const made_second = s2 !== s1;
  if (made_second) { s2.readyState = 1; if (s2.onopen) s2.onopen({}); }
  env.drop(s1);
  const reply = await env.rpc(s2, "ping");
  env.timers.filter((t) => !t.fired).forEach((t) => { t.fired = true; t.fn(); });
  return { made_second, reply, sockets: env.sockets.length };
};
S.reply_after_close = async () => {
  const env = load({ newTabStatus: "loading" }); const s = env.open();
  let threw = null;
  try {
    env.send(s, "tabs.open", { url: "https://slow.example/" }, 5);
    await env.settle();
    env.drop(s);
    const t = env.tabs.find((x) => x.id === 100); t.status = "complete";
    env.listeners.updated.slice().forEach((f) => f(100, { status: "complete" }, clone(t)));
    await env.settle();
  } catch (e) { threw = String(e); }
  return { threw, sent_after_close: s.sent.filter((x) => JSON.parse(x).id === 5).length };
};
S.two_windows_list = async () => {
  const env = load(TWO_WINDOWS); const s = env.open();
  return { reply: await env.rpc(s, "tabs.list", {}) };
};

(async () => {
  const out = {};
  const unhandled = [];
  process.on("unhandledRejection", (e) => unhandled.push(String(e)));
  for (const name of Object.keys(S)) {
    try { out[name] = { ok: true, value: await S[name]() }; }
    catch (e) { out[name] = { ok: false, error: String((e && e.stack) || e) }; }
  }
  out.__unhandled = { ok: true, value: unhandled };
  process.stdout.write(JSON.stringify(out));
})();
"""


def _node():
    """node идва с Playwright (който проектът така или иначе ползва) – отделна инсталация не трябва."""
    try:
        import playwright
    except Exception:
        return None
    exe = Path(playwright.__file__).parent / "driver" / ("node.exe" if os.name == "nt" else "node")
    return exe if exe.exists() else None


BG_TOKEN = "tok en/+&=?#%" + "z" * 24        # нарочно със знаци, които трябва да се кодират в адреса


@pytest.fixture(scope="module")
def bg(tmp_path_factory):
    """Наблюденията от всички сценарии с bg.js – node се пуска веднъж за целия файл (скрито, без прозорец)."""
    node = _node()
    if node is None:
        pytest.skip("няма node (идва с Playwright)")
    script = tmp_path_factory.mktemp("bg") / "harness.js"
    script.write_text(HARNESS_JS, encoding="utf-8")
    run = subprocess.run([str(node), str(script), str(EXT_DIR / "bg.js"), BG_TOKEN], capture_output=True, timeout=120,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")[-3000:]
    return json.loads(run.stdout.decode("utf-8"))


def sc(bg, name):
    """Наблюденията от един сценарий; изключение вътре в сценария (напр. в bg.js) проваля теста с текста му."""
    assert bg[name]["ok"], bg[name].get("error")
    return bg[name]["value"]


SHORT_KEYS = ("id", "index", "windowId", "title", "url", "active", "audible", "muted")


def short(id, index, win, title, url, active=False, audible=False, muted=False):
    return dict(zip(SHORT_KEYS, (id, index, win, title, url, active, audible, muted)))


def known(t):
    """Само полетата, които pick_tab и останалите четат (bg.js може да добави и други)."""
    return {k: t.get(k) for k in SHORT_KEYS}


# ---- свързване

def test_bg_connects_once_to_loopback_with_the_encoded_token(bg):
    v = sc(bg, "boot")
    assert v["imported"] == ["config.js"] and len(v["urls"]) == 1
    url = urlsplit(v["urls"][0])
    assert (url.scheme, url.hostname, url.port) == ("ws", "127.0.0.1", 18999)
    assert parse_qs(url.query, strict_parsing=True) == {"token": [BG_TOKEN]}


def test_bg_url_is_accepted_by_the_real_server(bg, own_link):
    """Двата края заедно: адресът, който bg.js сглобява, минава проверката на BraveLink за същия ключ."""
    url = urlsplit(sc(bg, "boot")["urls"][0])
    lk = own_link(token=BG_TOKEN)
    assert handshake(lk.port, "?" + url.query, path=url.path) == 101


def test_bg_without_config_falls_back_to_the_default_port(bg):
    url = urlsplit(sc(bg, "boot_no_config")["urls"][0])
    assert (url.hostname, url.port) == ("127.0.0.1", DEFAULTS["brave_port"])
    assert parse_qs(url.query, keep_blank_values=True) == {"token": [""]}


def test_bg_keepalive_alarm_and_wakeup_listeners(bg):
    """Браузърът приспива service worker-а; алармата (най-много на минута) го буди и той се свързва пак."""
    v = sc(bg, "boot")
    assert len(v["alarms"]) == 1 and 0 < v["alarms"][0][1]["periodInMinutes"] <= 1
    assert v["listeners"] == {"alarm": 1, "startup": 1, "installed": 1}


def test_bg_says_hello_with_its_version(bg):
    assert sc(bg, "hello")["sent"] == [{"hello": "brave", "version": "9.9.9"}]


def test_bg_wakeups_do_not_open_a_second_socket(bg):
    v = sc(bg, "alarm_states")
    assert v["connecting"] == 1 and v["open"] == 1 and v["startup"] == 1
    assert v["closed"] == 2                            # връзката е паднала → алармата прави нова веднага


def test_bg_reconnects_with_growing_but_bounded_pauses(bg):
    v = sc(bg, "backoff")
    delays = v["delays"]
    assert v["sockets_after_failures"] == len(delays) + 1            # по един нов опит на пауза
    assert delays[0] <= 2000                                         # първият опит е почти веднага
    assert delays == sorted(delays) and delays[-1] > delays[0]       # после по-рядко…
    assert max(delays) <= 30000                                      # …но поне на половин минута
    assert v["after_success"] == delays[0]                           # след успешна връзка броенето започва отначало


def test_bg_closes_the_socket_on_error_so_that_it_retries(bg):
    assert sc(bg, "error_event_closes")["close_calls"] == 1


def test_bg_stale_socket_close_does_not_break_the_new_connection(bg):
    v = sc(bg, "stale_close")
    assert v["made_second"]
    assert v["reply"] == {"id": 1, "ok": True, "result": "pong"}
    assert v["sockets"] == 2


def test_bg_reply_for_a_closed_socket_is_dropped_quietly(bg):
    v = sc(bg, "reply_after_close")
    assert v["threw"] is None and v["sent_after_close"] == 0


def test_bg_scenarios_leave_no_unhandled_rejections(bg):
    assert sc(bg, "__unhandled") == []


# ---- протокол

def test_bg_ping(bg):
    v = sc(bg, "ping")
    assert v["reply"] == {"id": 1, "ok": True, "result": "pong"} and v["chrome_calls"] == 0


def test_bg_unknown_command_is_an_error_reply(bg):
    reply = sc(bg, "unknown")["reply"]
    assert reply["ok"] is False and "no.such.command" in reply["error"]


def test_bg_ignores_frames_that_are_not_json(bg):
    v = sc(bg, "bad_json")
    assert v["threw"] is None and v["replies"] == 0
    assert v["after"]["result"] == "pong"


def test_bg_error_reply_carries_the_browser_message_and_next_command_works(bg):
    v = sc(bg, "error_then_ok")
    assert v["bad"] == {"id": 1, "ok": False, "error": "No tab with id: 999."}
    assert v["good"]["ok"] is True and v["good"]["result"]["id"] == 11


# ---- табове

def test_bg_tabs_list_sends_the_short_form(bg):
    """Липсващо заглавие/адрес стават празен текст; тежки полета като favIconUrl не се пращат."""
    tabs = sc(bg, "tabs_list")["reply"]["result"]
    assert [known(t) for t in tabs] == [
        short(5, 0, 1, "Лофи – YouTube", "https://www.youtube.com/watch?v=x", active=True, audible=True, muted=True),
        short(6, 1, 1, "", ""),
    ]
    assert all("favIconUrl" not in t for t in tabs)


def test_bg_command_without_args_field(bg):
    assert [t["id"] for t in sc(bg, "tabs_list_no_args")["reply"]["result"]] == [11, 12]


def test_bg_tabs_list_feeds_pick_tab(bg):
    """Двата края заедно: каквото праща bg.js, това pick_tab и youtube_tab разбират."""
    tabs = sc(bg, "two_windows_list")["reply"]["result"]
    assert len(tabs) == 5                              # табовете от всички прозорци
    assert tid(B.pick_tab(tabs, "e.example")) == 22
    assert tid(B.youtube_tab(tabs)) == 22              # няма Ютуб → свирещият таб


def test_bg_and_pick_tab_count_in_the_focused_window(bg):
    tabs = sc(bg, "two_windows_list")["reply"]["result"]
    assert tid(B.pick_tab(tabs, 1)) == 21 and tid(B.pick_tab(tabs, -1)) == 22


def test_bg_tabs_activate_selects_the_tab_and_brings_its_window_forward(bg):
    """Таб 13 е в прозорец 1, а на фокус е прозорец 2."""
    v = sc(bg, "tabs_activate")
    assert v["reply"]["ok"] and v["reply"]["result"]["id"] == 13
    assert 13 in v["active"] and v["last_focused"] == 1


def test_bg_tabs_close_by_id(bg):
    v = sc(bg, "tabs_close_id")
    assert v["reply"]["result"]["id"] == 11 and v["left"] == [12, 13, 21, 22]


def test_bg_tabs_close_without_id_closes_the_active_tab_of_the_focused_window(bg):
    v = sc(bg, "tabs_close_active")
    assert v["reply"]["result"]["id"] == 22 and v["left"] == [11, 12, 13, 21]


def test_bg_tabs_close_when_focused_window_has_no_tabs(bg):
    """Фокусът е в отделен прозорец без табове (DevTools): пак се намира активен таб, вместо да гръмне."""
    v = sc(bg, "tabs_close_devtools_focused")
    assert v["reply"]["ok"] and v["reply"]["result"]["active"] is True
    assert len(v["left"]) == 4


def test_bg_tabs_close_unknown_id_closes_nothing(bg):
    v = sc(bg, "tabs_close_missing")
    assert v["reply"]["ok"] is False and v["left"] == [11, 12]


def test_bg_tabs_open_in_the_focused_window(bg):
    v = sc(bg, "tabs_open")
    assert known(v["reply"]["result"]) == short(100, 2, 2, "Нова", "https://www.reddit.com/", active=True)
    assert [c[1]["url"] for c in v["create"]] == ["https://www.reddit.com/"]           # точно един нов таб


def test_bg_tabs_open_waits_for_the_page_to_load(bg):
    v = sc(bg, "tabs_open_waits")
    assert v["replied_while_loading"] == 0
    assert [r["result"]["title"] for r in v["replies"]] == ["Готова"]          # отговорът е със заредената страница
    assert v["listeners_left"] == 0                                            # слушателят за зареждане е махнат


def test_bg_tabs_open_without_wait_answers_at_once(bg):
    reply = sc(bg, "tabs_open_nowait")["reply"]
    assert reply["ok"] and reply["result"]["id"] == 100


def test_bg_gives_up_waiting_for_a_page_before_the_python_side_times_out(bg):
    v = sc(bg, "tabs_open_load_timeout")
    call_timeout = inspect.signature(B.BraveLink.call).parameters["timeout"].default
    assert v["waits"] and max(v["waits"]) / 1000 < call_timeout
    assert len(v["replies"]) == 1 and v["replies"][0]["ok"]                     # връща таба, макар и недозареден


def test_bg_tabs_navigate_by_id(bg):
    result = sc(bg, "tabs_navigate")["reply"]["result"]
    assert (result["id"], result["url"], result["active"]) == (11, "https://new.example/x", True)


def test_bg_tabs_navigate_without_id_uses_the_active_tab(bg):
    result = sc(bg, "tabs_navigate_active")["reply"]["result"]
    assert (result["id"], result["url"]) == (22, "https://new.example/y")


def test_bg_tabs_navigate_unknown_id_is_an_error(bg):
    reply = sc(bg, "tabs_navigate_missing")["reply"]
    assert reply["ok"] is False and "999" in reply["error"]


@pytest.mark.parametrize("cmd,api", [("tabs.back", "tabs.goBack"), ("tabs.forward", "tabs.goForward"),
                                     ("tabs.reload", "tabs.reload")])
def test_bg_history_commands(bg, cmd, api):
    v = sc(bg, "nav_" + cmd)
    assert v["active"]["ok"] and v["by_id"]["ok"]
    assert v["calls"] == [[api, 22], [api, 11]]        # без id → активният таб във фокусирания прозорец


# ---- страницата

def test_bg_page_html_of_the_active_tab(bg):
    v = sc(bg, "page_html")
    assert v["reply"]["result"] == {"id": 12, "title": "Втори", "url": "https://b.example/",
                                    "html": "<html><body><p>Здравей</p></body></html>"}
    assert [c[1]["tabId"] for c in v["exec"]] == [12]


def test_bg_page_html_is_capped_but_not_too_short(bg):
    """Страница от 3 000 500 знака се реже (иначе отговорът става огромен), но голяма статия (1 MB) трябва да мине."""
    v = sc(bg, "page_html_huge")
    assert v["ok"] and 1_000_000 <= v["length"] < 3_000_500


def test_bg_page_html_on_a_protected_page_is_an_error_reply(bg):
    reply = sc(bg, "page_html_restricted")["reply"]
    assert reply["ok"] is False and reply["error"].strip()


@pytest.mark.parametrize("name", ["down", "up", "top", "bottom", "default", "sideways"])
def test_bg_page_scroll(bg, name):
    """Екранът е висок 1000, страницата – 5000. Надолу/нагоре: част от екрана (нищо не се прескача)."""
    v = sc(bg, "scroll_" + name)
    assert v["reply"]["ok"]
    if name == "sideways":
        assert v["calls"] == []                        # непозната посока не прави нищо
        return
    ((how, arg),) = v["calls"]
    if name in ("down", "default"):                    # без посока = надолу
        assert how == "scrollBy" and 0 < arg["top"] <= 1000
    elif name == "up":
        assert how == "scrollBy" and -1000 <= arg["top"] < 0
    elif name == "top":
        assert how == "scrollTo" and arg["top"] == 0
    else:
        assert how == "scrollTo" and arg["top"] >= 4000


def test_bg_google_results_go_through_the_python_filter(bg):
    """bg.js дава всички линкове със заглавие h3; собствените линкове на Гугъл ги маха google_results_from_links."""
    links = sc(bg, "google_results")["reply"]["result"]
    assert [a["href"] for a in links] == ["https://a.bg/1", "https://www.google.com/preferences", "https://b.bg/2"]
    assert W.google_results_from_links(links) == [{"title": "Първи резултат", "url": "https://a.bg/1"},
                                                  {"title": "Втори", "url": "https://b.bg/2"}]


# ---- звук и видео (функциите се изпълняват в „страницата“ – отделен контекст, както в браузъра)

@pytest.mark.parametrize("name,result,state", [
    ("yt_get", 80, {"vol": 80, "muted": True}),            # четенето не променя нищо (и не пуска звука)
    ("yt_get_null", 80, {"vol": 80, "muted": True}),       # level: null от Python = само прочети
    ("yt_set", 30, {"vol": 30, "muted": False}),           # задаването на сила пуска и заглушения звук
    ("yt_set_zero", 0, {"vol": 0, "muted": False}),        # 0 е стойност, не „без стойност“
    ("yt_set_over", 100, {"vol": 100, "muted": False}),
    ("yt_set_under", 0, {"vol": 0, "muted": False}),
    ("active_tab", 40, {"vol": 40, "muted": False}),       # без id → активният таб
])
def test_bg_video_volume_youtube_player(bg, name, result, state):
    v = sc(bg, "volume_" + name)
    assert v["reply"] == {"id": 1, "ok": True, "result": result}
    assert v["player"] == state
    assert [c[1]["world"] for c in v["exec"]] == ["MAIN"]          # само в MAIN се стига до плейъра на Ютуб


@pytest.mark.parametrize("name,result,volume,muted", [
    ("html5_get", 50, 0.5, True),
    ("html5_set", 30, 0.3, False),
    ("html5_set_over", 100, 1, False),
])
def test_bg_video_volume_plain_video(bg, name, result, volume, muted):
    """Сайт без плейъра на Ютуб (Twitch, новинарски клип): работи се направо с <video>."""
    v = sc(bg, "volume_" + name)
    assert v["reply"]["result"] == result
    assert v["video"]["volume"] == pytest.approx(volume) and v["video"]["muted"] is muted


def test_bg_video_volume_without_video_is_null(bg):
    v = sc(bg, "volume_none")
    assert v["reply"] == {"id": 1, "ok": True, "result": None} and v["calls"] == []


@pytest.mark.parametrize("name,paused", [
    ("yt_pause", True), ("yt_play", False), ("yt_toggle", True), ("yt_toggle_paused", False),
    ("html5_pause", True), ("html5_play", False), ("html5_toggle", True),
])
def test_bg_video_pause_play_toggle(bg, name, paused):
    v = sc(bg, "control_" + name)
    assert v["reply"]["ok"] and v["reply"]["result"]["paused"] is paused
    assert v["video"]["paused"] is paused


@pytest.mark.parametrize("name,calls", [
    ("yt_next", [["nextVideo"]]),
    ("yt_prev", [["previousVideo"]]),
    ("yt_mute", [["mute"]]),
    ("yt_unmute", [["unMute"]]),
    ("html5_next_button", [["nextButton.click"]]),
    ("html5_next", []),                                # няма плейър, няма бутон „следващ“ → нищо
    ("unknown_action", []),
])
def test_bg_video_player_actions(bg, name, calls):
    v = sc(bg, "control_" + name)
    assert v["reply"]["ok"] and v["calls"] == calls


@pytest.mark.parametrize("name,muted", [("html5_mute", True), ("html5_unmute", False)])
def test_bg_video_mute_plain_video(bg, name, muted):
    assert sc(bg, "control_" + name)["video"]["muted"] is muted


@pytest.mark.parametrize("name,time_after", [("seek_fwd", 50), ("seek_back_clamped", 0), ("seek_default", 20)])
def test_bg_video_seek(bg, name, time_after):
    """Видеото е на 20-ата секунда: +30 → 50; −100 → 0 (не под началото); без секунди → не мърда."""
    v = sc(bg, "control_" + name)
    assert v["reply"]["result"]["time"] == time_after and v["video"]["currentTime"] == time_after


def test_bg_video_control_without_any_video(bg):
    v = sc(bg, "control_none_pause")
    assert v["reply"] == {"id": 1, "ok": True, "result": None} and v["calls"] == []


@pytest.mark.parametrize("name", [
    "html5_prev", "none_prev",
])
def test_bg_previous_never_navigates_the_page(bg, name):
    assert ["history.back"] not in sc(bg, "control_" + name)["calls"]


def test_bg_youtube_play_first_keeps_trying_until_results_render(bg):
    """Резултатите се появяват чак на четвъртия опит – дотогава се пробва пак."""
    v = sc(bg, "play_first_found")
    assert v["reply"]["result"] is True and v["calls"] == [["title.click"]] and v["tries"] >= 4


def test_bg_youtube_play_first_gives_up(bg):
    v = sc(bg, "play_first_none")
    assert v["reply"]["result"] is False and 5 <= v["tries"] <= 100
