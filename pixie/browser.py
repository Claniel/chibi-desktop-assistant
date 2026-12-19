"""Браузърът на Пикси: истински Google Chrome със собствен профил (data/browser), отделен от твоя Brave.

Търси в Гугъл и Ютуб, отваря резултати, чете статии (trafilatura), скролва.
Ако Гугъл покаже капча – решаваш я ти (по желание може да се закачи свой решавач)."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

from .config import DATA, MODELS

log = logging.getLogger("pixie.browser")


def google_results_from_links(links: list[dict]) -> list[dict]:
    """Филтрира линковете от страницата с резултати: само истинските резултати, без Гугъл и повторения."""
    out, seen = [], set()
    for a in links:
        href = (a.get("href") or "").strip()
        title = " ".join((a.get("title") or "").split())
        if not href.startswith("http") or not title:
            continue
        host = urlsplit(href).hostname or ""
        if host.endswith(("google.com", "google.bg", "googleusercontent.com", "gstatic.com", "translate.goog")):
            continue                 # (само гугълски хостове – translate.yandex.com е истински резултат)
        key = href.split("#")[0]
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": title, "url": href})
    return out


def extract_article(html: str, url: str = "") -> str:
    import trafilatura
    text = trafilatura.extract(html, url=url or None, include_comments=False, include_tables=False,
                               favor_recall=True, deduplicate=False) or ""     # True пази глобален кеш и реже повторните четения
    return text.strip()





def is_blocked_url(url: str) -> bool:
    u = url or ""
    return "/sorry/" in u or "google.com/sorry" in u


class Browser:
    """Всички методи са синхронни (викат се от нишката на асистента); вътре върви asyncio в своя нишка."""

    def __init__(self, channel: str = "chrome", profile: Path | None = None, lang: str = "bg",
                 captcha=None, headless: bool = False):
        self.channel = channel
        self.profile = profile or DATA / "browser"
        self.lang = lang
        self.captcha = captcha
        self.headless = headless
        self.results: list[dict] = []
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="pixie-browser", daemon=True)
        self._thread.start()
        self._pw = None
        self._ctx = None
        self.page = None

    def _run(self, coro, timeout: float = 90):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    # ---------------- живот

    @property
    def is_open(self) -> bool:
        return self._ctx is not None

    async def _ensure(self):
        if self._ctx is not None:
            try:
                if self.page is None or self.page.is_closed():
                    pages = [p for p in self._ctx.pages if not p.is_closed()]
                    self.page = pages[-1] if pages else await self._ctx.new_page()
                return self.page
            except Exception:
                self._ctx = None
        from playwright.async_api import async_playwright
        if self._pw is None:
            self._pw = await async_playwright().start()
        self.profile.mkdir(parents=True, exist_ok=True)

        async def launch(channel):
            return await self._pw.chromium.launch_persistent_context(
                str(self.profile), channel=channel or None, headless=self.headless, no_viewport=True,
                locale="bg-BG" if self.lang == "bg" else "en-US",
                args=["--start-maximized", "--disable-blink-features=AutomationControlled", "--no-first-run",
                      "--no-default-browser-check"],
                ignore_default_args=["--enable-automation"])
        try:
            self._ctx = await launch(self.channel)
        except Exception as e:
            if self.channel != "chrome":
                raise
            # няма Google Chrome на компютъра → Edge (има го във всеки Windows 10/11)
            log.warning("Chrome не тръгна (%s) – отварям Edge", str(e).splitlines()[0] if str(e) else e)
            self.channel = "msedge"
            self._ctx = await launch(self.channel)
        self._ctx.on("close", lambda *_: self._closed())
        pages = self._ctx.pages
        self.page = pages[0] if pages else await self._ctx.new_page()
        return self.page

    def _closed(self) -> None:
        self._ctx = None
        self.page = None

    async def _goto(self, url: str):
        page = await self._ensure()
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await page.bring_to_front()
        if is_blocked_url(page.url) and self.captcha:
            log.info("капча на %s", urlsplit(page.url).hostname)
            ok = await self.captcha.solve(page)
            log.info("капча %s", "решена" if ok else "не е решена")
        return page

    def open(self, url: str | None = None) -> str:
        async def go():
            if url:
                p = await self._goto(url)
            else:
                p = await self._ensure()
                if p.url in ("about:blank", ""):
                    await p.goto("https://www.google.com/?hl=" + self.lang, wait_until="domcontentloaded")
                await p.bring_to_front()
            return p.url
        return self._run(go())

    def close(self) -> None:
        async def go():
            if self._ctx is not None:
                await self._ctx.close()
            self._closed()
        try:
            self._run(go(), 20)
        except Exception:
            self._closed()

    def shutdown(self) -> None:
        self.close()

        async def stop_pw():
            if self._pw is not None:
                await self._pw.stop()
                self._pw = None
        try:
            self._run(stop_pw(), 10)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    # ---------------- търсене

    async def _collect_results(self, page) -> list[dict]:
        links = await page.evaluate("""() => Array.from(document.querySelectorAll('a')).filter(a => a.querySelector('h3'))
            .map(a => ({href: a.href, title: a.querySelector('h3').innerText}))""")
        return google_results_from_links(links)

    def search(self, query: str) -> list[dict]:
        async def go():
            page = await self._goto(f"https://www.google.com/search?q={quote_plus(query)}&hl={self.lang}")
            try:
                await page.wait_for_selector("a h3", timeout=8000)
            except Exception:
                pass
            self.results = await self._collect_results(page)
            return self.results
        return self._run(go())

    def youtube(self, query: str) -> str:
        return self.open(f"https://www.youtube.com/results?search_query={quote_plus(query)}")

    def youtube_play_first(self) -> bool:
        async def go():
            page = await self._ensure()
            try:
                link = await page.wait_for_selector("ytd-video-renderer a#video-title", timeout=8000)
                await link.click()
                return True
            except Exception:
                return False
        return self._run(go())

    def open_result(self, n: int) -> dict | None:
        if not self.results:
            return None
        idx = len(self.results) - 1 if n == -1 else n - 1
        if not 0 <= idx < len(self.results):
            return None
        item = self.results[idx]
        self.open(item["url"])
        return item

    # ---------------- четене и движение

    def read_page(self) -> tuple[str, str]:
        """(заглавие, текст на статията)."""
        async def go():
            page = await self._ensure()
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            html = await page.content()
            title = await page.title()
            return title, page.url, html
        title, url, html = self._run(go())
        text = extract_article(html, url)
        if len(text) < 200:
            async def body():
                page = await self._ensure()
                return await page.inner_text("body")
            try:
                text = " ".join(self._run(body()).split())[:8000]
            except Exception:
                pass
        return title, text

    def scroll(self, direction: str) -> None:
        async def go():
            page = await self._ensure()
            js = {"top": "window.scrollTo({top: 0, behavior: 'smooth'})",
                  "bottom": "window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})",
                  "down": "window.scrollBy({top: innerHeight * 0.8, behavior: 'smooth'})",
                  "up": "window.scrollBy({top: -innerHeight * 0.8, behavior: 'smooth'})"}[direction]
            await page.evaluate(js)
            await page.wait_for_timeout(450)
        self._run(go())

    def back(self) -> None:
        self._run(self._nav("back"))

    def forward(self) -> None:
        self._run(self._nav("forward"))

    def reload(self) -> None:
        self._run(self._nav("reload"))

    async def _nav(self, how: str):
        page = await self._ensure()
        await getattr(page, {"back": "go_back", "forward": "go_forward", "reload": "reload"}[how])()

    def new_tab(self) -> None:
        async def go():
            await self._ensure()
            self.page = await self._ctx.new_page()
            await self.page.goto("https://www.google.com/?hl=" + self.lang)
            await self.page.bring_to_front()
        self._run(go())

    def close_tab(self) -> None:
        async def go():
            page = await self._ensure()
            await page.close()
            pages = [p for p in self._ctx.pages if not p.is_closed()] if self._ctx else []
            self.page = pages[-1] if pages else None
            if self.page is None and self._ctx is not None:
                await self._ctx.close()
                self._closed()
        self._run(go())

    def press(self, key: str) -> None:
        async def go():
            page = await self._ensure()
            await page.keyboard.press(key)
        self._run(go())

    def current_url(self) -> str:
        return self.page.url if self.page is not None and not self.page.is_closed() else ""
