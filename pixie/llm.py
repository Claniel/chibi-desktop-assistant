"""Езиковият модел (Gemma 4 E4B през llama.cpp) – пуска се при нужда, спира се сам при тишина.

route() – решава какво да прави с изречение, което командният двигател не разбра (JSON, само позволени действия).
chat()  – свободен разговор, отговорът идва на парчета, за да почне да говори по-рано."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

import httpx

from . import i18n
from .config import BIN, MODELS

log = logging.getLogger("pixie.llm")


def _cfg_server_kind() -> str:
    """auto | vulkan | cuda – от настройката llm_server."""
    try:
        from .config import load
        v = str(load().get("llm_server", "auto")).lower()
    except Exception:
        v = "auto"
    return v if v in ("auto", "vulkan", "cuda") else "auto"

BELOW_NORMAL = 0x00004000
NO_WINDOW = 0x08000000

WEEKDAYS = ["понеделник", "вторник", "сряда", "четвъртък", "петък", "събота", "неделя"]
MONTHS = ["януари", "февруари", "март", "април", "май", "юни", "юли", "август", "септември", "октомври",
          "ноември", "декември"]

PERSONAS = {
    "pixie": "Ти си Пикси (на латиница Pixie) – малко аниме асистентче със светлосиня коса, което живее в ъгъла на "
            "екрана на потребителя и му помага с гласа си. Характер: весела, мила, любопитна, малко закачлива. ",
}

PERSONA = (
    "{intro}"
    "Говориш естествен разговорен български и се обръщаш към потребителя на „ти“. Отговорите ти се казват на глас, "
    "затова отговаряй с ЕДНО или най-много ДВЕ кратки изречения, направо по същество. Без въвеждащи и празни фрази "
    "(без „Разбира се“, „Ах“, „Ето“, „Като твой асистент“), без да повтаряш въпроса, без описания на действия "
    "(като *усмихва се*), без емоджита, markdown, списъци и звездички. Не завършвай с въпрос, освен ако наистина "
    "трябва да уточниш нещо. Не измисляй факти – ако не знаеш, кажи го и предложи да потърсиш в Гугъл. "
    "Не казвай, че си направила нещо, ако не си. Ти работиш изцяло на компютъра на потребителя. "
    "Днес е {date}, часът е {time}."
)

ACTIONS = ["chat", "search", "youtube", "open_site", "open_app", "read", "summarize", "type", "timer",
           "volume_set", "open_result", "browser_open", "stop", "voice_who", "tab_go", "yt_volume", "mic_say", "none"]

ROUTER = (
    "Ти си разпределителят на гласов асистент. Потребителят каза изречение. Реши какво действие да изпълни асистентът. "
    "Действия: chat – въпрос, разговор, знание, виц, съвет (асистентът отговаря сам); "
    "search – търсене в Гугъл (query = какво да търси); youtube – търсене/пускане в Ютуб (query); "
    "open_site – отваряне на сайт (query = адрес, напр. youtube.com); open_app – отваряне на програма на компютъра "
    "(query = името на програмата на английски, напр. Discord, Steam, Calculator); read – прочитане на глас на отворената "
    "страница; summarize – обобщение на отворената страница; type – да напише текст (query = точният текст); "
    "timer – таймер (number = секунди, query = за какво); volume_set – сила на звука (number = 0-100); "
    "open_result – отваряне на резултат от търсенето (number = кой поред); browser_open – отваря браузъра; "
    "stop – спри да говориш; voice_who – в кой гласов канал (войс) в Discord е потребителят и с кого говори; "
    "tab_go – отиди на таб в браузъра (query = кой: име на сайт или номер); yt_volume – звук на Ютуб/музиката "
    "в проценти (number = 0-100); mic_say – да каже нещо в микрофона/Discord на приятелите (query = какво); "
    "none – неразбираемо, безсмислено или не е към асистента. "
    "search избирай САМО ако потребителят изрично каже да потърсиш/намериш, или пита за нещо актуално, което се "
    "променя (новини, цени, времето днес, резултати, разписания). За общи знания (наука, история, прости факти, "
    "колко е голямо/далече нещо) избери chat и отговори сам кратко. Ако изречението е развалено или неясно – "
    "избери none, не търси. "
    "Ако потребителят иска да търси и после да прочете – избери search. Отговори само с JSON."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ACTIONS},
        "query": {"type": "string"},
        "number": {"type": "number"},
        "reply": {"type": "string"},
    },
    "required": ["action"],
}

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0000200D\U00002B00-\U00002BFF]")
_MD = re.compile(r"(\*\*|\*|__|`+|^#+\s*|^\s*[-•]\s+)", re.MULTILINE)


def speakable(text: str) -> str:
    """Маха емоджита, markdown и мисловни бележки – да не ги чете на глас."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    t = _EMOJI.sub("", t)
    t = _MD.sub("", t)
    t = re.sub(r"[ \t]+", " ", t)
    return t.strip()


