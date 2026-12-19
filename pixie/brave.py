"""Връзка с твоя Brave през нашето разширение (brave_ext/).

Пикси пуска малък WebSocket сървър САМО на 127.0.0.1 и приема само разширението с правилния ключ
(data/brave_token, записан и в brave_ext/config.js). Нищо не излиза от компютъра."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
import secrets
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .config import DATA, ROOT
from .text import norm, similar

log = logging.getLogger("pixie.brave")
EXT_DIR = ROOT / "brave_ext"


def ensure_token(port: int, data: Path | None = None, ext_dir: Path | None = None) -> str:
    """Ключът се прави веднъж; config.js на разширението се пренаписва само ако нещо се е променило."""
    data = data or DATA
    ext_dir = ext_dir or EXT_DIR
    tf = data / "brave_token"
    try:
        token = tf.read_bytes().decode("utf-8-sig").strip()       # -sig: BOM от Notepad/PowerShell
    except (OSError, UnicodeDecodeError):                          # повреден или UTF-16 файл → нов ключ
        token = ""
    if len(token) < 32 or not token.isprintable() or re.search(r"\s", token):     # isprintable: без BOM и управляващи
        token = secrets.token_urlsafe(32)
        tf.parent.mkdir(parents=True, exist_ok=True)
        tf.write_text(token, encoding="utf-8")
    js = f"self.PIXIE_CFG = {json.dumps({'port': port, 'token': token})};\n"
    cf = ext_dir / "config.js"
    try:
        old = cf.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        old = ""
    if old != js and ext_dir.exists():
        cf.write_text(js, encoding="utf-8")
    return token


class BraveLink:
    def __init__(self, port: int = 8777, token: str | None = None):
        self.port = port
        self.token = token if token is not None else ensure_token(port)
        self._loop = asyncio.new_event_loop()
        self._ws = None
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._server = None
        self.connected_once = False
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pixie-brave", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    # ---------------- сървър

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._start())
        self._ready.set()
        self._loop.run_forever()

    async def _start(self) -> None:
        from websockets.asyncio.server import serve
        try:
            self._server = await serve(self._handler, "127.0.0.1", self.port, process_request=self._check,
                                       max_size=8 * 2**20, ping_interval=20, ping_timeout=20)
            log.info("Brave връзка чака на 127.0.0.1:%s", self.port)
        except OSError as exc:
            log.warning("Brave връзката не тръгна: %s", exc)

    def _check(self, connection, request):
        """Само разширение от браузър (chrome-extension://) с правилния ключ."""
        origin = request.headers.get("Origin", "") or ""
        q = parse_qs(urlsplit(request.path).query)
        ok_token = secrets.compare_digest(((q.get("token") or [""])[0]).encode("utf-8"), self.token.encode("utf-8"))
        if not origin.startswith("chrome-extension://") or not ok_token:
            log.warning("отказана връзка (origin=%r)", origin[:60])
            return connection.respond(403, "forbidden\n")
        return None

    async def _handler(self, ws) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
        self._ws = ws
        self.connected_once = True
        log.info("Brave разширението се свърза")
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                fut = self._pending.pop(msg.get("id"), None)
                if fut is not None and not fut.done():
                    if msg.get("ok"):
                        fut.set_result(msg.get("result"))
                    else:
                        fut.set_exception(RuntimeError(msg.get("error") or "грешка в разширението"))
        except Exception:
            pass
        finally:
            if self._ws is ws:
                self._ws = None
                log.info("Brave разширението се откачи")
                for fut in list(self._pending.values()):      # заявките, които чакат, се отказват веднага
                    if not fut.done():
                        fut.set_exception(ConnectionError("разширението за Brave се откачи"))

    @property
    def connected(self) -> bool:
        return self._ws is not None

    def call(self, cmd: str, timeout: float = 20, **args):
        if not self.connected:
            raise ConnectionError("разширението за Brave не е свързано")

        async def go():
            i = next(self._ids)
            fut = self._loop.create_future()
            self._pending[i] = fut
            await self._ws.send(json.dumps({"id": i, "cmd": cmd, "args": args}))
            try:
                return await asyncio.wait_for(fut, timeout)
            finally:
                self._pending.pop(i, None)

        return asyncio.run_coroutine_threadsafe(go(), self._loop).result(timeout + 2)

    def shutdown(self) -> None:
        async def stop():
            ws, self._ws = self._ws, None
            if ws is not None:
                try:
                    await ws.close()          # разширението получава прощален кадър
                except Exception:
                    pass
            if self._server is not None:
                self._server.close()
                try:
                    await self._server.wait_closed()
                except Exception:
                    pass
        try:
            asyncio.run_coroutine_threadsafe(stop(), self._loop).result(3)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)