def persona(character: str = "pixie", name: str | None = None) -> str:
    """Характерът на героя: от art/<герой>/character.json („persona“), иначе от вградените тук.
    name – ако човекът ѝ е дал друго име (менюто → „Име…“), тя се представя с него."""
    from .config import base_of, profile
    date, tm = now_text()
    prof = profile(character)
    intro = str(prof.get("persona") or "").strip()
    intro = intro + " " if intro else PERSONAS.get(base_of(character), PERSONAS["pixie"])
    old = str(prof.get("name") or "Pixie")
    if name and name != old:
        said = i18n.to_cyrillic(old)
        intro = re.sub(r"\s*\(на латиница [^)]*\)", "", intro)                # „Пикси (на латиница Pixie)“ → „Пикси“
        for w in sorted({old, said}, key=len, reverse=True):
            intro = intro.replace(w, name)
    return i18n.prompt(PERSONA.format(intro=intro, date=date, time=tm))     # на избрания език


def now_text(dt: datetime | None = None) -> tuple[str, str]:
    dt = dt or datetime.now()
    return i18n.date_text(dt), f"{dt.hour}:{dt.minute:02d}"           # датата – на избрания език


_CUT = re.compile(r"[.!?…]+(?=\s)|\n")
NO_ARGS = {"stop", "voice_who", "read", "summarize", "browser_open", "none"}    # действия без query/number


class Sentences:
    """Събира текст на парчета и връща цели изречения (край: . ! ? … + интервал, или нов ред)."""

    def __init__(self) -> None:
        self.buf = ""

    def feed(self, text: str) -> list[str]:
        self.buf += text
        out: list[str] = []
        while True:
            m = _CUT.search(self.buf)
            if not m:
                break
            sent, self.buf = self.buf[:m.end()], self.buf[m.end():]
            s = speakable(sent)
            if s and re.search(r"\w", s):       # само пунктуация не се чете
                out.append(s)
        return out

    def flush(self) -> list[str]:
        s = speakable(self.buf)
        self.buf = ""
        return [s] if s and re.search(r"\w", s) else []