# ======================================================================= Brave като браузър на Пикси


def pick_tab(tabs: list[dict], query: str | int | None) -> dict | None:
    """„ютуб“ → таба с Ютуб; 3 → третия таб (в прозореца на активния таб); -1 → последния."""
    if not tabs:
        return None
    if isinstance(query, str) and re.fullmatch(r"\s*-?\d+\s*", query):
        query = int(query)                      # езиковият модел връща номера като текст: „2“
    if isinstance(query, int):
        active = (next((t for t in tabs if t.get("active") and t.get("focused")), None)       # прозорецът с фокус
                  or next((t for t in tabs if t.get("active")), tabs[0]))
        same = sorted((t for t in tabs if t.get("windowId") == active.get("windowId")),
                      key=lambda t: t.get("index", 0))
        if query == -1:
            return same[-1] if same else None
        return same[query - 1] if 0 < query <= len(same) else None
    q = norm(str(query or ""))
    if len(q) < 2:
        return None                             # една буква съвпада с почти всяко заглавие
    from .commands import _SITE_INDEX, match_site
    site = match_site(q)
    exact = bool(site) and any(q == a for a, _u in _SITE_INDEX)       # „ютуб“, а не „кредит“ ≈ reddit
    sp = urlsplit(site) if site else None
    host = (sp.hostname or "").replace("www.", "") if sp else ""
    path = (sp.path or "").rstrip("/") if sp else ""
    best, score = None, 0.0
    for t in tabs:
        tu = urlsplit(t.get("url") or "")
        url_host = (tu.hostname or "").replace("www.", "")
        title = (t.get("title") or "")
        sc = 0.0
        if host and (url_host == host or url_host.endswith("." + host)):
            same_host = url_host == host
            if path and not (tu.path or "").startswith(path):
                sc = 70                         # google.com/maps: търсачката не е картите
            else:
                sc = (100 if exact else 90) if same_host else 78    # mail.google.com ≠ google.com
        elif q in title.lower() or (len(q) >= 3 and q in url_host):
            sc = 95
        elif not site:
            labels = [x for x in url_host.split(".")[:-1] if x not in ("open", "mail", "music", "m", "www", "app")]
            sc = max([similar(q, x) for x in labels] + [0])
            if len(q) >= 4:
                sc = max(sc, similar(q, title))
            if sc < 85:
                sc = 0
        if sc <= 0:
            continue
        if t.get("audible"):
            sc += 1
        if t.get("active"):
            sc += 0.5
        if sc > score:
            best, score = t, sc
    return best if score >= 75 else None


def _is_youtube(url: str | None) -> bool:
    h = (urlsplit(url or "").hostname or "").lower()
    return h in ("youtu.be", "youtube.com") or h.endswith(".youtube.com") or h.endswith(".youtu.be")


def youtube_tab(tabs: list[dict]) -> dict | None:
    yt = [t for t in tabs if _is_youtube(t.get("url"))]
    if not yt:
        vids = [t for t in tabs if t.get("audible")]
        return vids[0] if vids else None
    for key in ("audible", "active"):
        hit = [t for t in yt if t.get(key)]
        if hit:
            return hit[0]
    return yt[0]