class ReplyParser:
    """Разчита поточно {"action":…,"query":…,"number":…,"reply":…} знак по знак.
    feed(текст) → събития ("action", {...}) и ("say", изречение); finish() при край на потока."""

    def __init__(self) -> None:
        self.st = "key"             # key | keyname | colon | val | str | num | lit | sep | done
        self.key = ""
        self.cur: list[str] = []
        self.vals: dict = {}
        self.esc: str | None = None     # None | "\\" | "u"
        self.hex = ""
        self.hi = ""                    # висока суррогатна половинка, чака ниската
        self.action: str | None = None
        self.sent_action = False
        self.cut = Sentences()

    # --- помощни
    def _action_event(self) -> list[tuple[str, object]]:
        if self.sent_action or self.action is None:
            return []
        self.sent_action = True
        try:
            num = None if self.vals.get("number") in (None, "") else float(self.vals["number"])
        except (TypeError, ValueError):
            num = None
        return [("action", {"action": self.action, "query": str(self.vals.get("query") or ""), "number": num})]

    def _end_value(self, ev: list) -> None:
        k, v = self.key, "".join(self.cur)
        self.cur = []
        if k == "action":
            self.action = v if v in ACTIONS else "chat"
            if self.action == "chat" or self.action in NO_ARGS:
                ev.extend(self._action_event())
        elif k in ("query", "number"):
            self.vals[k] = v
        self.st = "sep"

    def _put_char(self, ch: str, reply: list[str]) -> None:
        if self.key == "reply":
            reply.append(ch)
        else:
            self.cur.append(ch)

    def feed(self, text: str) -> list[tuple[str, object]]:
        ev: list[tuple[str, object]] = []
        reply: list[str] = []
        for ch in text:
            st = self.st
            if st == "done":
                break
            if st == "str":
                if self.esc == "u":
                    self.hex += ch
                    if len(self.hex) == 4:
                        try:
                            cp = int(self.hex, 16)
                        except ValueError:
                            cp = 0xFFFD
                        self.hex, self.esc = "", None
                        if 0xD800 <= cp < 0xDC00:
                            self.hi = chr(cp)
                        elif 0xDC00 <= cp < 0xE000 and self.hi:
                            pair = (self.hi + chr(cp)).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
                            self.hi = ""
                            self._put_char(pair, reply)
                        else:
                            self.hi = ""
                            self._put_char(chr(cp), reply)
                elif self.esc == "\\":
                    self.esc = None
                    if ch == "u":
                        self.esc = "u"
                    else:
                        self._put_char({"n": "\n", "t": "\t", "r": "\r", "b": "", "f": ""}.get(ch, ch), reply)
                elif ch == "\\":
                    self.esc = "\\"
                elif ch == '"':
                    if self.key == "reply":
                        self.st = "sep"
                    else:
                        self._end_value(ev)
                else:
                    self._put_char(ch, reply)
            elif st == "key":
                if ch == '"':
                    self.cur, self.st = [], "keyname"
                elif ch == "}":
                    self.st = "done"
            elif st == "keyname":
                if ch == '"':
                    self.key, self.cur, self.st = "".join(self.cur), [], "colon"
                    if self.key == "reply":                  # query/number са готови → действието е пълно
                        ev.extend(self._action_event())
                else:
                    self.cur.append(ch)
            elif st == "colon":
                if ch == ":":
                    self.st = "val"
            elif st == "val":
                if ch == '"':
                    self.st, self.cur = "str", []
                elif ch in "-0123456789":
                    self.st, self.cur = "num", [ch]
                elif ch in "ntf":
                    self.st, self.cur = "lit", [ch]
                elif ch == "}":
                    self.st = "done"
            elif st in ("num", "lit"):
                if ch in ",} \r\n\t":
                    if st == "num" and self.key == "number":
                        try:
                            self.vals["number"] = float("".join(self.cur))
                        except ValueError:
                            self.vals["number"] = None
                    self.cur = []
                    self.st = "key" if ch == "," else ("done" if ch == "}" else "sep")
                else:
                    self.cur.append(ch)
            elif st == "sep":
                if ch == ",":
                    self.st = "key"
                elif ch == "}":
                    self.st = "done"
        if reply and self.sent_action and self.action == "chat":
            ev.extend(("say", s) for s in self.cut.feed("".join(reply)))
        if self.st == "done":
            ev.extend(self._action_event())
        return ev

    def finish(self) -> list[tuple[str, object]]:
        ev: list[tuple[str, object]] = []
        if self.st == "num" and self.key == "number":
            try:
                self.vals["number"] = float("".join(self.cur))
            except ValueError:
                pass
        if self.action is None:
            self.action = "none"
        ev.extend(self._action_event())
        if self.action == "chat":
            ev.extend(("say", s) for s in self.cut.flush())
        return ev