class BraveBrowser:
    """Същите методи като Browser (Chrome-а на Пикси), но в твоя Brave."""

    def __init__(self, link: BraveLink, lang: str = "bg"):
        self.link = link
        self.lang = lang
        self.results: list[dict] = []
        self.last_tab: int | None = None

    @property
    def is_open(self) -> bool:
        return self.link.connected

    @property
    def available(self) -> bool:
        return self.link.connected

    def tabs(self) -> list[dict]:
        return self.link.call("tabs.list") or []

    def current_url(self) -> str:
        try:
            t = next((t for t in self.tabs() if t.get("active")), None)
            return t.get("url", "") if t else ""
        except Exception:
            return ""

    def find_tab(self, url: str) -> dict | None:
        """Вече отворен таб със същия сайт (търси се само за началната му страница). None, ако няма."""
        if urlsplit(url).path not in ("", "/"):
            return None
        host = (urlsplit(url).hostname or "").replace("www.", "")
        for t in self.tabs():
            tu = urlsplit(t.get("url") or "")
            if host and (tu.hostname or "").replace("www.", "") == host:
                if host == "google.com" and (tu.path or "/") != "/" and not tu.path.startswith("/search"):
                    continue                     # Гугъл Карти, Преводач… не са търсачката
                return t
        return None

    def show_tab(self, tab: dict) -> str:
        """Отива на вече отворен таб (last_tab остава на таба с търсенето)."""
        self.link.call("tabs.activate", id=tab["id"])
        return tab.get("url", "")

    def open_new(self, url: str | None = None) -> str:
        """Винаги нов таб, дори сайтът вече да е отворен другаде."""
        t = self.link.call("tabs.open", url=url or f"https://www.google.com/?hl={self.lang}")
        self.last_tab = t.get("id")
        return t.get("url", "")

    def open(self, url: str | None = None) -> str:
        url = url or f"https://www.google.com/?hl={self.lang}"
        tab = self.find_tab(url)                 # ако сайтът вече е отворен – просто отиваме на таба му
        return self.show_tab(tab) if tab is not None else self.open_new(url)

    def search(self, query: str) -> list[dict]:
        from urllib.parse import quote_plus
        from .browser import google_results_from_links
        t = self.link.call("tabs.open", url=f"https://www.google.com/search?q={quote_plus(query)}&hl={self.lang}")
        self.last_tab = t.get("id")
        links = self.link.call("google.results", id=t.get("id")) or []
        self.results = google_results_from_links(links)
        return self.results

    def youtube(self, query: str) -> str:
        from urllib.parse import quote_plus
        t = self.link.call("tabs.open", url=f"https://www.youtube.com/results?search_query={quote_plus(query)}")
        self.last_tab = t.get("id")
        return t.get("url", "")

    def youtube_play_first(self) -> bool:
        return bool(self.link.call("youtube.play_first", id=self.last_tab) if self.last_tab else False)

    def open_result(self, n: int) -> dict | None:
        if not self.results:
            return None
        idx = len(self.results) - 1 if n == -1 else n - 1
        if not 0 <= idx < len(self.results):
            return None
        item = self.results[idx]
        if self.last_tab:
            try:
                self.link.call("tabs.navigate", id=self.last_tab, url=item["url"])
                return item
            except RuntimeError:         # табът с търсенето е затворен с мишката
                self.last_tab = None
        self.open(item["url"])
        return item

    def read_page(self) -> tuple[str, str]:
        from .browser import extract_article
        r = self.link.call("page.html", timeout=25)
        text = extract_article(r.get("html", ""), r.get("url", ""))
        return r.get("title", ""), text

    def scroll(self, direction: str) -> None:
        self.link.call("page.scroll", dir=direction)

    def back(self) -> None:
        self.link.call("tabs.back")

    def forward(self) -> None:
        self.link.call("tabs.forward")

    def reload(self) -> None:
        self.link.call("tabs.reload")

    def new_tab(self) -> None:
        self.link.call("tabs.open", url=f"https://www.google.com/?hl={self.lang}", wait=False)

    def close_tab(self, query: str | int | None = None) -> dict | None:
        if query is None:
            return self.link.call("tabs.close")
        t = pick_tab(self.tabs(), query)
        if t is None:
            return None
        return self.link.call("tabs.close", id=t["id"])

    def close(self) -> None:
        pass   # твоя браузър не го затваряме

    # ---- табове и видео

    def go_tab(self, query: str | int) -> dict | None:
        t = pick_tab(self.tabs(), query)
        if t is None:
            return None
        self.link.call("tabs.activate", id=t["id"])
        return t

    def video_volume(self, level: int | None = None, delta: int | None = None) -> tuple[int | None, dict | None]:
        t = youtube_tab(self.tabs())
        if t is None:
            return None, None
        if delta is not None:
            cur = self.link.call("video.volume", id=t["id"])
            if cur is None:
                return None, t
            level = int(cur) + delta
        v = self.link.call("video.volume", id=t["id"], level=None if level is None else max(0, min(100, int(level))))
        return v, t

    def video(self, action: str, seconds: int = 0) -> dict | None:
        t = youtube_tab(self.tabs())
        if t is None:
            return None
        if self.link.call("video.control", id=t["id"], action=action, seconds=seconds) is None:
            return None                  # в таба няма видео – да не се води „готово“
        return t