class LLM:
    EXTRA_ARGS: list[str] = []         # допълнителни флагове на сървъра (за опити)
    PRIORITY = BELOW_NORMAL           # приоритет на процеса на сървъра (0x20 = нормален)

    def __init__(self, model: str, port: int = 8765, ctx: int = 8192, gpu_layers: int = 99,
                 idle_unload_s: float = 1200, server: str | None = None, character: str = "pixie",
                 server_kind: str | None = None):
        self.character = character
        self.name: str | None = None          # името, ако човекът ѝ е дал друго (менюто → „Име…“)
        self.model = MODELS / "llm" / model
        self.port = port
        self.ctx = ctx
        self.gpu_layers = gpu_layers
        self.idle_unload_s = idle_unload_s
        self._explicit = server is not None
        self.server = server or str(BIN / "llama" / "llama-server.exe")
        self.server_kind = server_kind or _cfg_server_kind()
        self._bad: set[str] = set()      # двоични файлове, които не станаха здрави → не се опитват пак
        self.url = f"http://127.0.0.1:{port}"
        self._proc: subprocess.Popen | None = None
        self._client: httpx.Client | None = None
        self._lock = threading.Lock()
        self.last_used = 0.0
        self.starts = 0
        self.last_timings: dict = {}      # последните „timings“ от сървъра (cache_n, prompt_n…)
        self._stop = threading.Event()
        threading.Thread(target=self._watch, name="pixie-llm-idle", daemon=True).start()

    # ---------------- процесът

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _healthy(self) -> bool:
        try:
            return httpx.get(self.url + "/health", timeout=1.0).status_code == 200
        except httpx.HTTPError:
            return False

    def _servers(self) -> list[str]:
        """Кои двоични файлове да пробва, по ред (първият здрав печели)."""
        if self._explicit:
            return [self.server]
        vk = str(BIN / "llama" / "llama-server.exe")
        cu = str(BIN / "llama-cuda" / "llama-server.exe")
        order = [vk] if self.server_kind == "vulkan" else [cu, vk]
        out = [s for s in order if Path(s).exists() and s not in self._bad]
        return out or [vk]

    def _spawn(self, exe: str) -> None:
        args = [exe, "-m", str(self.model), "--port", str(self.port), "--host", "127.0.0.1",
                "-ngl", str(self.gpu_layers), "-c", str(self.ctx), "--jinja", "-np", "1",
                "--reasoning-budget", "0", "--no-webui"]
        mmproj = self.model.parent / ("mmproj-" + self.model.name.split("-Q")[0] + "-BF16.gguf")
        if mmproj.exists():
            args += ["--mmproj", str(mmproj)]
        args += self.EXTRA_ARGS
        flags = (self.PRIORITY | NO_WINDOW) if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        self.server = exe
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      creationflags=flags)
        self.starts += 1
        log.info("llama-server пуснат (%s, pid %s)", Path(exe).parent.name, self._proc.pid)

    def _wait_healthy(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self.running:
                log.error("llama-server спря при пускане")
                self._proc = None
                return False
            if self._healthy():
                self.last_used = time.monotonic()
                return True
            time.sleep(0.1)
        return False

    def ensure(self, timeout: float = 90) -> bool:
        with self._lock:
            self.last_used = time.monotonic()
            if self.running and self._healthy():
                return True
            if self.running:
                return self._wait_healthy(timeout)
            if not self.model.exists():
                log.error("няма модел: %s", self.model)
                return False
            cands = self._servers()
            for i, exe in enumerate(cands):
                last = i == len(cands) - 1
                self._spawn(exe)
                if self._wait_healthy(timeout if last else min(timeout, 60)):
                    return True
                if not last:
                    log.warning("%s не стана здрав – пробвам следващия", exe)
                    self._bad.add(exe)
                    self._kill()
            return False

    def prewarm(self) -> None:
        """Започва да зарежда модела на заден план (вика се щом се чуе името)."""
        if not self.running:
            threading.Thread(target=self.ensure, name="pixie-llm-warm", daemon=True).start()
        else:
            self.last_used = time.monotonic()

    def _kill(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(8)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            log.info("llama-server спрян (освободена видео памет)")
        self._proc = None
        c, self._client = self._client, None     # връзките към стария процес вече не важат
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            self._kill()

    def shutdown(self) -> None:
        self._stop.set()
        self.stop()

    def _watch(self) -> None:
        while not self._stop.wait(5):
            if self.running and time.monotonic() - self.last_used > self.idle_unload_s:
                self.stop()

    # ---------------- заявки

    def _post(self, payload: dict, timeout: float = 60) -> dict:
        if not self.ensure():
            raise RuntimeError("моделът не тръгна")
        payload.setdefault("chat_template_kwargs", {"enable_thinking": False})
        for attempt in (0, 1):
            try:
                r = self._http().post(self.url + "/v1/chat/completions", json=payload, timeout=timeout)
                break
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError, httpx.ConnectError):
                if attempt:
                    raise
                self._drop_client()         # остаряла keep-alive връзка → нова
        r.raise_for_status()
        self.last_used = time.monotonic()
        return r.json()

    def _http(self) -> httpx.Client:
        """Един клиент с keep-alive – без нова връзка при всяка заявка."""
        c = self._client
        if c is None:
            c = self._client = httpx.Client(timeout=httpx.Timeout(30.0, connect=5.0),
                                            limits=httpx.Limits(max_keepalive_connections=2, keepalive_expiry=300))
        return c

    def _drop_client(self) -> None:
        c, self._client = self._client, None
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def _deltas(self, payload: dict, total: float = 90.0) -> Iterator[str]:
        """Текстът на отговора на парчета (SSE). Затварянето на генератора затваря и връзката."""
        if not self.ensure():
            raise RuntimeError("моделът не тръгна")
        payload = dict(payload, stream=True)
        payload.setdefault("chat_template_kwargs", {"enable_thinking": False})
        t_end = time.monotonic() + total
        got = False
        for attempt in (0, 1):
            try:
                with self._http().stream("POST", self.url + "/v1/chat/completions", json=payload) as r:
                    if r.status_code >= 400:
                        r.read()
                        raise RuntimeError(f"llama-server {r.status_code}: {r.text[:200]}")
                    for line in r.iter_lines():
                        now = time.monotonic()
                        self.last_used = now
                        if now > t_end:
                            raise TimeoutError("моделът мисли твърде дълго")
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            return
                        try:
                            obj = json.loads(data)
                        except ValueError:
                            continue
                        if obj.get("timings"):
                            self.last_timings = obj["timings"]
                        try:
                            delta = obj["choices"][0].get("delta", {}).get("content") or ""
                        except (KeyError, IndexError, AttributeError):
                            continue
                        if delta:
                            got = True
                            yield delta
                return
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError, httpx.ConnectError):
                if attempt or got:
                    raise
                self._drop_client()

    def respond(self, said: str, context: str = "", history: list[dict] | None = None) -> Iterator[tuple[str, object]]:
        """Един поточен отговор: първо ("action", {...}) веднага щом е известно, после (само за chat)
        ("say", изречение) за всяко готово изречение. generator.close() прекъсва заявката."""
        payload = {"messages": self._route_msgs(said, context, history, True), "max_tokens": 220,
                   "temperature": 0.3,
                   "response_format": {"type": "json_schema", "json_schema": {"name": "route", "schema": SCHEMA}}}
        parser = ReplyParser()
        gen = self._deltas(payload)
        try:
            for d in gen:
                for e in parser.feed(d):
                    yield e
                    if e[0] == "action" and e[1]["action"] != "chat":
                        return
                if parser.st == "done":
                    break
            yield from parser.finish()
        finally:
            gen.close()

    def _route_msgs(self, said: str, context: str, history: list[dict] | None, reply: bool) -> list[dict]:
        """Системният текст е със стабилно начало; датата и часът са най-накрая → кешът на подсказката се пази."""
        sys_msg = ROUTER
        if reply:
            sys_msg += (" Ако action е chat, попълни и reply – отговора на асистента, казан директно на потребителя, "
                        "в тази роля: " + persona(self.character, self.name))
        msgs = [{"role": "system", "content": sys_msg}]
        if context:
            msgs.append({"role": "system", "content": "Контекст: " + context})
        for h in (history or [])[-6:]:
            msgs.append({"role": h["role"], "content": h["content"]})
        msgs.append({"role": "user", "content": said})
        return msgs

    def route(self, said: str, context: str = "", history: list[dict] | None = None, reply: bool = True) -> dict:
        """Едно викане: какво да направи + (ако е разговор) готовия кратък отговор в „reply“ – по-бързо."""
        msgs = self._route_msgs(said, context, history, reply)
        d = self._post({"messages": msgs, "max_tokens": 220 if reply else 120, "temperature": 0.2,
                        "response_format": {"type": "json_schema", "json_schema": {"name": "route", "schema": SCHEMA}}},
                       timeout=30)
        txt = d["choices"][0]["message"].get("content") or "{}"
        txt = re.sub(r"^```(?:json)?|```$", "", txt.strip()).strip()
        try:
            out = json.loads(txt)
        except ValueError:
            out = {"action": "chat"}
        if out.get("action") not in ACTIONS:
            out["action"] = "chat"
        if out.get("reply"):
            out["reply"] = speakable(str(out["reply"]))
        return out

    def chat_stream(self, history: list[dict], max_tokens: int = 160) -> Iterator[str]:
        """Връща цели изречения едно след друго, още докато моделът пише."""
        msgs = [{"role": "system", "content": persona(self.character, self.name)}] + history
        yield from self._sentences({"messages": msgs, "max_tokens": max_tokens, "temperature": 0.7})

    def _sentences(self, payload: dict, total: float = 90.0) -> Iterator[str]:
        cut = Sentences()
        gen = self._deltas(payload, total)
        try:
            for d in gen:
                yield from cut.feed(d)
            yield from cut.flush()
        finally:
            gen.close()

    def chat(self, history: list[dict], max_tokens: int = 300) -> str:
        return " ".join(self.chat_stream(history, max_tokens))

    def summarize_stream(self, text: str, max_tokens: int = 220) -> Iterator[str]:
        """Обобщението по изречения, още докато се пише."""
        msgs = [{"role": "system", "content": persona(self.character, self.name)},
                {"role": "user", "content": i18n.prompt("Обобщи на български в 3-4 кратки изречения за слушане, "
                                                        "какво пише тук:") + "\n\n" + (text or "")[:12000]}]
        yield from self._sentences({"messages": msgs, "max_tokens": max_tokens, "temperature": 0.3}, 120.0)

    def summarize(self, text: str, max_tokens: int = 220) -> str:
        return " ".join(self.summarize_stream(text, max_tokens))

    @property
    def vision(self) -> bool:
        """Има ли частта за зрение (mmproj) до модела – тогава сървърът приема и картинки."""
        return (self.model.parent / ("mmproj-" + self.model.name.split("-Q")[0] + "-BF16.gguf")).exists()

    def see_stream(self, jpeg: bytes, question: str, max_tokens: int = 120) -> Iterator[str]:
        """Описание на картинка (снимка на екрана) по изречения. Картинката отива само до местния сървър."""
        import base64
        url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        msgs = [{"role": "system", "content": persona(self.character, self.name)},
                {"role": "user", "content": [{"type": "text", "text": question},
                                             {"type": "image_url", "image_url": {"url": url}}]}]
        yield from self._sentences({"messages": msgs, "max_tokens": max_tokens, "temperature": 0.3}, 120.0)

    def see(self, jpeg: bytes, question: str, max_tokens: int = 120) -> str:
        return " ".join(self.see_stream(jpeg, question, max_tokens))
