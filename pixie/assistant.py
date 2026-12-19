"""Диригентът: фраза от микрофона → чу ли името → какво иска → изпълни → кажи го.

Всичко, което действа (командите, моделът, браузърът), се вика от една работна нишка, по ред.

Бързият път (fast_listen): докато още говориш, фразата се преписва на отделна нишка – частично и при всяка
пауза – и затова:
  • щом чуе името си, Пикси реагира веднага (без звук) и буди модела;
  • кратките безопасни команди се изпълняват още при паузата (~0,2 s), без да се чака краят на фразата;
  • за разговор моделът започва да мисли още при паузата и отговорът тръгва, щом фразата свърши;
  • докато тя говори, можеш да я прекъснеш с името ѝ или със „стоп“."""

from __future__ import annotations

import collections
import logging
import re
import queue
import random
import threading
import time
from datetime import datetime
from typing import Protocol
from urllib.parse import quote_plus

import numpy as np
from rapidfuzz import fuzz

from . import commands, i18n, intents as intents_mod, packs as packs_mod
from .commands import Command
from .listen import FRAME
from .config import ART, support_line
from .llm import LLM, now_text, speakable
from .stt import SttWorker
from .text import find_number, sentences, split_wake, split_wake_raw

log = logging.getLogger("pixie.assistant")


class UI(Protocol):
    def state(self, s: str) -> None: ...          # idle | listening | thinking | talking | sleeping
    def bubble(self, text: str, who: str) -> None: ...  # who: "me" (Пикси) | "you"
    def side(self, s: str) -> None: ...           # left | right | other
    def visible(self, on: bool) -> None: ...
    def quit(self) -> None: ...


class NullUI:
    def state(self, s): pass
    def bubble(self, text, who): pass
    def side(self, s): pass
    def visible(self, on): pass
    def quit(self): pass


ACK = ["Добре!", "Веднага!", "Готово!", "Разбрано!", "Ей сега!"]
HEARD_NAME = ["Да?", "Слушам те!", "Кажи!", "Тук съм!"]

# ---------------------------------------------------------------- какво може да се изпълни още при паузата

# затворени команди: без свободен текст и без трудно обратими последици → може и преди края на фразата
EARLY = {
    "time", "date", "stop", "cancel", "help", "repeat", "pixie_side", "pixie_hide", "pixie_show", "pixie_sleep",
    "pixie_wake", "pixie_monitor", "voice_louder", "voice_quieter", "voice_faster", "voice_slower", "mute",
    "unmute", "volume_up", "volume_down", "volume_set", "media_pause", "media_play", "media_next", "media_prev",
    "timer", "timer_cancel", "browser_open", "tab_new", "back", "forward", "reload", "scroll", "read",
    "summarize", "open_result", "read_result", "yt_volume", "yt_seek", "tab_list", "tab_go", "voice_who",
    "mic_mode_off", "open_site",
}
INSTANT = EARLY   # старото име
# никога преди края на фразата и окончателния препис: затваряне, изход, писане и клавиши, говорене и писане
# към други хора, всичко със свободен текст
NEVER_EARLY = {
    "close_app", "tab_close", "browser_close", "pixie_quit", "type", "press", "mic_say", "mic_mode_on",
    "discord_msg", "search", "site_search", "youtube", "open_app", "remind", "chat", "pack",
    "voice_id", "screen_look", "ui_click",
}
# от тях – трудно обратимите: за тях в края на фразата винаги се прави нов, окончателен препис на целия звук
DESTRUCTIVE = {"close_app", "tab_close", "browser_close", "pixie_quit", "type", "press", "mic_say", "mic_mode_on",
               "discord_msg", "voice_id", "ui_click"}
# „затворени“ команди, които често продължават с още думи – чакат (краткия) край на фразата
_OPEN_ENDED = {
    "cancel": re.compile(r"откажи"),                                  # … таймера
    "back": re.compile(r"върни се"),                                  # … десет секунди / на таба / нагоре
    "scroll": re.compile(r"скролни|скролвай|превърти|scroll"),        # … нагоре / напред трийсет секунди
    "media_next": re.compile(r"прескочи|следваща|следващата"),        # … трийсет секунди / страница
    "media_prev": re.compile(r"предишна|предишната"),                 # … страница
    "media_play": re.compile(r"пусни (?:музиката|песента)"),          # … в ютуб
    "read": re.compile(r"(?:прочети|прочетете|чети|прочитай|read)(?: ми)?"),   # … първия резултат / в дискорд
}
_VOL_BARE = re.compile(r"по[- ](?:силно|тихо)|louder|quieter|volume (?:up|down)")
_RESULT_WORD = re.compile(r"(?:резултат|резултата|линк|линка|сайт|result|link)$")
_TENS = {"двайсет", "двадесет", "трийсет", "тридесет", "четирийсет", "четиридесет", "петдесет", "шейсет",
         "шестдесет", "седемдесет", "осемдесет", "деветдесет", "сто", "двеста", "триста", "twenty", "thirty",
         "forty", "fifty", "sixty"}
_SITE_NAMES = [a for _aliases in commands.SITES.values() for a in _aliases]
# имена на сайтове, които са начало на друго име („гугъл“ → „гугъл преводач“, „гугъл хром“)
_SITE_PREFIXES = {a for a in _SITE_NAMES if any(b.startswith(a + " ") for b in _SITE_NAMES)} | {"гугъл", "google"}

# очакван отговор на „Да го пратя ли?“
_YES = re.compile(r"(?:ами\s+)?(?:да|прати|изпрати|пращай|давай|окей|ок|добре|прати го|да прати|"
                  r"да го пратиш|yes|send)(?:\s+(?:го|моля|де))*")
_NO = re.compile(r"(?:не|недей|изтрий|изтрий го|откажи|отказ|не го пращай|не прати|no|cancel)"
                 r"(?:\s+(?:го|моля))*")
_FILLERS = {"ей", "хей", "ехо", "ало", "абе", "е", "hey", "hi", "ok", "окей", "оки", "мила", "ми", "о", "ох",
            "а", "ами", "эй", "ъ", "ъъ", "ъъъ", "ааа", "ммм", "примерно", "например", "значи", "така", "де",
            "бе", "хм", "хмм", "еми"}
# думи, с които изречение рядко свършва → вероятно ще продължи
_OPEN_TAIL = {"и", "или", "но", "а", "че", "да", "за", "на", "в", "във", "с", "със", "от", "до", "по", "при",
              "към", "без", "като", "ако", "защото", "когато", "който", "която", "което", "които", "където",
              "ми", "ти", "му", "го", "я", "ги", "си", "се", "ще", "е", "са", "съм", "един", "една", "едно",
              "the", "a", "to", "of", "and", "or"}


def early_ok(cmd: Command | None, speaking: bool = False) -> bool:
    """Може ли командата да се изпълни още при паузата, преди да е изтекла тишината в края на фразата?
    Да – само за затворени команди без свободен текст, без трудно обратими последици и без вероятно
    продължение („спри…“ → „…музиката“). Всичко останало чака края на фразата."""
    if cmd is None or cmd.intent not in EARLY:
        return False
    i, a, t = cmd.intent, cmd.args or {}, (cmd.text or "").strip()
    if i == "stop":                                   # докато тя говори, „спри“ значи точно това
        return speaking or t not in ("спри", "спри да говориш")
    rx = _OPEN_ENDED.get(i)
    if rx is not None and rx.fullmatch(t):
        return False
    words = t.split()
    if words and words[-1] in _TENS:                  # „на двайсет…“ → „…и пет“
        return False
    if i in ("volume_up", "volume_down"):             # без число често следва „…с двайсет“
        return bool(_VOL_BARE.fullmatch(t)) or find_number(t) is not None or words[-1:] in (["малко"], ["още"])
    if i == "yt_volume":
        return "level" in a or find_number(t) is not None or words[-1:] == ["малко"]
    if i == "yt_seek":                                # „превърти трийсет секунди…“ → „…назад“
        return bool(re.search(r"(?:^|\s)(?:напред|назад)(?:\s|$)", t)) or t.startswith("върни")
    if i == "open_result":                            # „отвори втория…“ → „…таб“
        return bool(_RESULT_WORD.search(t))
    if i == "open_site":                              # само познат сайт, не свободен адрес
        return a.get("url") in commands.SITES and commands.norm(str(a.get("name", ""))) not in _SITE_PREFIXES
    if i == "tab_go":
        q = str(a.get("query") or "").strip()
        return a.get("n") is not None or (bool(q) and (" " not in q or commands.match_site(q) is not None))
    return True


def looks_complete(text: str) -> bool:
    """Прилича ли казаното на завършено изречение? Ако да, краят на фразата се чака по-кратко."""
    t = (text or "").strip()
    if not t or t.endswith(("...", "…", ",", "-", "–", "—", ":", ";")):
        return False
    words = commands.norm(t).split()
    if not words:
        return False
    return t.endswith("?") or words[-1] not in _OPEN_TAIL


# „разкажи подробно“ на всички езици: по-дълъг отговор (първите шест са и за готовия отговор заедно с решението)
_LONGER = ("подробно", "разкажи", "обясни", "повече", "приказка", "история", "по-дълго", "детайлно")
_LONGER_OTHER = ("in detail", "explain", "more about", "story", "расскажи", "объясни", "подробнее", "сказку",
                 "историю", "erzähl", "erklär", "ausführlich", "geschichte", "cuéntame", "explica", "detalle",
                 "historia", "cuento")
_PLAY_WORDS = ("пусни", "play", "включи", "поставь", "spiel", "pon ", "reproduce")

_UNFINISHED = re.compile(r"(?:^|\s)и\s+(?:да\s+)?\S+$")


def unfinished(text: str) -> bool:
    """„…и да напишеш“, „…и пусни“, „…в“ – изречението очевидно продължава: не се изпълнява при паузата."""
    t = commands.norm(text)
    return bool(t) and (t.split()[-1] in _OPEN_TAIL or bool(_UNFINISHED.search(t)))


def agrees(prev: str, text: str) -> bool:
    """Правилото за съгласие: по-ранният препис на същата фраза (частичен, по-къс) не бива да противоречи на
    новия. Последната му дума не се брои – може да е била прекъсната по средата."""
    a = commands.norm(prev or "").split()[:-1]
    b = commands.norm(text or "").split()
    if not a:
        return True
    if len(a) > len(b):
        return False
    return fuzz.ratio(" ".join(a), " ".join(b[:len(a)])) >= 60


def same_command(a: Command | None, b: Command | None) -> bool:
    return a is not None and b is not None and a.intent == b.intent and a.args == b.args


class _Spec:
    """Моделът мисли на своя нишка – още от паузата („спекулативно“). Каквото върне, се чете от опашката:
    ("action", {...}) и ("say", изречение) от llm.respond, или ("route", {...}) от стария llm.route;
    накрая ("end", None), при грешка – ("error", exc). cancel() изхвърля всичко и затваря заявката."""

    def __init__(self, llm, text: str, ctx: str, history: list[dict], prepare=None, on_ready=None):
        self.llm = llm
        self.text = text
        self.ctx = ctx
        self.history = history
        self.prepare = prepare          # speaker.prepare: първото изречение се синтезира предварително
        self.on_ready = on_ready        # вика се веднъж, щом има какво да се каже или направи
        self.q: queue.Queue = queue.Queue()
        self.cancelled = threading.Event()
        self.committed = False          # фразата е свършила и отговорът вече се използва
        self.t0 = time.monotonic()
        self.t_first = 0.0
        self._told = False
        self.thread = threading.Thread(target=self._run, name="pixie-spec", daemon=True)
        self.thread.start()

    def cancel(self) -> None:
        self.cancelled.set()

    def _ready(self) -> None:
        if self._told:
            return
        self._told = True
        self.t_first = time.monotonic()
        if self.on_ready is not None and not self.cancelled.is_set():
            try:
                self.on_ready(self)
            except Exception:
                log.exception("спекулация")

    def _run(self) -> None:
        gen = None
        try:
            if hasattr(self.llm, "respond"):
                gen = self.llm.respond(self.text, self.ctx, self.history)
                said = 0
                for kind, payload in gen:
                    if self.cancelled.is_set():
                        break
                    self.q.put((kind, payload))
                    if kind == "say":
                        said += 1
                        if said == 1 and self.prepare is not None and not self.committed:
                            try:
                                self.prepare(speakable(str(payload)))
                            except Exception:
                                log.exception("prepare")
                        self._ready()
                    elif kind == "action" and (payload or {}).get("action", "chat") != "chat":
                        self._ready()
            else:
                try:
                    r = self.llm.route(self.text, self.ctx, history=self.history)
                except TypeError:                   # стар/фалшив модел без history
                    r = self.llm.route(self.text, self.ctx)
                if not self.cancelled.is_set():
                    self.q.put(("route", r))
        except Exception as exc:
            log.exception("моделът")
            self.q.put(("error", exc))
        finally:
            if gen is not None and hasattr(gen, "close"):
                try:
                    gen.close()                     # прекъсва заявката към сървъра
                except Exception:
                    pass
            self.q.put(("end", None))
            self._ready()


class _Seg:
    """Една фраза, докато още се говори. Пипат я три нишки (микрофон, преписи, работната) – промените,
    от които зависи решение, са под Assistant._lock."""

    def __init__(self, seg_id: int, t_start: float):
        self.id = seg_id
        self.t_start = t_start
        self.awake = False              # при началото ѝ е слушала и без името
        self.barge = False              # започнала е, докато Пикси говори
        self.sleeping = False
        self.voiced = 0                 # кадри с глас досега
        self.frames = 0
        self.silence_ms = 0
        self.t_voice = t_start          # кога е бил последният глас
        self.looks = 0                  # преписи, докато още не е ясно към нея ли е
        self.partial_busy = False       # частичен препис още се прави → следващият изчаква
        self.passes = 0                 # всички преписи за тази фраза
        self.addressed: bool | None = None   # None = още не е ясно
        self.t_wake = 0.0               # кога е чуто името (0 = не е)
        self.job_voiced = -1            # препис на пауза, който още се прави (покрива толкова глас)
        self.text: str | None = None    # последният препис на пауза…
        self.text_voiced = -1           # …и колко глас покрива
        self.text_frames = 0
        self.t_text = 0.0
        self.prev_text = ""             # по-ранен препис на същата фраза (за правилото за съгласие)
        self.confirm = ""               # early_agree: чака втори препис на същата пауза
        self.plan = ""                  # early | cmd | final | chat | name | wait | ignore
        self.body = ""                  # казаното без името (и слято с предишното, ако е продължение)
        self.cmd: Command | None = None
        self.complete = False
        self.end_ms = 0
        self.spec_at = 0                # от колко тишина нататък моделът започва да мисли
        self.early_sent = -1
        self.spec: _Spec | None = None
        self.final = False              # фразата е свършила и вече се изпълнява (преписът само се чака)
        self.done = False               # изпълнена предсрочно или изхвърлена
        self.stopped = False            # вече е прекъснала говоренето на Пикси
        self.ready = threading.Event()  # преписът за текущата пауза е готов


class Assistant:
    def __init__(self, cfg: dict, speaker, stt_fast=None, stt_full=None, llm: LLM | None = None,
                 browser=None, apps=None, pc=None, ui: UI | None = None, brave=None,
                 intents=None, packs=None, voiceid=None, screen=None, clicker=None):
        self.cfg = cfg
        self.voice = voiceid                  # гласът на стопанина (voiceid.VoiceId) или None
        self.screen = screen                  # снимка на екрана (модулът screen или подменен)
        self.clicker = clicker                # цъкане по бутони (модулът ui_click или подменен)
        self.save_cfg = None                  # app.py слага функция, която записва настройките
        self._enroll: dict | None = None      # учи гласа: следващите фрази са записи, не команди
        self._voice_note = 0.0
        self._last_query = ""                 # последното търсене („потърси го в Ютуб“)
        self._yt_at = -1e9                    # кога последно е отваряла/търсила в Ютуб
        self.speaker = speaker
        self.stt_fast = stt_fast
        self.stt_full = stt_full or stt_fast
        self.llm = llm
        self.browser = browser
        self.brave = brave
        self.intents = intents          # IntentMatcher (смисъл) или None → всичко е както преди
        self.packs = packs              # PackStore (свои команди) или None
        self.apps = apps
        self.pc = pc
        self.intent_high = float(cfg.get("intent_high", 0.75))
        self.intent_margin = float(cfg.get("intent_margin", 0.02))
        if packs is not None:
            if intents is not None:
                packs.on_change = lambda: intents.set_extra(packs.phrases())
            try:
                if not packs.check(force=True) and intents is not None:      # вече е прочетен: само подаваме изреченията
                    intents.set_extra(packs.phrases())
            except Exception:
                log.exception("свои команди")
        self.ui: UI = ui or NullUI()
        self.wake_words = i18n.wake_words(cfg.get("wake_words") or ["pixie"], cfg.get("language"), self._wake_extra())
        self.q: queue.Queue = queue.Queue()
        self.history: list[dict] = []
        self.awake_until = 0.0          # прозорец, в който слуша и без името
        self.last_interaction = 0.0     # кога за последно се е говорило с нея
        self.sleeping = False
        self.push_to_talk = False
        self.mic_mode = False          # всички отговори и в микрофона (Discord)
        self.pending: dict | None = None  # написано съобщение, което чака „да“/„не“
        self.last_said = ""
        self.page_text = ""
        self.timers: list[threading.Timer] = []
        self.handled: list[Command] = []  # за тестовете
        self.done_segs: set[int] = set()  # стар път (on_early): фрази, изпълнени още при ранната пауза
        self.chimed_segs: set[int] = set()
        # ---- бързият път
        self.fast = bool(cfg.get("fast_listen", True))
        self.barge_in = bool(cfg.get("barge_in", True))
        self.spec_llm = bool(cfg.get("spec_llm", True))
        self.early_agree = bool(cfg.get("early_agree", False))
        self.beam = int(cfg.get("stt_beam", 3))
        self.early_ms = int(cfg.get("early_ms", 210))
        self.end_ms = int(cfg.get("end_silence_ms", 600))
        self.end_cmd_ms = int(cfg.get("end_cmd_ms", 300))
        self.end_chat_ms = int(cfg.get("end_chat_ms", 420))
        self.end_name_ms = int(cfg.get("end_name_ms", 450))
        self.end_long_ms = int(cfg.get("end_long_ms", 900))
        self.join_s = float(cfg.get("join_ms", 1200)) / 1000.0
        self.max_looks = int(cfg.get("partial_max", 3))
        self.stt_sync = False            # тестове: преписите се правят на място, без отделна нишка
        self._lock = threading.RLock()
        self._segs: dict[int, _Seg] = {}
        self._segr = None                # Segmenter-ът, от който идват събитията (за рязане и края на тишината)
        self._stt: SttWorker | None = None
        self._warming = 0.0
        self._abort = threading.Event()  # прекъсни текущия отговор (стоп с глас, продължение на въпроса)
        self._said: collections.deque = collections.deque(maxlen=40)   # какво казва тя (за да не се чуе сама)
        self._say_end = 0.0
        self._spoke_at = 0.0             # кога последно е спряла да говори
        self._last: dict | None = None   # последната изпълнена фраза (за „усили звука… с двайсет“)
        self._last_cmd: Command | None = None
        self._chat_hist: int | None = None
        self._cur_spec: _Spec | None = None
        self._cur_audio: np.ndarray | None = None    # звукът на фразата, ако текстът ѝ е от преписа при паузата
        self._utt: dict | None = None    # измерване на фразата, която се изпълнява в момента
        self._utt_wait: dict | None = None
        self.latency: collections.deque = collections.deque(maxlen=int(cfg.get("latency_keep", 200)))
        self.counters: collections.Counter = collections.Counter()
        self.trace: collections.deque = collections.deque(maxlen=600)   # (кога, фраза, какво, подробност) – само в паметта
        if getattr(speaker, "on_first_audio", "няма") is None:
            speaker.on_first_audio = self.first_audio
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, name="pixie-brain", daemon=True)
        self._worker.start()

    # ---------------- вход

    def on_phrase(self, audio: np.ndarray, seg_id: int | None = None) -> None:
        """От нишката на микрофона – само слага в опашката."""
        if self.q.qsize() < 4:
            self.q.put(("audio", audio, seg_id))

    def on_early(self, audio: np.ndarray, seg_id: int) -> None:
        """Стар вход (Segmenter.on_early): звукът до ранната пауза. Новият път е on_listen_event."""
        if self.q.qsize() < 3:
            self.q.put(("early_audio", audio, seg_id))

    def on_text(self, text: str, addressed: bool = True) -> None:
        """Текст директно (тестове, бутон в менюто)."""
        self.q.put(("text", text, addressed))

    def _chimed_recently(self) -> bool:
        return time.monotonic() - getattr(self, "_last_chime", 0) < 3

    def speech_ended(self) -> None:
        """Вика се, когато тя спре да говори: слуша още малко без името (за да продължи разговорът)."""
        self._spoke_at = time.monotonic()
        if time.monotonic() - self.last_interaction < 180 and not self.sleeping:
            self.awake_until = max(self.awake_until, time.monotonic() + self.cfg.get("follow_up_s", 10.0))
            self.ui.state("listening")

    def listen_now(self) -> None:
        """Клик върху Пикси: спира да говори и слуша без името."""
        self.speaker.stop()
        self._say_end = time.monotonic()
        self.push_to_talk = True
        self.awake_until = time.monotonic() + self.cfg.get("follow_up_s", 10.0)
        self.ui.state("listening")

    def min_voiced_ms(self) -> int:
        """Колко говор трябва да има във фразата, за да се брои (пита го Segmenter в края ѝ). Докато чака
        отговор („да“/„не“), слуша без името или самата тя говори („стоп“), минава и съвсем кратка дума."""
        if self.pending is not None or self._awake() or self._speaking():
            return int(self.cfg.get("min_voiced_awake_ms", 120))
        return int(self.cfg.get("min_voiced_ms", 300))

    def first_audio(self, t: float | None = None) -> None:
        """speaker.on_first_audio: първият звук от отговора е стигнал до звуковата карта."""
        u = self._utt or self._utt_wait
        if u is None or not u["t_say"] or u["t_audio"]:
            return
        u["t_audio"] = float(t) if t else time.monotonic()
        if u is self._utt_wait:
            self._utt_wait = None
            self._utt_log(u)

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Тестове и измервания: чака да няма нищо за преписване и нищо в опашката."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            w = self._stt
            if (w is None or w.idle) and not self.q.unfinished_tasks and (w is None or w.idle):
                return True
            time.sleep(0.001)
        return False

    def shutdown(self) -> None:
        self._stop.set()
        self._abort.set()
        self.q.put(("quit",))
        for t in self.timers:
            t.cancel()
        with self._lock:
            segs, self._segs = list(self._segs.values()), {}
        for st in segs:
            self._drop_seg(st)
        w = self._stt
        if w is not None:
            w.shutdown()
        if self._cur_spec is not None:
            self._cur_spec.cancel()

    def _run(self) -> None:
        while not self._stop.is_set():
            item = self.q.get()
            if item[0] == "quit":
                self.q.task_done()
                break
            self._abort.clear()
            try:
                if item[0] == "early":
                    self._handle_early(item[1], item[2])
                elif item[0] == "early_audio":
                    self._handle_early_audio(item[1], item[2])
                elif item[0] == "audio":
                    self._handle_phrase(item[1], item[2] if len(item) > 2 else None)
                else:
                    self._handle_text_input(item[1], item[2])
            except Exception:
                log.exception("грешка при обработка")
                self.say("Опа, нещо се обърка. Пробвай пак.")
            finally:
                self._cur_audio = None
                spec, self._cur_spec = self._cur_spec, None
                if spec is not None:
                    spec.cancel()
                self._utt_end()
                if not self.speaker.speaking:
                    self.ui.state("sleeping" if self.sleeping else
                                  ("listening" if time.monotonic() < self.awake_until else "idle"))
                self.q.task_done()

    # ---------------- измерване: край на говора → текст → действие → глас → звук

    def _utt_begin(self, st: _Seg | None, how: str, t_text: float = 0.0) -> dict:
        now = time.monotonic()
        old, self._utt_wait = self._utt_wait, None
        if old is not None:
            self._utt_log(old)                      # предишната така и не чу първия си звук
        u = {"seg": st.id if st is not None else None, "how": how, "intent": "",
             "t_end": st.t_voice if st is not None else now, "t_text": t_text or now, "t_action": 0.0,
             "t_llm": 0.0, "t_say": 0.0, "t_audio": 0.0, "t_wake": st.t_wake if st is not None else 0.0,
             "passes": st.passes if st is not None else 0, "barge": bool(st is not None and st.barge)}
        self._utt = u
        self.latency.append(u)
        return u

    def _utt_end(self) -> None:
        u, self._utt = self._utt, None
        if u is None:
            return
        if u["t_say"] and not u["t_audio"] and getattr(self.speaker, "on_first_audio", None) is not None:
            self._utt_wait = u                      # редът се пише, щом тръгне звукът (first_audio)
        else:
            self._utt_log(u)

    def _utt_log(self, u: dict) -> None:
        def ms(key: str):
            return round((u[key] - u["t_end"]) * 1000) if u[key] else None
        u["text_ms"], u["action_ms"], u["say_ms"] = ms("t_text"), ms("t_action"), ms("t_say")
        u["audio_ms"], u["wake_ms"] = ms("t_audio"), ms("t_wake")
        if u.get("logged"):
            return
        u["logged"] = True

        def show(v) -> str:
            return "—" if v is None else f"{v} ms"
        log.info("бързина: фраза %s (%s, %s) | край на говора → текст %s → действие %s → глас %s → звук %s",
                 u["seg"] if u["seg"] is not None else "текст", u["how"], u["intent"] or "нищо",
                 show(u["text_ms"]), show(u["action_ms"]), show(u["say_ms"]), show(u["audio_ms"]))

    # ---------------- бързият път: докато още се говори (нишката на микрофона и нишката за преписи)

    def _awake(self) -> bool:
        return self.push_to_talk or time.monotonic() < self.awake_until

    def _tr(self, st: _Seg | None, what: str, detail=None) -> None:
        """Следа за тестовете и измерванията (не се записва никъде)."""
        self.trace.append((time.monotonic(), st.id if st is not None else None, what, detail))

    def _speaking(self) -> bool:
        return bool(getattr(self.speaker, "speaking", False))

    def _stt_worker(self) -> SttWorker:
        w = self._stt
        if w is None:
            w = self._stt = SttWorker(self.stt_full, sync=self.stt_sync)
        return w

    def on_listen_event(self, kind: str, seg) -> None:
        """От нишката на микрофона (Segmenter.on_event): какво става с фразата, докато още се говори."""
        if not self.fast or self.stt_full is None or self._stop.is_set():
            return
        fn = getattr(self, "_ev_" + kind, None)
        if fn is not None:
            fn(seg)

    def _sync(self, st: _Seg, seg) -> None:
        st.voiced, st.frames, st.silence_ms, st.t_voice = seg.voiced, len(seg.buf), seg.silence_ms, seg.t_voice

    def _ev_start(self, seg) -> None:
        st = _Seg(seg.seg_id, seg.t_start)
        st.voiced = seg.voiced
        st.awake = self._awake()
        st.sleeping = self.sleeping
        st.barge = self.barge_in and self._speaking()
        st.end_ms = self.end_ms
        self._segr = seg
        with self._lock:
            self._segs[st.id] = st
            stale = [self._segs.pop(k) for k in list(self._segs) if k < st.id - 6]
        for old in stale:
            self._drop_seg(old)
        self.counters["segments"] += 1
        self._tr(st, "start", {"awake": st.awake, "barge": st.barge})
        # частични преписи – само докато не е ясно към нея ли е (или за да я прекъснеш, докато говори)
        seg.partials = not st.sleeping and (st.barge or not st.awake)
        stt = self.stt_full
        if getattr(stt, "loaded", True) is False and hasattr(stt, "warm") and time.monotonic() - self._warming > 20:
            self._warming = time.monotonic()        # моделът е бил освободен → зарежда се, докато още говориш
            threading.Thread(target=stt.warm, name="pixie-stt-warm", daemon=True).start()

    def _ev_partial(self, seg) -> None:
        st = self._segs.get(seg.seg_id)
        if st is None or st.done or st.sleeping or st.stopped or st.looks >= self.max_looks or \
                (st.addressed is not None and not st.barge):
            seg.partials = False                    # вече е ясно (или стига толкова) → без повече частични
            return
        if st.partial_busy:
            return                                  # предишният още не е готов (заета видеокарта) → без опашка
        st.looks += 1
        st.partial_busy = True
        self._submit(st, seg.audio(), "partial", seg.voiced, len(seg.buf))

    def _ev_pause(self, seg) -> None:
        st = self._segs.get(seg.seg_id)
        if st is None or st.done:
            return
        self._sync(st, seg)
        if st.sleeping:
            return                                  # насън: един препис – в края на фразата
        if not st.barge and not st.awake:
            if st.addressed is False:
                return                              # не е към нея: без повече преписи до края (името може да е накрая)
            if st.addressed is None:
                if st.looks >= self.max_looks:
                    return
                st.looks += 1
        self._submit(st, seg.audio(), "pause", seg.voiced, len(seg.buf))

    def _ev_tick(self, seg) -> None:
        st = self._segs.get(seg.seg_id)
        if st is None or st.done:
            return
        self._sync(st, seg)
        if st.confirm == "want" and st.text_voiced == st.voiced:
            st.confirm = "sent"                     # early_agree: втори препис на същата пауза
            self._submit(st, seg.audio(), "confirm", seg.voiced, len(seg.buf))
        self._maybe_act(st)

    def _ev_resume(self, seg) -> None:
        st = self._segs.get(seg.seg_id)
        if st is None or st.done:
            return
        self._sync(st, seg)
        with self._lock:
            spec, st.spec = st.spec, None
            st.plan, st.cmd, st.confirm = "", None, ""
            st.ready.clear()
        if spec is not None:                        # продължи да говори → предположението отпада
            spec.cancel()
            self.counters["spec_cancelled"] += 1
            self._tr(st, "spec_cancel")
        st.end_ms = self.end_ms
        seg.set_end(st.id, self.end_ms)

    def _ev_end(self, seg) -> None:
        st = self._segs.get(seg.seg_id)
        if st is not None:
            self._sync(st, seg)

    def _ev_drop(self, seg) -> None:
        with self._lock:
            st = self._segs.pop(seg.seg_id, None)
        if st is not None:
            self._drop_seg(st)
            self._tr(st, "drop")
        self.counters["dropped"] += 1

    def _ev_cut(self, seg) -> None:
        with self._lock:
            self._segs.pop(seg.seg_id, None)
        self.counters["cut"] += 1
        self.trace.append((time.monotonic(), seg.seg_id, "cut", None))

    def _drop_seg(self, st: _Seg) -> None:
        st.done = True
        spec, st.spec = st.spec, None
        if spec is not None:
            spec.cancel()
        st.ready.set()

    def _set_end(self, st: _Seg, ms: int) -> None:
        st.end_ms = ms
        seg = self._segr
        if seg is not None and hasattr(seg, "set_end"):
            seg.set_end(st.id, ms)

    def _submit(self, st: _Seg, audio: np.ndarray, kind: str, voiced: int, frames: int) -> None:
        if kind != "partial":
            st.job_voiced = voiced
            st.ready.clear()
        st.passes += 1
        self.counters[kind] += 1
        if kind != "partial" and self.voice is not None and self._enroll is None and not self.push_to_talk:
            self.voice.start((st.id, voiced), audio)    # „ти ли си“ се проверява, докато върви преписът
        self._stt_worker().submit(audio, self._on_stt, beam=1 if kind == "partial" else self.beam,
                                  tag=(st.id, kind, voiced, frames))

    def _on_stt(self, text: str | None, tag: tuple, seconds: float) -> None:
        """Преписът е готов (нишката за преписи)."""
        seg_id, kind, voiced, frames = tag
        st = self._segs.get(seg_id)
        if st is None or st.done:
            return
        if kind == "partial":
            st.partial_busy = False
        if text is None:                            # изместена от по-нова заявка (или грешка)
            if kind != "partial" and st.job_voiced == voiced:
                st.job_voiced = -1
                st.ready.set()
            return
        now = time.monotonic()
        if kind == "partial":
            self._heard_partial(st, text, now)
        else:
            self._heard_pause(st, text, voiced, frames, now, kind == "confirm")

    def _name_like(self, word: str) -> bool:
        """Може ли това да е (още недоизречено или зле чуто) името ѝ?"""
        if len(word) < 2:
            return False
        for ww in self.wake_words:
            ww = ww.lower()
            if ww.startswith("!"):               # „!зора“ – дума, която НЕ е името (виж text._is_wake)
                continue
            if ww.startswith(word) or fuzz.ratio(word, ww) >= 60:
                return True
        return False

    def _clearly_not_for_her(self, text: str) -> bool:
        """Първата истинска дума не е името ѝ и не прилича на него → фразата не започва с обръщение."""
        for w in commands.norm(text).split()[:4]:
            if w in _FILLERS:
                continue
            return not self._name_like(w)
        return False                                # само „ей“, „хей“… или нищо – още не е ясно

    def _wake_react(self, st: _Seg, now: float) -> None:
        """Чу името си, докато още говориш: показва го веднага (без звук) и буди модела."""
        st.addressed = True
        if st.t_wake:
            return
        st.t_wake = now
        self.counters["wake_live"] += 1
        self._tr(st, "wake")
        if self.sleeping:
            return
        self.ui.state("listening")
        if self.llm is not None and hasattr(self.llm, "prewarm"):
            try:
                self.llm.prewarm()
            except Exception:
                log.exception("prewarm")

    def _heard_partial(self, st: _Seg, text: str, now: float) -> None:
        st.prev_text = text
        self._tr(st, "partial", text)
        if not text:
            return
        heard = split_wake(text, self.wake_words, allow_end=False)[0]
        if st.barge:
            if self._barge_ok(st, text, heard):
                self._interrupt(st)
                if heard:
                    self._wake_react(st, now)
            return
        if heard:
            self._wake_react(st, now)
        elif st.addressed is None and not st.awake and self._clearly_not_for_her(text):
            st.addressed = False                    # повече частични няма; последният препис в края остава

    def _heard_pause(self, st: _Seg, text: str, voiced: int, frames: int, now: float, second: bool) -> None:
        with self._lock:
            if st.job_voiced == voiced:
                st.job_voiced = -1
            first = st.text if (second and st.text_voiced == voiced) else None
            prev = "" if second else st.prev_text
            if not second:
                st.prev_text = text
            st.text, st.text_voiced, st.text_frames, st.t_text = text, voiced, frames, now
            stale = voiced != st.voiced             # междувременно е продължил да говори
            if st.final:                            # фразата вече свърши – работната нишка чака точно този препис
                st.ready.set()
                return
        heard, rest = split_wake_raw(text, self.wake_words) if text else (False, "")
        if stale:
            if text and st.barge:
                if self._barge_ok(st, text, heard):
                    self._interrupt(st)
            elif text and split_wake(text, self.wake_words, allow_end=False)[0]:
                self._wake_react(st, now)
            elif text and st.addressed is None and not st.awake and self._clearly_not_for_her(text):
                st.addressed = False
            return
        self._plan(st, text, heard, rest, prev, first)
        self._tr(st, "pause", {"text": text, "plan": st.plan, "end_ms": st.end_ms, "voiced": voiced})
        st.ready.set()
        self._maybe_act(st)

    def _plan(self, st: _Seg, text: str, heard: bool, rest: str, prev: str, first: str | None) -> None:
        """Какво да стане с казаното дотук (препис при пауза): да се изпълни веднага, да почне да мисли
        моделът, колко тишина да чакаме за край на фразата."""
        body = (rest if heard else text).strip()
        st.body, st.cmd, st.plan, st.spec_at, st.complete = body, None, "wait", 0, False
        if not text or st.sleeping or self.sleeping or self._enroll is not None:
            return self._set_end(st, self.end_ms)
        speaking = self._speaking()
        if st.barge or (self.barge_in and speaking):
            if not self._barge_ok(st, text, heard):
                st.plan = "ignore"
                return self._set_end(st, self.end_ms)
            self._interrupt(st)
        elif not (heard or st.awake or self._awake()):
            if st.addressed is None and self._clearly_not_for_her(text):
                st.addressed = False
            return self._set_end(st, self.end_ms)
        elif self._echo_tail() and self._is_echo(text):
            st.plan = "ignore"
            return self._set_end(st, self.end_ms)
        if heard:
            self._wake_react(st, time.monotonic())
        st.addressed = True
        if self.pending is not None:
            return self._set_end(st, self.end_ms)   # чака „да“/„не“ → само с окончателния препис
        if heard and not body:
            st.plan = "name"
            return self._set_end(st, self.end_name_ms)
        eff = self._joined(st, body)
        st.body = eff
        if len([p for p in self.SPLIT.split(eff) if p.strip()]) > 1:
            st.plan = "cmd"                         # няколко команди наведнъж → в края на фразата
            return self._set_end(st, self.end_ms)
        cmd = st.cmd = self._parse(eff)
        if cmd is not None:
            if cmd.intent not in EARLY:
                # свободен текст → обичайният край на фразата; трудно обратимите – и с нов окончателен препис
                st.plan = "final" if cmd.intent in DESTRUCTIVE else "slow"
                return self._set_end(st, self.end_ms)
            st.plan = "cmd"
            if unfinished(body):                    # „…и да напишеш“ → чака продължението, не реже при паузата
                return self._set_end(st, self.end_long_ms)
            if eff == body and early_ok(cmd, speaking or st.stopped) and agrees(prev, text):
                if first is not None:               # early_agree: двата преписа на паузата трябва да съвпаднат
                    h1, r1 = split_wake_raw(first, self.wake_words)
                    b1 = (r1 if h1 else first).strip()
                    st.plan = "early" if same_command(commands.parse(b1, raw=b1), cmd) else "cmd"
                    st.confirm = ""
                elif self.early_agree:
                    st.confirm = "want"             # следващият тих кадър пуска втори препис
                else:
                    st.plan = "early"
            return self._set_end(st, self.end_cmd_ms)
        st.plan = "chat"                            # не е команда → разговор (решава моделът)
        st.complete = looks_complete(body)
        if self.llm is None:
            return self._set_end(st, self.end_chat_ms if st.complete else self.end_long_ms)
        if self.spec_llm:
            st.spec_at = self.early_ms if st.complete else self.end_chat_ms
        # завършено изречение: краят идва, щом моделът има какво да каже (_spec_ready), най-късно след end_ms
        return self._set_end(st, self.end_ms if st.complete else self.end_long_ms)

    def _maybe_act(self, st: _Seg) -> None:
        """Преписът за тази пауза е готов и тишината е достатъчна → действай (вика се и от двете нишки)."""
        with self._lock:
            if st.done or st.text is None or st.text_voiced != st.voiced:
                return
            if st.plan == "early":
                if st.early_sent != st.voiced and st.silence_ms >= self.early_ms and self.q.qsize() < 6:
                    st.early_sent = st.voiced
                    self.q.put(("early", st, st.voiced))
            elif st.plan == "chat" and st.spec is None and st.spec_at and st.silence_ms >= st.spec_at:
                self.counters["spec"] += 1
                self._tr(st, "spec", st.body)
                st.spec = _Spec(self.llm, st.body, self._context(False), list(self.history),
                                prepare=getattr(self.speaker, "prepare", None),
                                on_ready=lambda spec, st=st: self._spec_ready(st, spec))

    def _spec_ready(self, st: _Seg, spec: _Spec) -> None:
        """Моделът вече има какво да каже → щом тишината стигне end_chat_ms, фразата свършва."""
        with self._lock:
            if st.done or st.spec is not spec or not st.complete or st.text_voiced != st.voiced:
                return
            if st.end_ms > self.end_chat_ms:
                self._set_end(st, self.end_chat_ms)

    def _joined(self, st: _Seg | None, body: str) -> str:
        """Ако фразата е продължение на току-що изпълнената („усили звука“ … „с двайсет“), връща цялото."""
        last = self._last
        if last is None or st is None or not body or st.t_start - last["t_voice"] > self.join_s:
            return body
        if commands.parse(body, raw=body) is not None:
            return body                             # самостоятелна команда
        if all(w in _FILLERS or w in _OPEN_TAIL for w in commands.norm(body).split()):
            return body                             # „примерно…“, „ами…“ не е продължение на командата
        return (last["text"] + " " + body).strip()

    # ---- прекъсване с глас и собственото ѝ ехо

    def _echo_tail(self) -> bool:
        return self._speaking() or time.monotonic() - self._spoke_at < 1.5

    def _is_echo(self, text: str) -> bool:
        """Това нейният собствен глас ли е, върнал се през микрофона? (сравнява с казаното от нея току-що)"""
        heard = commands.norm(text)
        if len(heard) < 3:
            return False
        now = time.monotonic()
        recent = self._echo_tail()
        for start, end, said in reversed(self._said):
            if not (start - 1.0 <= now <= end + 1.5 or (recent and now - start < 30)):
                continue
            if len(heard) >= 8:
                if fuzz.partial_ratio(heard, said) >= 85:
                    return True
            elif f" {heard} " in f" {said} ":
                return True
        return False

    def _reply_kind(self, text: str) -> str | None:
        """„да“/„не“ на въпроса „Да го пратя ли?“"""
        low = commands.norm(text)
        if _YES.fullmatch(low):
            return "yes"
        if _NO.fullmatch(low):
            return "no"
        return None

    def _barge_ok(self, st: _Seg | None, text: str, heard: bool) -> bool:
        """Докато тя говори, приема само: фраза с името ѝ, гола „стоп“ дума, очакван отговор („да“/„не“) или
        продължение на току-що казаното от теб – и то ако не е собственият ѝ глас."""
        if not (text or "").strip():
            return False
        if self._is_echo(text):
            self.counters["echo"] += 1
            return False
        if heard:
            return True
        cmd = commands.parse(text, raw=text)
        if cmd is not None and cmd.intent == "stop":
            return True
        if self.pending is not None and self._reply_kind(text) is not None:
            return True
        last = self._last
        return last is not None and st is not None and st.t_start - last["t_voice"] <= self.join_s

    def _interrupt(self, st: _Seg | None = None) -> None:
        """Прекъсва я веднага (още от нишката за преписи): спира гласа и отговора, който се готви."""
        if st is not None:
            if st.stopped:
                return
            st.stopped = True
        if not self._speaking() and self._utt is None:
            return
        self._abort.set()
        self.counters["barge"] += 1
        self._tr(st, "barge")
        self._say_end = time.monotonic()
        try:
            self.speaker.stop()
        except Exception:
            log.exception("stop")

    # ---------------- от звук до текст (работната нишка)

    def _save_phrase(self, audio: np.ndarray, text: str) -> None:
        """Отстраняване на проблеми: пази последните 20 фрази в data/logs/phrases (само локално)."""
        try:
            import soundfile as sf
            from .config import DATA
            d = DATA / "logs" / "phrases"
            d.mkdir(parents=True, exist_ok=True)
            name = time.strftime("%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}.wav"
            sf.write(str(d / name), audio, 16000)
            (d / (name[:-4] + ".txt")).write_text(text, encoding="utf-8")
            files = sorted(d.glob("*.wav"))
            for f in files[:-20]:
                f.unlink(missing_ok=True)
                f.with_suffix(".txt").unlink(missing_ok=True)
        except Exception:
            log.exception("save phrase")

    def _handle_early(self, st: _Seg, voiced: int) -> None:
        """Кратка безопасна команда – изпълнява се още при паузата; фразата се реже дотук."""
        if self._enroll is not None or not self._voice_ok((st.id, voiced), None, True):
            return
        with self._lock:
            if st.done or st.voiced != voiced or st.cmd is None or st.plan != "early" or \
                    self.sleeping or self.pending is not None:
                return                              # междувременно е продължил да говори (или нещо се смени)
            st.done = True
            text, body, cmd, frames = st.text or "", st.body, st.cmd, st.text_frames
            self._segs.pop(st.id, None)
        seg = self._segr
        if seg is not None and hasattr(seg, "cut"):
            seg.cut(st.id, frames)                  # каквото кажеш оттук нататък е нова фраза
        now = time.monotonic()
        u = self._utt_begin(st, "early", st.t_text)
        u["intent"] = cmd.intent
        self.counters["early"] += 1
        self._tr(st, "early", {"text": body, "intent": cmd.intent, "args": dict(cmd.args)})
        if self.cfg.get("log_transcripts"):
            log.info("чух (при паузата): %r → команда: %r", text, body)
        self.push_to_talk = False
        self.last_interaction = now
        self.ui.bubble(body, "you")
        # малък прозорец, за да се хване продължението („…и усили звука“) без името
        self.awake_until = max(self.awake_until, now + float(self.cfg.get("cut_follow_s", 3.0)))
        self._last = {"text": body, "cmd": cmd, "kind": "cmd", "t_voice": st.t_voice, "hist": None}
        self.handle(body)

    def _handle_early_audio(self, audio: np.ndarray, seg_id: int) -> None:
        """Стар път (on_early): препис на казаното до ранната пауза; затворените команди – веднага."""
        if self.stt_full is None or self.sleeping or self.pending is not None:
            return
        awake = self._awake()
        text = self.stt_full.transcribe(audio, beam=self.beam)
        if not text:
            return
        heard, rest = split_wake_raw(text, self.wake_words)
        if not heard and not awake:
            return
        if self.llm is not None and hasattr(self.llm, "prewarm"):
            self.llm.prewarm()
        body = rest if heard else text
        if heard and not body.strip():
            if seg_id not in self.chimed_segs:      # само името – веднага показва, че слуша
                self.chimed_segs.add(seg_id)
                if len(self.chimed_segs) > 50:
                    self.chimed_segs = set(list(self.chimed_segs)[-20:])
                self._last_chime = time.monotonic()
                self.ui.state("listening")
                if hasattr(self.speaker, "chime"):
                    self.speaker.chime()
            self.awake_until = max(self.awake_until, time.monotonic() + self.cfg.get("follow_up_s", 10.0))
            return
        if len([p for p in self.SPLIT.split(body) if p.strip()]) > 1:
            return
        cmd = self._parse(body)
        if not early_ok(cmd, self._speaking()):
            return                                  # свободен текст/разговор/опасно – чакаме края на фразата
        self.done_segs.add(seg_id)
        if len(self.done_segs) > 50:
            self.done_segs = set(list(self.done_segs)[-20:])
        if self.cfg.get("log_transcripts"):
            log.info("чух (бързо): %r → команда: %r", text, body)
        self.push_to_talk = False
        self.last_interaction = time.monotonic()
        self.ui.bubble(body, "you")
        self.handle(body)

    def _handle_phrase(self, audio: np.ndarray, seg_id: int | None) -> None:
        st = None
        if seg_id is not None:
            if seg_id in self.done_segs:
                self.done_segs.discard(seg_id)      # стар път: вече е изпълнена при ранната пауза
                return
            with self._lock:
                st = self._segs.get(seg_id)
                if st is not None:
                    st.final = True
        if self._enroll is not None and self._enroll_clip(audio):
            return self._forget_seg(st, seg_id)
        heard_name = bool(st is not None and (st.addressed or st.t_wake))
        if not self._voice_ok((seg_id, st.voiced) if st is not None else None, audio, heard_name):
            return self._forget_seg(st, seg_id)
        if st is None:
            return self._handle_audio(audio, seg_id)
        try:
            if not st.done:
                self._handle_final(st, audio)
        finally:
            with self._lock:
                self._segs.pop(seg_id, None)

    @staticmethod
    def _tail_quiet(audio: np.ndarray, frames: int) -> bool:
        """След мястото, до което е преписано, наистина ли има само тишина? (детекторът за говор може да
        изпусне тиха дума – тогава цялата фраза се преписва наново)"""
        cut = frames * FRAME
        if cut <= 0 or cut >= len(audio):
            return True

        def rms(x: np.ndarray) -> np.ndarray:
            x = x[: len(x) // FRAME * FRAME].astype(np.float32).reshape(-1, FRAME)
            return np.sqrt(np.mean(x * x, axis=1)) if len(x) else np.zeros(0, dtype=np.float32)
        head, tail = rms(audio[:cut]), rms(audio[cut:])
        if not len(head) or not len(tail):
            return True
        return float(tail.max()) < 0.25 * float(np.percentile(head, 90))

    def _needs_fresh(self, st: _Seg | None, text: str) -> bool:
        """Трудно обратимите команди (затваряне, писане, съобщения) не се изпълняват по препис от паузата –
        за тях целият звук на фразата се преписва наново (окончателният препис)."""
        heard, rest = split_wake_raw(text, self.wake_words)
        body = self._joined(st, (rest if heard else text).strip())
        for part in self.SPLIT.split(body):
            cmd = commands.parse(part, raw=part) if part.strip() else None
            if cmd is not None and cmd.intent in DESTRUCTIVE:
                return True
        return False

    def _handle_final(self, st: _Seg, audio: np.ndarray) -> None:
        """Краят на фразата (бързият път). Ако преписът от последната пауза покрива всичко – не преписва наново."""
        if self.stt_full is None:
            return
        if st.job_voiced == st.voiced and not st.ready.is_set():
            st.ready.wait(3.0)                      # преписът вече се прави → чакаме него, вместо да почваме нов
        text, t_text = None, 0.0
        with self._lock:
            if st.text is not None and st.text_voiced == st.voiced and st.plan != "final" and \
                    self.pending is None and not self.sleeping and not st.sleeping:
                text, t_text = st.text, st.t_text
            spec, st.spec = st.spec, None
            st.done = True
        if text is not None and (not self._tail_quiet(audio, st.text_frames) or self._needs_fresh(st, text)):
            text = None
        if text is None:
            if spec is not None:
                spec.cancel()
                spec = None
            text = self.stt_full.transcribe(audio, beam=self.beam)
            t_text = time.monotonic()
            st.passes += 1
            self.counters["final"] += 1
            reused = False
            self._cur_audio = None
        else:
            self.counters["reused"] += 1
            reused = True
            self._cur_audio = audio                 # ако моделът реши нещо трудно обратимо – ще препишем наново
        if self.cfg.get("log_audio"):
            self._save_phrase(audio, text)
        heard, _rest = split_wake_raw(text, self.wake_words) if text else (False, "")
        ok = bool(text)
        if ok and (st.barge or (self.barge_in and self._speaking())):
            ok = self._barge_ok(st, text, heard)
            if ok:
                self._interrupt(st)
        elif ok and not (heard or st.awake or self._awake()):
            ok = False
            if self.cfg.get("log_transcripts"):
                log.debug("фраза без името – не е към нея, не се записва")
        elif ok and self._echo_tail() and self._is_echo(text):
            ok = False
        self._tr(st, "final", {"text": text, "reused": reused, "ok": ok, "t_voice": st.t_voice, "plan": st.plan})
        if not ok:
            if spec is not None:
                spec.cancel()
            return
        if self.llm is not None and hasattr(self.llm, "prewarm"):
            self.llm.prewarm()
        self._utt_begin(st, "final", t_text)
        self._cur_spec = spec
        self._handle_text_input(text, True, st)

    def _handle_audio(self, audio: np.ndarray, seg_id: int | None = None) -> None:
        """Стар път: цялата фраза наведнъж (без събития от микрофона)."""
        if self.stt_fast is None:
            return
        awake = self._awake()
        quick = None
        if not awake:
            quick = self.stt_fast.transcribe(audio, beam=1)
            heard, _ = split_wake(quick, self.wake_words)
            if not heard:
                if self.cfg.get("log_transcripts"):
                    log.debug("фраза без името – не е към нея, не се записва")
                if self.cfg.get("log_audio"):
                    self._save_phrase(audio, quick)
                return
        if self.llm is not None and hasattr(self.llm, "prewarm"):
            self.llm.prewarm()          # моделът тръгва, докато се превежда командата
        self.ui.state("thinking")
        if self.stt_full is self.stt_fast and quick is not None:
            text = quick
        else:
            text = self.stt_full.transcribe(audio, beam=2)
        if self.cfg.get("log_audio"):
            self._save_phrase(audio, text)
        if not text:
            return
        if self.barge_in and self._echo_tail():     # докато тя говори: само името, „стоп“ или очакван отговор
            if self._speaking():
                if not self._barge_ok(None, text, split_wake(text, self.wake_words)[0]):
                    return
                self._interrupt()
            elif self._is_echo(text):
                return
        # бързият модел вече чу името – командата е към Пикси, дори точният да го е написал различно
        self._handle_text_input(text, True)

    def _handle_text_input(self, text: str, addressed: bool, st: _Seg | None = None) -> None:
        heard, rest_raw = split_wake_raw(text, self.wake_words)
        self.push_to_talk = False
        if not heard and not addressed:
            return
        rest = rest_raw if heard else text
        self.last_interaction = time.monotonic()
        if self._utt is None:
            self._utt_begin(None, "text")
        if self.cfg.get("log_transcripts"):
            log.info("чух: %r → команда: %r", text, rest)
        self.ui.bubble(rest or text, "you")
        if not rest.strip():
            self.awake_until = time.monotonic() + self.cfg.get("follow_up_s", 10.0)
            self._last = None
            if not self.sleeping:
                # без глас: ако каже „Да?“, ще пропусне началото на командата ти (докато говори, не слуша)
                self.ui.bubble("Слушам…", "me")
                self.ui.state("listening")
                if hasattr(self.speaker, "chime") and not self._chimed_recently():
                    self._last_chime = time.monotonic()
                    self.speaker.chime()
            return
        last, eff = self._last, self._joined(st, rest)
        self._last = None
        self._last_cmd = None
        self._chat_hist = None
        if eff != rest and last is not None:        # продължение на току-що изпълнената фраза
            self.counters["joined"] += 1
            if last.get("hist") is not None:        # беше въпрос → отговорът му отпада, питаме с цялото изречение
                del self.history[last["hist"]:]
            cmd, old = commands.parse(eff, raw=eff), last.get("cmd")
            if cmd is not None and old is not None and cmd.intent == old.intent:
                if cmd.args == old.args:
                    self._last = last
                    return                          # същото, само че доизказано → вече е направено
                key = "step" if cmd.intent in ("volume_up", "volume_down") else "delta"
                if key in cmd.args and key in old.args and len(cmd.args) == 1:
                    diff = cmd.args[key] - old.args[key]      # „усили звука“ (+10) … „с двайсет“ → още +10
                    if diff:
                        self._dispatch(Command(cmd.intent, {key: diff}, cmd.text))
                    self._remember(st, eff, cmd)
                    return
            rest = eff
        self.handle(rest)
        self._remember(st, rest, self._last_cmd)

    def _remember(self, st: _Seg | None, text: str, cmd: Command | None) -> None:
        """Помни изпълнената фраза за кратко – ако веднага продължиш, двете се четат като едно изречение."""
        if st is None:
            return
        chat = cmd is None or cmd.intent == "chat"
        self._last = {"text": text, "cmd": None if chat else cmd, "kind": "chat" if chat else "cmd",
                      "t_voice": st.t_voice, "hist": self._chat_hist if chat else None}

    # ---------------- изпълнение

    def say(self, text: str, bubble: bool = True) -> None:
        text = speakable(i18n.tr(text))          # на избрания език (изходният текст в кода е на български)
        if not text:
            return
        self.last_said = text
        if bubble:
            self.ui.bubble(("🎙 " if self.mic_mode else "") + text, "me")
        self._speak(text)
        self.awake_until = time.monotonic() + self.cfg.get("follow_up_s", 10.0) + len(text) / 14

    def _speak(self, text: str, to_mic: bool | None = None) -> None:
        """Всичко казано минава оттук: помни се (за да не се чуе сама) и се засича кога е тръгнал гласът."""
        now = time.monotonic()
        start = max(now, self._say_end)
        self._say_end = start + len(text) / 14 + 0.4
        self._said.append((start, self._say_end, commands.norm(text)))
        u = self._utt
        if u is not None and not u["t_say"] and threading.current_thread() is self._worker:
            u["t_say"] = now
        self.speaker.say(text, to_mic=self.mic_mode if to_mic is None else to_mic)

    _VERBS = (r"(?:отвори|пусни|потърси|търси|намери|намали|усили|иди|отиди|влез|затвори|прочети|напиши|въведи|"
              r"кажи|сложи|превърти|спри|скролни|включи|изключи|покажи|обобщи)")
    # „… и пусни …“, „…, после отвори …“, „…, напиши …“ – граници между отделни команди
    SPLIT = re.compile(r"(?:\s*,\s*|\s+)(?:и после|после|след това|а после|и)\s+(?=" + _VERBS + r"\b)"
                       r"|\s*,\s*(?=" + _VERBS + r"\b)", re.I)
    _NO_SPLIT = {"type", "mic_say", "discord_msg"}      # диктовка/съобщение: текстът е един, не се реже
    # какви думи трябва да има в казаното, за да изпълни моделът съответното действие
    # (българските думи + руски, английски, немски и испански – на другите езици командите идват от модела,
    #  а без дума за действието в казаното той „познава“ и греши)
    _ACTION_WORDS = {
        "search": re.compile(r"търс|намер|провер|гугъл|google|виж|кой |коя |кое |какв|колко|къде|кога|как |"
                             r"\bнайд|\bнайти|\bищ|\bпоищ|\bпогугл|\bузна|\bчто |\bкто |\bгде |\bкогда|сколько|почему|какой|какая|"
                             r"\b(?:search|look(?:ing)? (?:up|for)|find|check|what|who|which|when|where|how|why|"
                             r"such\w*|find\w*|wer|was|wie|wo|wann|welche\w*|warum|busc\w*|encuentra|"
                             r"qué|quién|cuándo|dónde|cómo|cuánto|cuál|investiga)\b"),
        "site_search": re.compile(r"търс|сачк|намер|\bнайд|\bнайти|\bищ|\bпоищ|"
                                 r"\b(?:search|find|such\w*|find\w*|busc\w*|encuentra)\b"),
        "type": re.compile(r"напиш|пиш|въвед|запиш|напечата|набер|впиш|"
                           r"\b(?:type|write|enter|tipp\w*|schreib\w*|eingeb\w*|escrib\w*|teclea\w*)\b"),
        "open_app": re.compile(r"отвор|утвор|отвар|пусн|стартир|включ|влез|влиз|откр|запуст|"
                               r"\b(?:open|launch|start|run|öffne\w*|starte\w*|abre|abrir|inicia\w*|ejecuta\w*)\b"),
        "open_site": re.compile(r"отвор|утвор|отвар|пусн|влез|влиз|иди|отид|покаж|сайт|откр|зайди|перейд|"
                                r"\b(?:open|go to|show|öffne\w*|geh\w*|zeig\w*|abre|abrir|ve a|ve al|muestra\w*|entra)\b"),
        "browser_open": re.compile(r"отвор|утвор|отвар|пусн|браузър|браузер|хром|интернет|откр|"
                                   r"\b(?:open|browser|öffne\w*|abre|abrir|navegador)\b"),
        "youtube": re.compile(r"ютуб|ютюб|youtube|пусн|песен|клип|видео|музик|музык|песн|включ|"
                              r"\b(?:play|song|video|music|clip|spiel\w*|musik|lied|reproduc\w*|pon|canción|"
                              r"música|vídeo)\b"),
        "mic_say": re.compile(r"каж|викн|обяв|поздрав|скаж|\b(?:say|tell|announce|greet|sag\w*|sage|di|dile|diles|"
                              r"dí|digan?)\b"),
        "timer": re.compile(r"таймер|аларм|напомн|засеч|будилник|минут|секунд|час|"
                            r"\b(?:timer|alarm|remind\w*|minutes?|seconds?|hours?|stopwatch|wecker|erinner\w*|"
                            r"minuten?|sekunden?|stunden?|temporizador|recuerda\w*|minutos?|segundos?|horas?)\b"),
        "volume_set": re.compile(r"звук|сил|тих|намал|усил|процент|громк|"
                                 r"\b(?:volume|sound|percent|lautstärke|ton|prozent|volumen|sonido|por ciento)\b"),
        "yt_volume": re.compile(r"звук|сил|тих|намал|усил|процент|ютуб|музик|громк|"
                                r"\b(?:volume|sound|percent|youtube|lautstärke|ton|prozent|volumen|sonido)\b"),
        "open_result": re.compile(r"отвор|утвор|резултат|линк|първ|втор|трет|номер|результат|ссылк|откр|перв|"
                                  r"\b(?:open|result|link|first|second|third|öffne\w*|ergebnis|abre|resultado|"
                                  r"enlace|primer\w*|segund\w*|tercer\w*|nummer|número)\b"),
        "tab_go": re.compile(r"таб|раздел|превключ|отид|иди|мини|вкладк|перейд|"
                             r"\b(?:tab|switch|go to|wechsel\w*|reiter|geh\w*|pestaña|cambia|ve a)\b"),
        "read": re.compile(r"чет|прочи|проче|чита|\b(?:read|lies|lese\w*|vorles\w*|lee|leer)\b"),
        "summarize": re.compile(r"обобщ|резюм|накратко|за какво|разкаж|какво пише|кратко|пересказ|суммир|"
                                r"\b(?:summar\w*|sum up|fasse\w*|zusammen\w*|resum\w*|resume)\b"),
    }

    def handle(self, text: str) -> None:
        if self.cfg.get("observe_only", False):     # режим „само слушам“: записва чутото, нищо не изпълнява
            log.info("само слушам: %r", text)
            self.ui.bubble("👂 " + text, "you")
            return
        # „искам да влезеш в Ютуб, да напишеш… и да пуснеш…“ → „влез в Ютуб, напиши… и пусни…“
        plain = commands.to_imperative(text)
        raw_parts = [p for p in self.SPLIT.split(plain) if p.strip()]
        # парче, което само не е команда („след като се отвори Ютуб“), е контекст за следващото → лепи се към него
        parts, pending = [], ""
        for i, p in enumerate(raw_parts):
            cand = f"{pending}, {p}" if pending else p
            if i < len(raw_parts) - 1 and commands.parse(cand, raw=cand) is None:
                pending = cand
                continue
            parts.append(cand)
            pending = ""
        first = commands.parse(parts[0], raw=parts[0]) if len(parts) > 1 else None
        if len(parts) > 1 and not (first is not None and first.intent in self._NO_SPLIT):
            before = None
            for p in parts[:4]:             # няколко команди подред
                c = commands.parse(p, raw=p)
                if c is not None and c.intent == "type" and before in ("browser_open", "browser_pick", "open_site") \
                        and commands.match_site(str(c.args.get("text", ""))):
                    p = "отвори " + str(c.args["text"])      # „отвори браузъра и напиши Ютуб“ → отваря Ютуб
                before = c.intent if c is not None else None
                self._handle_one(p)
            self._last_cmd = None           # няколко команди → няма „продължение“ на последната
            return
        if plain != text and commands.parse(text, raw=text) is None and commands.parse(plain, raw=plain) is not None:
            text = plain                    # „да отвориш Ютуб“ се разбира като „отвори Ютуб“
        self._handle_one(text)

    def _handle_one(self, text: str) -> None:
        if self.pending is not None:
            if time.monotonic() < self.pending.get("until", 0):
                kind = self._reply_kind(text)
                if kind == "yes":
                    return self._pending_send()
                if kind == "no":
                    return self._pending_cancel()
            self.pending = None             # каза нещо друго → не пращаме нищо
        cmd = self._parse(text)
        if self.sleeping:
            if cmd is None:             # „wach auf“, „despierta“, „проснись“ – на другите езици, по смисъл
                cmd = self._semantic(text)
            if cmd and cmd.intent in ("pixie_wake", "pixie_show"):
                self.sleeping = False
                self.ui.visible(True)
                self.say("Събудих се! С какво да помогна?")
            return
        if cmd is None:
            cmd = self._semantic(text)
        if cmd is None:
            cmd = self._route(text)
        if cmd is None:
            return
        self._dispatch(cmd)

    def _parse(self, text: str) -> Command | None:
        """Точните правила; свойте команди (точно изречение) са преди вградените."""
        if self.packs is not None and self.cfg.get("packs", True):
            try:
                p = self.packs.find_exact(text)
            except Exception:
                log.exception("свои команди")
                p = None
            if p is not None:
                return Command("pack", {"name": p.name}, text)
        return commands.parse(text, raw=text)

    def _semantic(self, text: str) -> Command | None:
        """Когато точните правила мълчат: най-близката команда по смисъл (само при висока сигурност)."""
        if self.intents is None or not self.cfg.get("intents", True):
            return None
        try:
            cmd = intents_mod.decide(self.intents, text, self.intent_high, self.intent_margin,
                                     extra_ok=(self.packs.has_label if self.packs is not None else None))
        except Exception:
            log.exception("смисъл")
            return None
        if cmd is None:
            return None
        if cmd.intent == "pack" and not self.cfg.get("packs", True):
            return None
        spec, self._cur_spec = self._cur_spec, None
        if spec is not None:
            spec.cancel()                   # моделът вече не трябва да отговаря на това изречение
        return cmd

    def _dispatch(self, cmd: Command) -> None:
        self.handled.append(cmd)
        self._last_cmd = cmd
        u = self._utt
        if u is not None and not u["t_action"]:
            u["t_action"] = time.monotonic()
            u["intent"] = cmd.intent
        log.info("действие: %s %s", cmd.intent, {k: v for k, v in cmd.args.items() if k != "stream"})
        fn = getattr(self, "do_" + cmd.intent, None)
        if fn is None:
            self.say("Това още не го мога, но се уча!")
            return
        fn(cmd)

    def _context(self, fresh: bool = True) -> str:
        """Какво е отворено в браузъра (подсказка за модела). fresh=False връща последно видяното – за да не
        се пипа браузърът от нишката за преписи."""
        if not fresh:
            return getattr(self, "_ctx", "")
        ctx = ""
        try:
            web = self.web
            if web is not None and web.is_open:
                ctx = f"Браузърът е отворен на {web.current_url()}."
                if web.results:
                    ctx += f" Има {len(web.results)} резултата от търсене."
        except Exception:
            log.exception("контекст")
        self._ctx = ctx
        return ctx

    def _spec_next(self, spec: _Spec, timeout: float = 60.0) -> tuple:
        """Следващото от модела. ("abort", None), ако междувременно са я прекъснали."""
        end = time.monotonic() + timeout
        while True:
            if self._abort.is_set() or self._stop.is_set():
                return ("abort", None)
            try:
                return spec.q.get(timeout=0.05)
            except queue.Empty:
                if time.monotonic() > end:
                    return ("timeout", None)

    def _spec_says(self, spec: _Spec):
        """Изреченията на отговора едно по едно (от llm.respond)."""
        while True:
            kind, payload = self._spec_next(spec)
            if kind == "say":
                yield str(payload)
            elif kind == "error":
                raise RuntimeError(str(payload))
            elif kind != "action":
                return

    def _route(self, text: str) -> Command | None:
        # недоизказано парче («и…», «ами», «ъъъ») не е молба – без него моделът „познава“ и повтаря последното
        words = commands.norm(text).split()
        if not words or all(w in _OPEN_TAIL or w in _FILLERS or len(w) <= 1 for w in words):
            log.info("пропуснато недоизказано: %r", text)
            return None
        if self.llm is None:
            return Command("chat", {"text": text}, text)
        self.ui.state("thinking")
        ctx = self._context()
        spec, self._cur_spec = self._cur_spec, None
        if spec is not None and (spec.text != text or spec.ctx != ctx or spec.cancelled.is_set()):
            spec.cancel()                   # предположението беше за друг текст → не важи
            spec = None
        if spec is None:
            spec = _Spec(self.llm, text, ctx, list(self.history))
        else:
            self.counters["spec_used"] += 1
        spec.committed = True
        u = self._utt
        if u is not None and not u["t_llm"]:
            u["t_llm"] = spec.t0
        kind, r = self._spec_next(spec)
        if kind == "abort":
            spec.cancel()
            return None
        if kind not in ("action", "route") or not isinstance(r, dict):
            spec.cancel()
            return Command("chat", {"text": text}, text)
        a, q, n = r.get("action", "chat"), (r.get("query") or "").strip(), r.get("number")
        low = commands.norm(text)
        # „… в търсачката … напиши X“: моделът го брои за писане, а е търсене (в Ютуб, ако е споменат)
        if a == "type" and q and re.search(r"т\w{0,2}р?сачк|търсене", low):
            a = "youtube" if re.search(r"ютуб|ютюб|youtube", low) else "site_search"
        # моделът не действа без ясна дума за това действие в казаното – иначе от грешно чуто изречение
        # („Суша шлеме“) става търсене в Гугъл или писане на клавиатурата
        need = self._ACTION_WORDS.get(a)
        known = False                       # истинска програма/сайт → досещането на модела е смислено
        if a == "open_app" and q and self.apps is not None:
            known = self.apps.find(q) is not None
        elif a == "open_site" and q:
            known = commands.match_site(q) is not None
        if need is not None and not known and not need.search(low):
            log.info("моделът предложи %s без такава дума в %r – пропускам", a, text)
            a = "chat" if r.get("reply") else "none"
        if a == "mic_say" and q:
            q = re.sub(r"(?i)^(?:кажи|кажете|викни)\s+(?:им\s+|на\s+\S+\s+)?(?:,\s*)?(?:че\s+)?", "", q).strip()
        if a == "none":
            spec.cancel()
            self.ui.state("pout")
            self.ui.bubble("Не разбрах…", "me")
            return None
        chat = {"text": text, "stream": spec} if kind == "action" else {"text": text, "reply": r.get("reply", "")}
        m = {
            "chat": Command("chat", chat, text),
            "search": Command("search", {"query": q or text}, text),
            "youtube": Command("youtube", {"query": q or text}, text),
            "site_search": Command("site_search", {"q": q}, text) if q else None,
            "open_site": Command("open_site", {"url": commands.match_site(q) or ("https://" + q if "." in q else ""),
                                               "name": q}, text),
            "open_app": Command("open_app", {"name": q}, text),
            "read": Command("read", {}, text),
            "summarize": Command("summarize", {}, text),
            # „търсачката“, „полето“ не са текст за писане – тогава по-добре нищо, отколкото боклук
            "type": Command("type", {"text": q}, text) if q and commands.norm(q) not in (
                "търсачката", "трасачката", "полето", "чата", "търсенето", "тук", "там") else None,
            "timer": Command("timer", {"seconds": int(n or 0), "what": q}, text) if n else None,
            "volume_set": Command("volume_set", {"level": int(n)}, text) if n is not None else None,
            "open_result": Command("open_result", {"n": int(n or 1)}, text),
            "voice_who": Command("voice_who", {}, text),
            "tab_go": Command("tab_go", {"n": int(n)} if n else {"query": q}, text) if (q or n) else None,
            "yt_volume": Command("yt_volume", {"level": int(n)}, text) if n is not None else None,
            "mic_say": Command("mic_say", {"text": q, "generate": False}, text) if q else None,
            "browser_open": Command("browser_open", {}, text),
            "stop": Command("stop", {}, text),
            "none": None,
        }
        cmd = m.get(a)
        if cmd is None:
            self.ui.state("pout")
        if cmd is not None and cmd.intent == "open_site" and not cmd.args.get("url"):
            cmd = Command("search", {"query": q or text}, text)
        if cmd is None or cmd.intent != "chat" or kind != "action":
            spec.cancel()                   # не е разговор → повече от модела не ни трябва
        audio, self._cur_audio = self._cur_audio, None
        if cmd is not None and cmd.intent in DESTRUCTIVE and audio is not None and self.stt_full is not None:
            # моделът реши нещо трудно обратимо, а текстът беше от преписа при паузата → окончателен препис
            fresh = self.stt_full.transcribe(audio, beam=self.beam)
            self.counters["final"] += 1
            heard, rest = split_wake_raw(fresh, self.wake_words) if fresh else (False, "")
            body = (rest if heard else fresh).strip()
            if body and commands.norm(body) != commands.norm(text):
                log.info("окончателният препис се различава → решаваме наново")
                return self._route(body)
        return cmd

    # ---- разговор

    def do_chat(self, cmd: Command) -> None:
        stream = cmd.args.get("stream")         # отговорът вече тече от llm.respond (започнат още при паузата)
        if self.llm is None:
            self.say("Мозъкът ми още спи. Опитай след малко.")
            return
        self.ui.state("thinking")
        self.history.append({"role": "user", "content": cmd.args.get("text") or cmd.text})
        self.history = self.history[-12:]
        self._chat_hist = len(self.history) - 1
        ready = speakable(cmd.args.get("reply") or "")
        said = (cmd.args.get("text") or cmd.text).lower()
        longer_req = any(w in said for w in _LONGER[:6] + _LONGER_OTHER)
        if ready and not longer_req:        # отговорът дойде заедно с решението – без второ викане (по-бързо)
            parts = sentences(ready)[:2]
            answer = " ".join(parts)
            self.ui.bubble(answer, "me")
            for s in parts:
                self._speak(s)
            self.last_said = answer
            self.history.append({"role": "assistant", "content": answer})
            self.awake_until = time.monotonic() + self.cfg.get("follow_up_s", 10.0) + len(answer) / 14
            return
        parts = []
        longer = any(w in said for w in _LONGER + _LONGER_OTHER)
        limit = 6 if longer else 2
        if stream is not None and longer:       # поискан е по-дълъг отговор → отделно, по-дълго викане
            stream.cancel()
            stream = None
        source = None
        try:
            source = self._spec_says(stream) if stream is not None else \
                self.llm.chat_stream(self.history, max_tokens=420 if longer else 160)
            for s in source:
                if self._abort.is_set():
                    break                       # прекъснаха я с глас
                s = speakable(s)
                if not s:
                    continue
                parts.append(s)
                if len(parts) == 1:
                    self.ui.bubble(s, "me")
                self._speak(s)                  # всяко изречение тръгва към гласа веднага
                if len(parts) >= limit:
                    break                       # твърд таван: кратки отговори
        except Exception:
            log.exception("chat")
            self.say("Мозъкът ми нещо се забави. Кажи пак?")
            return
        finally:
            if stream is not None:
                stream.cancel()                 # затваря заявката – моделът спира да пише
            if source is not None and hasattr(source, "close"):
                try:
                    source.close()
                except Exception:
                    pass
        answer = " ".join(parts)
        if answer:
            self.last_said = answer
            self.ui.bubble(answer, "me")
            self.history.append({"role": "assistant", "content": answer})
            self.awake_until = time.monotonic() + self.cfg.get("follow_up_s", 10.0) + len(answer) / 14

    # ---- говорене в микрофона (Discord, игри)

    def _mic_ok(self) -> bool:
        if not getattr(self.speaker, "mic_available", False):
            self.say("Не намирам виртуалния кабел. Трябва ми VB-CABLE, за да говоря в микрофона.")
            return False
        return True

    def do_mic_say(self, cmd):
        if not self._mic_ok():
            return
        text = cmd.args.get("text", "")
        if cmd.args.get("generate") and self.llm is not None:
            self.ui.state("thinking")
            try:
                req = [{"role": "user", "content": i18n.prompt("Приятелите ми са в гласов чат с нас. Кажи им директно, "
                                                               f"от свое име: {text}. Само репликата, 1-2 изречения.")}]
                text = " ".join(list(self.llm.chat_stream(req, max_tokens=160))[:2]) or text
            except Exception:
                log.exception("mic_say")
        text = speakable(text)
        if not text:
            return
        self.last_said = text
        self.ui.bubble("🎙 " + text, "me")
        self._speak(text, to_mic=True)

    def do_mic_mode_on(self, cmd):
        if not self._mic_ok():
            return
        self.mic_mode = True
        self.say("Добре, вече говоря и в микрофона.")

    def do_mic_mode_off(self, cmd):
        self.mic_mode = False
        self.say("Спрях да говоря в микрофона.")

    # ---- гласът на стопанина (voiceid.py)

    def _voice_ok(self, key, audio, addressed: bool = False) -> bool:
        """Твоят глас ли е? Без запомнен глас, при изключена проверка или ако си я кликнал – винаги да."""
        v = self.voice
        if v is None or self.push_to_talk:
            return True
        ok, score = v.check(key, audio)
        if score is not None:
            log.log(logging.INFO if addressed or not ok else logging.DEBUG, "глас: прилика %.2f при праг %.2f%s",
                    score, v.threshold, "" if ok else " – чужд глас, не изпълнявам")
        if not ok:
            self.counters["voice_rejected"] += 1
            now = time.monotonic()
            if addressed and now - self._voice_note > 20:
                self._voice_note = now
                self.ui.bubble("Не познах гласа ти. Кликни ме, ако си ти. 🙂", "me")
        return ok

    def _forget_seg(self, st, seg_id) -> None:
        """Фразата не е за изпълнение (чужд глас или запис за запомняне): прибира се без следа."""
        if st is not None:
            st.done = True
            self._drop_seg(st)
        with self._lock:
            self._segs.pop(seg_id, None)
        if not self._speaking():
            self.ui.state("sleeping" if self.sleeping else "idle")

    def _set_voice_only(self, on: bool) -> None:
        self.cfg["voice_id"] = bool(on)
        if self.voice is not None:
            self.voice.enabled = bool(on)
        if self.save_cfg is not None:
            self.save_cfg()

    def _enroll_clip(self, audio) -> bool:
        """Докато учи гласа ти, фразата е запис, а не команда. False = ученето е изтекло, фразата е обикновена.
        Стигат три изречения с общо поне 3 секунди глас (или едно дълго, над 6 секунди)."""
        e = self._enroll
        if e is None or time.monotonic() > e["until"]:
            if e is not None:
                log.info("учене на гласа: изтече времето (събрани записи: %d)", len(e["clips"]))
            self._enroll = None
            return False
        from . import voiceid
        secs = voiceid.speech_seconds(audio)
        if self._speaking():
            log.info("учене на гласа: пропускам запис с %.1f s глас – в момента говоря аз", secs)
            return True
        if secs < 0.4:
            log.info("учене на гласа: пропускам запис – почти няма глас (%.1f s)", secs)
            return True
        e["clips"].append(audio)
        e["speech"] += secs
        e["until"] = time.monotonic() + 90
        self.last_interaction = time.monotonic()
        n, total = len(e["clips"]), e["speech"]
        log.info("учене на гласа: запис %d (%.1f s глас, общо %.1f s)", n, secs, total)
        if not (total >= 6.0 or (n >= 3 and total >= 3.0)):
            self.say("Чудесно. Още две." if n == 1 else "Супер. Още едно." if n == 2 else "Още едно, малко по-дълго.")
            return True
        self._enroll = None
        try:
            same = self.voice.enroll(voiceid.chunks(e["clips"]))
        except Exception:
            log.exception("гласът не се запомни")
            self.say("Не успях да запомня гласа ти. Пробвай пак.")
            return True
        log.info("гласът е запомнен (записите си приличат на %.2f)", same)
        if same < 0.25:
            self.voice.forget()
            self._set_voice_only(False)
            self.say("Записите много се различават, затова не го запомних. Пробвай пак на тихо.")
            return True
        self._set_voice_only(True)
        self.say("Запомних гласа ти. Вече слушам само теб.")
        return True

    def do_voice_id(self, cmd):
        do, v = cmd.args.get("do", "learn"), self.voice
        if v is None or not v.available:
            self.say("Още не мога да разпознавам гласове. Липсва ми моделът за това.")
            return
        if do == "forget":
            v.forget()
            self._set_voice_only(False)
            self.say("Забравих гласа ти. Пак слушам всички.")
        elif do == "off":
            self._set_voice_only(False)
            self.say("Добре, слушам всички.")
        elif do == "on" and v.enrolled:
            self._set_voice_only(True)
            self.say("Добре, слушам само теб.")
        else:
            self._enroll = {"clips": [], "speech": 0.0, "until": time.monotonic() + 90}
            log.info("учене на гласа: започвам, чакам три изречения")
            self.say("Добре. Кажи ми три изречения.")

    # ---- екранът и бутоните (screen.py, ui_click.py)

    def do_screen_look(self, cmd):
        if self.llm is None or not getattr(self.llm, "vision", False) or self.screen is None:
            self.say("Още не мога да гледам екрана. Липсва ми частта за зрение.")
            return
        self.ui.state("thinking")
        shot = self.screen.grab()
        if not shot:
            self.say("Не успях да снимам екрана.")
            return
        try:
            seen = self.llm.see(shot, i18n.prompt(self.screen.QUESTION))
        except Exception:
            log.exception("екранът не се описа")
            seen = ""
        self.say(seen or "Не успях да разгледам екрана.")

    def do_ui_click(self, cmd):
        name, c = cmd.args.get("name", ""), self.clicker
        if c is None or self.pc is None:
            self.say("Тук не мога да натискам бутони.")
            return
        item, _score = c.best(name, c.scan())
        if item is None:
            self.say(f"Не намирам {name} в този прозорец.")
            return
        if c.risky(item.name):
            self.pending = {"kind": "click", "item": item, "until": time.monotonic() + 30}
            self.say(f"Да натисна ли {item.name}?")
            return
        self._click(item)

    def _click(self, item) -> None:
        if hasattr(self.ui, "point"):
            self.ui.point(*item.rect)                 # светва там, където натиска – да видиш какво прави
        how = self.clicker.press(item, getattr(self.pc, "click_at", None))
        log.info("натиснах %r (%s)", item.name, how or "не стана")
        self.say("Натиснах го." if how else "Не успях да го натисна.")

    def do_help(self, cmd): self.say(i18n.tr(commands.HELP_TEXT).format(name=self.cfg.get("name", "Pixie")))
    def do_repeat(self, cmd): self.say(self.last_said or "Още нищо не съм казала.")
    def do_cancel(self, cmd): self.say("Добре, няма проблем.")

    def do_stop(self, cmd):
        self.speaker.stop()
        self._say_end = time.monotonic()
        self.ui.state("idle")

    def do_time(self, cmd):
        _, tm = now_text()
        h, m = tm.split(":")
        if i18n.current() != "bg":                 # на другите езици – „It's 14:05.“
            self.say(i18n.TIME[i18n.current()].format(time=f"{int(h)}:{int(m):02d}"), bubble=True)
            return
        self.say(f"Часът е {int(h)} и {int(m)}." if int(m) else f"Часът е точно {int(h)}.")

    def do_date(self, cmd):
        d, _ = now_text()
        self.say(f"Днес е {d}.")

    # ---- самата Пикси

    def mic_idle(self, now: float | None = None) -> bool:
        """Нищо не става и прозорецът за слушане е изтекъл → в режим „само след клик“ микрофонът се затваря."""
        now = time.monotonic() if now is None else now
        return (not self._speaking() and self.q.unfinished_tasks == 0 and self.pending is None
                and self._enroll is None and now > self.awake_until + 1.5)

    def do_listen_mode(self, cmd):
        """„не ме слушай постоянно“ / „слушай ме постоянно“ – кога е отворен микрофонът (прилага го app.py)."""
        mode = cmd.args.get("mode", "click")
        self.cfg["listen_mode"] = mode
        if self.save_cfg is not None:
            self.save_cfg()
        self.say("Добре, ще слушам само като ме кликнеш." if mode == "click" else "Добре, слушам постоянно.")

    def poked(self) -> None:
        """Вдигнаха я с мишката, докато спи: буди се, пак слуша и е малко сърдита."""
        self.sleeping = False
        self.last_interaction = time.monotonic()
        self.ui.state("idle")
        self.ui.state("pout")
        self.say(random.choice(["Ей! Спях си.", "Хей, не ме бутай!", "Е, тъкмо заспах.", "Добре де, будна съм."]))

    def do_pixie_look(self, cmd):
        """„стани голяма“ / „стани малка“ – сменя чиби героя с голямата му версия (art/<герой>_big) и обратно."""
        base = str(self.cfg.get("character", "pixie")).removesuffix("_big")
        name = base + "_big" if cmd.args.get("which") == "big" else base
        if not (ART / name / "frames" / "idle.png").exists():
            self.say("Липсват ми картинките за голямата версия. " + support_line(self.cfg))
            return
        self.cfg["character"] = name
        if hasattr(self.ui, "character"):
            self.ui.character(name)
        if self.save_cfg is not None:
            self.save_cfg()
        self.say("Ето ме голяма." if name.endswith("_big") else "Ето ме пак малка.")

    def set_character(self, base: str) -> bool:
        """Сменя героя (от менюто): кадри, име, думи за повикване, характер и глас. Твоите настройки остават."""
        from . import config
        if not config.has_art(base) or base == config.base_of(self.cfg.get("character")):
            return False
        keys = ("tts_engine", "bg_voice", "tts_melody", "tts_speed", "tts_soft")
        before = {k: self.cfg.get(k) for k in keys}
        config.switch_character(self.cfg, base)
        self.wake_words = i18n.wake_words(self.cfg.get("wake_words") or self.wake_words, self.cfg.get("language"),
                                          self._wake_extra())
        if self.llm is not None:
            self.llm.character = base
        self.speaker.names = i18n.spoken_names(self.cfg)
        if hasattr(self.ui, "character"):
            self.ui.character(base)
        if self.save_cfg is not None:
            self.save_cfg()
        new_voice = before != {k: self.cfg.get(k) for k in keys}

        def go():
            if new_voice:
                try:
                    from .speak import make_engine
                    self.speaker.set_engine(make_engine(self.cfg))
                except Exception:
                    log.exception("гласът на героя не тръгна")
            self.say(f"Здрасти! Аз съм {self.cfg.get('name')}.")
        threading.Thread(target=go, name="pixie-character", daemon=True).start()
        return True

    def _wake_extra(self) -> dict:
        """Как Whisper чува името на героя на различни езици („wake_extra“ в профила му) – само докато се казва
        с името от профила (след „Име…“ вече не важи)."""
        from . import config
        prof = config.profile(self.cfg.get("character"))
        same = str(prof.get("name") or "") == str(self.cfg.get("name") or "")
        extra = prof.get("wake_extra")
        return extra if same and isinstance(extra, dict) else {}

    def rename(self, name: str) -> bool:
        """Ново име (менюто → „Име…“): табелката, думите, на които се отзовава (и на латиница, и на кирилица),
        как гласът го казва и как се представя езиковият модел. Пази се в настройките."""
        name = re.sub(r"\s+", " ", str(name or "")).strip(" .,!?\"'“”„«»")      # емоджито остава в табелката
        if sum(ch.isalpha() for ch in name) < 3:
            self.say("Това име не става – напиши поне три букви.")
            return False
        if len(name) > 24:
            self.say("Това име е твърде дълго – до 24 знака.")
            return False
        self.cfg["name"] = name
        self.cfg["say_name"] = ""
        self.cfg["wake_words"] = i18n.wake_for_name(name)
        self.wake_words = i18n.wake_words(self.cfg["wake_words"], self.cfg.get("language"))
        self.speaker.names = i18n.spoken_names(self.cfg)
        if self.llm is not None:
            self.llm.name = name
        if self.save_cfg is not None:
            self.save_cfg()
        self.say(f"Добре, вече се казвам {name}.")
        return True

    def set_language(self, lang: str) -> bool:
        """Сменя езика (от менюто): какво казва и показва, на какъв език слуша и търси, с какъв глас говори
        и на какъв език отговаря езиковият модел."""
        lang = i18n.normalize(lang)
        if lang == i18n.normalize(self.cfg.get("language")) and lang == i18n.current():
            return False
        i18n.set_language(lang)
        self.cfg["language"] = lang
        self.cfg["search_lang"] = lang
        self.wake_words = i18n.wake_words(self.cfg.get("wake_words") or ["pixie"], lang, self._wake_extra())
        self.speaker.names = i18n.spoken_names(self.cfg)          # името – с буквите, които гласът чете
        for stt in {id(s): s for s in (self.stt_fast, self.stt_full) if s is not None}.values():
            if hasattr(stt, "language"):
                stt.language = i18n.info(lang)["whisper"]
        for web in (self.browser, getattr(self, "brave", None)):
            if web is not None and hasattr(web, "lang"):
                web.lang = lang
        if self.intents is not None and hasattr(self.intents, "set_language"):
            self.intents.set_language(lang)
        if self.save_cfg is not None:
            self.save_cfg()

        def go():
            try:
                from .speak import make_engine
                if hasattr(self.speaker, "set_engine"):
                    self.speaker.set_engine(make_engine(self.cfg))
            except Exception:
                log.exception("гласът за %s не тръгна", lang)
            self.say(i18n.SWITCHED[lang])
        threading.Thread(target=go, name="pixie-language", daemon=True).start()
        return True

    def do_pixie_act(self, cmd):
        """„танцувай“, „седни“, „стани“, „помахай“, „подскочи“ – движение на екрана."""
        act = cmd.args.get("act", "dance")
        first = {"dance": "dance_0", "sit": "sit_1", "wave": "wave_0", "cheer": "cheer_0"}.get(act)
        frames = ART / str(self.cfg.get("character", "pixie")) / "frames"
        if first and not (frames / (first + ".png")).exists():      # няма картинки за това движение
            what = {"dance": "танца", "sit": "сядането", "wave": "махането", "cheer": "подскока"}[act]
            self.say(f"Липсват ми картинките за {what}. " + support_line(self.cfg))
            return
        if hasattr(self.ui, "act"):
            self.ui.act(act)
        line = {"dance": "Гледай ме!", "sit": "Сядам.", "stand": "Ставам."}.get(act)
        if line:                                # при махане и подскок не говори – иначе не се вижда движението
            self.say(line)

    def do_pixie_side(self, cmd):
        self.ui.side(cmd.args.get("side", "other"))
        self.say(random.choice(["Отивам!", "Местя се!", "Ей сега!"]))

    def do_pixie_hide(self, cmd):
        peek = getattr(self.ui, "peek", None)
        if peek is not None:                 # отива до най-близкия ръб на екрана и наднича оттам
            self.say("Ще гледам оттук.")
            peek(True)
            return
        self.say("Скривам се. Повикай ме, като ти трябвам!")
        self.speaker.wait(5)
        self.ui.visible(False)

    def do_pixie_show(self, cmd):
        self.ui.visible(True)
        self.say("Тук съм!")

    def do_pixie_sleep(self, cmd):
        self.say(f"Лека нощ! Кажи: {self.cfg.get('name', 'Pixie')}, събуди се, и ще дойда.")
        self.sleeping = True
        self.awake_until = 0
        self.ui.state("sleeping")

    def do_pixie_wake(self, cmd):
        self.say("Будна съм!")

    def do_pixie_quit(self, cmd):
        self.say("Чао! До скоро!")
        self.speaker.wait(6)
        self.ui.quit()

    def do_voice_louder(self, cmd):
        self.speaker.volume = min(1.0, self.speaker.volume + 0.15)
        self.say("Така по-добре ли е?")

    def do_voice_quieter(self, cmd):
        self.speaker.volume = max(0.2, self.speaker.volume - 0.15)
        self.say("Така по-добре ли е?")

    def do_voice_faster(self, cmd):
        eng = self.speaker.engine
        if hasattr(eng, "speed"):
            eng.speed = min(1.8, eng.speed + 0.15)
        self.say("Добре, ще говоря по-бързо.")

    def do_voice_slower(self, cmd):
        eng = self.speaker.engine
        if hasattr(eng, "speed"):
            eng.speed = max(0.6, eng.speed - 0.15)
        self.say("Добре, по-бавно.")

    # ---- звук и медия

    def _pc(self, name: str, *a):
        if self.pc is None:
            return None
        return getattr(self.pc, name)(*a)

    def do_volume_up(self, cmd):
        v = self._pc("change_volume", cmd.args.get("step", 10))
        self.say(f"Звукът е {v} процента." if v is not None else random.choice(ACK))

    def do_volume_down(self, cmd):
        v = self._pc("change_volume", -cmd.args.get("step", 10))
        self.say(f"Звукът е {v} процента." if v is not None else random.choice(ACK))

    def do_volume_set(self, cmd):
        v = self._pc("set_volume", cmd.args.get("level", 50))
        self.say(f"Звукът е {v} процента." if v is not None else random.choice(ACK))

    def do_mute(self, cmd):
        self._pc("set_mute", True)

    def do_unmute(self, cmd):
        self._pc("set_mute", False)
        self.say("Звукът е пуснат.")

    def do_media_pause(self, cmd): self._video_or_key("pause", "pause")
    def do_media_play(self, cmd): self._video_or_key("play", "play")
    def do_media_next(self, cmd): self._video_or_key("next", "next")
    def do_media_prev(self, cmd): self._video_or_key("prev", "prev")

    def do_pixie_monitor(self, cmd):
        mon = getattr(self.ui, "monitor", None)
        if mon is not None:
            mon(cmd.args.get("which", "next"))
        self.say(random.choice(["Минавам!", "Ето ме тук!", "Готово!"]))

    # ---- таймери

    def _speak_seconds(self, s: int) -> str:
        foreign = i18n.duration_text(s)                  # на другите езици – с техните думи за единиците
        if foreign:
            return foreign
        if s < 60:
            return f"{s} секунди"
        m, sec = divmod(s, 60)
        if m < 60:
            mins = "1 минута" if m == 1 else f"{m} минути"
            return mins + (f" и {sec} секунди" if sec else "")
        h, m = divmod(m, 60)
        return ("1 час" if h == 1 else f"{h} часа") + (f" и {m} минути" if m else "")

    def do_timer(self, cmd):
        secs = int(cmd.args.get("seconds", 0))
        if secs <= 0:
            self.say("Колко време да е таймерът?")
            return
        what = cmd.args.get("what", "")

        def ring():
            msg = f"Напомняне: {what}!" if what else "Времето изтече!"
            self.ui.visible(True)
            self.say(msg)

        t = threading.Timer(secs, ring)
        t.daemon = True
        t.start()
        self.timers.append(t)
        self.say(f"Слагам таймер за {self._speak_seconds(secs)}.")

    do_remind = do_timer

    def do_timer_cancel(self, cmd):
        n = sum(1 for t in self.timers if t.is_alive())
        for t in self.timers:
            t.cancel()
        self.timers.clear()
        self.say("Спрях таймерите." if n else "Няма пуснати таймери.")

    # ---- писане и клавиши

    def do_type(self, cmd):
        txt = cmd.args.get("text", "")
        if not txt:
            return
        self._pc("type_text", txt)
        self.ui.bubble("⌨ " + txt, "me")

    def do_press(self, cmd):
        key = cmd.args.get("key", "")
        if self.pc is None:
            return
        try:
            self.pc.press(key if "+" in key or len(key) > 1 else key)
        except ValueError:
            self.say("Не знам този клавиш.")

    # ---- програми

    def do_open_app(self, cmd):
        name = cmd.args.get("name", "")
        if self.apps is None:
            return
        if self.pc is not None and hasattr(self.pc, "focus_app"):
            got = self.pc.focus_app(name)
            if got:                          # вече е отворена → само я показваме, не пускаме втора
                self.say(f"{got[1]} вече е отворен, ето го.")
                return
        item = self.apps.find(name)
        if item is None:
            site = commands.match_site(name)
            if site:
                return self.do_open_site(Command("open_site", {"url": site, "name": name}, cmd.text))
            self.say(f"Не намерих програма {name}. Да потърся ли в Гугъл?")
            return
        self.apps.launch(item)
        self.say(f"Отварям {item['name']}.")

    # ---- свои команди (data/commands.toml): стъпките по ред, през същите методи като останалите команди

    def do_pack(self, cmd):
        pack = self.packs.get(cmd.args.get("name", "")) if self.packs is not None else None
        if pack is None:
            self.say("Тази команда вече я няма.")
            return
        log.info("своя команда: %s (%d стъпки)", pack.name, len(pack.steps))
        if pack.say:
            self.say(pack.say)
        for kind, value in pack.steps:
            if self._abort.is_set() or self._stop.is_set():
                log.info("своя команда %s: прекъсната", pack.name)
                return
            try:
                if self._pack_step(kind, value) is False:
                    return
            except Exception:
                log.exception("своя команда %s: стъпка %s", pack.name, kind)

    def _pack_step(self, kind: str, value) -> bool | None:
        if kind == "open":
            if self._browser_ok():
                self.web.open(value)
        elif kind == "app":
            if packs_mod.pc.is_blocked(value):
                log.warning("своя команда: програмата %r е забранена", value)
            elif self.apps is not None:
                got = self.pc.focus_app(value) if self.pc is not None and hasattr(self.pc, "focus_app") else None
                item = None if got else self.apps.find(value)
                if item is not None:
                    self.apps.launch(item)
                elif not got:
                    log.warning("своя команда: не намирам програма %r", value)
        elif kind == "keys":
            if self.pc is not None:
                self.pc.press(value)
        elif kind == "type":
            self._pc("type_text", value)
        elif kind == "say":
            self.say(value)
        elif kind == "volume":
            self._pc("set_volume", int(value))
        elif kind == "youtube":
            if self._browser_ok():
                self.web.youtube(value)
        elif kind == "search":
            if self._browser_ok():
                self.web.search(value)
        elif kind == "wait":
            if self._abort.wait(float(value)):
                return False
        elif kind == "run":
            path, args = packs_mod.check_run(value[0], value[1])      # файлът може да е изчезнал след зареждането
            packs_mod.launch_file(path, args)
        return None

    # ---- Discord: в кой войс си и с кого (само чете прозореца)

    def do_voice_who(self, cmd):
        try:
            from . import discord_ui
            st = discord_ui.current_voice(self.cfg.get("discord_me", ""))
        except Exception:
            log.exception("voice_who")
            st = {"connected": False}
        if not st.get("connected"):
            self.say("Не виждам да си във войс в Discord.")
            return
        # имената – без украшения и дейности; на български и руски латиницата се изписва на кирилица (за гласа)
        cyr = i18n.current() in ("bg", "ru")
        chan = discord_ui.spoken_name(st.get("channel", ""), cyrillic=cyr)
        server = discord_ui.spoken_name(st.get("server", ""), cyrillic=cyr)
        v = i18n.VOICE[i18n.current()]                                # „в канал …“ и „и“ – на избрания език
        where = (v["chan"].format(chan) if chan else v["voice"]) + (v["server"].format(server) if server else "")
        members = [n for n in (discord_ui.spoken_name(m, cyrillic=cyr) for m in st.get("members", [])) if n]
        if members:
            who = ", ".join(members[:-1]) + (v["and"] if len(members) > 1 else "") + members[-1]
            self.say(f"Говориш {where} с {who}.")
        elif st.get("channel"):
            self.say(f"Ти си {where}, но не виждам кой е вътре. Отвори сървъра в Discord.")
        else:
            self.say("Във войс си, но не виждам канала.")

    # ---- съобщения в Discord (с клавиатурата, като теб – без ботове)

    def do_discord_msg(self, cmd):
        if self.pc is None or not hasattr(self.pc, "focus_app"):
            return
        who, msg = cmd.args.get("who", ""), cmd.args.get("text", "")
        got = self.pc.focus_app("discord")
        if not got and self.apps is not None:
            item = self.apps.find("discord")
            if item:
                self.apps.launch(item)
                got = self.pc.wait_for_app("discord", 15)
        if not got:
            self.say("Не мога да отворя Discord.")
            return
        hwnd = got[0]
        if not self.pc.is_foreground(hwnd):
            self.say("Discord не иска да излезе отпред. Кликни на него и ми кажи пак.")
            return
        if who:
            self.pc.press("Control+k")              # бързото търсене на Discord
            time.sleep(0.4)
            self.pc.type_text(who)
            time.sleep(0.9)
            self.pc.press("Enter")
            time.sleep(0.9)
        if not self.pc.is_foreground(hwnd):
            self.say("Discord вече не е отпред, спрях.")
            return
        self.pc.type_text(msg)
        self.pending = {"kind": "discord", "hwnd": hwnd, "until": time.monotonic() + 40, "text": msg}
        to = f" на {who}" if who else ""
        self.say(f"Написах{to}: {msg}. Да го пратя ли?")

    def _pending_send(self):
        p, self.pending = self.pending, None
        if p.get("kind") == "click":
            return self._click(p["item"])
        hwnd = p.get("hwnd")
        if not self.pc.is_foreground(hwnd):
            self.pc.focus_window(hwnd)
        if not self.pc.is_foreground(hwnd):
            self.say("Discord не е отпред, затова не пратих.")
            return
        self.pc.press("Enter")
        self.say("Пратих го.")

    def _pending_cancel(self):
        p, self.pending = self.pending, None
        if p.get("kind") == "click":
            return self.say("Добре, не го натискам.")
        hwnd = p.get("hwnd")
        if not self.pc.is_foreground(hwnd):
            self.pc.focus_window(hwnd)
        if self.pc.is_foreground(hwnd):
            self.pc.press("Control+a")
            self.pc.press("Backspace")
        self.say("Добре, изтрих го.")

    def do_close_app(self, cmd):
        name = cmd.args.get("name", "")
        closed = self._pc("close_app", name) or []
        self.say(f"Затворих {', '.join(closed)}." if closed else f"Не намерих отворена програма {name}.")

    # ---- браузър

    @property
    def web(self):
        """Твоят Brave (ако разширението е свързано), иначе Chrome-ът на асистента."""
        b = self.brave
        if b is not None and self.cfg.get("sites_in", "brave") == "brave" and getattr(b, "available", False):
            return b
        return self.browser

    def _browser_ok(self) -> bool:
        if self.web is None:
            self.say("Нямам браузър.")
            return False
        return True

    def _brave_shell(self) -> bool:
        """Разширението ѝ в Brave не е свързано: сайтовете и търсенията пак се отварят в твоя Brave
        (с неговата команда), а не в отделния ѝ Chrome. Четене на страници и табове без разширението няма."""
        if self.cfg.get("sites_in", "brave") != "brave" or not callable(getattr(self.pc, "open_in_brave", None)):
            return False
        if self.brave is not None and getattr(self.brave, "available", False):
            return False
        return bool(self.pc.brave_exe()) and not getattr(self.browser, "is_open", False)

    def _on_youtube(self) -> bool:
        """Току-що си отворил или търсил в Ютуб (или страницата отпред е Ютуб) → „намери X“ търси там."""
        if time.monotonic() - self._yt_at < 180:
            return True
        try:
            return not self._brave_shell() and "youtube." in (self.web.current_url() or "")
        except Exception:
            return False

    def do_browser_open(self, cmd):
        if self._brave_shell():                 # твоят Brave, не отделният ѝ Chrome
            self.say(random.choice(ACK))
            focus = getattr(self.pc, "focus_app", None)
            if focus is None or focus("brave") is None:
                self.pc.open_in_brave("")
            return
        if self._browser_ok():
            self.say(random.choice(ACK))        # първо отговаря, после отваря (отварянето трае около секунда)
            self.web.open()

    def do_browser_pick(self, cmd):
        """„Отвори ми Хром, отделно, не в Brave“ / „отвори Брейв“ – избира в кой браузър работи оттук нататък."""
        which = cmd.args.get("which", "chrome")
        if which == "brave":
            self.cfg["sites_in"] = "brave"
            if self.brave is not None and getattr(self.brave, "available", False):
                self.say("Добре, в твоя Брейв.")
                self.brave.open()
                return
            item = self.apps.find("Brave") if self.apps is not None else None
            if item is not None:
                self.apps.launch(item)
                self.say(f"Отворих Брейв. За да го управлявам, включи разширението {self.cfg.get('name') or 'Пикси'}.")
            else:
                self.say("Не намирам Брейв.")
            return
        self.cfg["sites_in"] = "own"            # оттук нататък сайтовете се отварят в отделния Хром
        if self.browser is None:
            self.say("Нямам браузър.")
            return
        self.say("Добре, в отделен Хром.")
        self.browser.open()

    def do_browser_close(self, cmd):
        if self.browser is not None and self.browser.is_open:
            self.browser.close()
            self.say("Затворих моя браузър.")
        elif self.web is self.brave and self.brave is not None:
            self.say("Твоя Brave не го затварям. Мога да затворя таб.")

    def _front_browser(self, title: str = "") -> None:
        """Изкарва прозореца на Brave отпред. Разширението само не може да го вдигне над другите програми,
        затова отварянето понякога „не се вижда“ (табът е в прозорец отзад или на другия монитор)."""
        wins = getattr(self.pc, "app_windows", None)
        focus = getattr(self.pc, "focus_window", None)
        if wins is None or focus is None:
            return
        try:
            found = wins("brave")
            want = (title or "").strip()[:40]
            pick = next((w[0] for w in found if want and str(w[2]).startswith(want)), found[0][0] if found else None)
            if pick:
                focus(pick)
        except Exception:
            log.exception("прозорецът на браузъра не излезе отпред")

    def do_open_site(self, cmd):
        if not self._browser_ok():
            return
        url = cmd.args.get("url")
        if not url:
            return self.do_search(Command("search", {"query": cmd.args.get("name", "")}, cmd.text))
        name = cmd.args.get("name") or url
        if "youtube." in url:
            self._yt_at = time.monotonic()
        if self._brave_shell():
            self.say(f"Отварям {name}.")
            self.pc.open_in_brave(url)
            return
        fresh = " нов" in " " + commands.norm(cmd.text or "")          # „отвори Ютуб в нов таб“
        tab = None
        if not fresh and hasattr(self.web, "find_tab"):
            try:
                tab = self.web.find_tab(url)
            except Exception:
                tab = None
        if tab is not None:                          # вече е отворен → показва него, вместо да трупа табове
            self.say("Вече е отворено, показвам ти го.")
            self.web.show_tab(tab)
            self._front_browser(str(tab.get("title") or ""))
            return
        self.say(f"Отварям {name}.")
        (getattr(self.web, "open_new", None) or self.web.open)(url)
        self._front_browser()

    def do_search(self, cmd):
        if not self._browser_ok():
            return
        q = cmd.args.get("query", "") or (self._last_query if cmd.args.get("same") else "")
        if not q:
            self.say("Какво да потърся?")
            return
        if not re.search(r"гугъл|google|интернет", commands.norm(cmd.text or "")) and self._on_youtube():
            return self.do_youtube(Command("youtube", {"query": q}, cmd.text))    # в Ютуб си → търси там
        self._last_query = q
        self.say(f"Търся {q}.")
        if self._brave_shell():
            self.pc.open_in_brave("https://www.google.com/search?q=" + quote_plus(q))
            return
        res = self.web.search(q)
        if not res:
            self.say("Не виждам резултати. Може Гугъл да иска проверка – погледни браузъра.")
            return
        first = res[0]["title"]
        self.say(f"Намерих {len(res)} резултата. Първият е: {first}. Да го отворя ли, или да го прочета?")

    def do_site_search(self, cmd):
        """„напиши в търсачката X“ – в Ютуб, ако си там; иначе в Гугъл."""
        q = cmd.args.get("q") or cmd.args.get("query", "")
        url = ""
        try:
            url = self.web.current_url() if self.web is not None else ""
        except Exception:
            pass
        if "youtube." in url or self._on_youtube():
            return self.do_youtube(Command("youtube", {"query": q}, cmd.text))
        return self.do_search(Command("search", {"query": q}, cmd.text))

    def do_youtube(self, cmd):
        if not self._browser_ok():
            return
        q = cmd.args.get("query", "") or (self._last_query if cmd.args.get("same") else "")
        if not q:
            self.say("Какво да потърся в Ютуб?")
            return
        self._last_query, self._yt_at = q, time.monotonic()
        self.say(f"Търся {q} в Ютуб.")
        if self._brave_shell():
            self.pc.open_in_brave("https://www.youtube.com/results?search_query=" + quote_plus(q))
            return
        self.web.youtube(q)
        if any(w in cmd.text for w in _PLAY_WORDS) and self.web.youtube_play_first():
            self.say("Пускам първото видео.")

    def do_yt_first(self, cmd):
        """„пусни първата песен“ – първото видео от търсенето в Ютуб; ако не сме в Ютуб – първият резултат."""
        if not self._browser_ok():
            return
        try:
            url = self.web.current_url() or ""
        except Exception:
            url = ""
        if "youtube." in url and self.web.youtube_play_first():
            self.say("Пускам първото видео.")
            return
        self.do_open_result(Command("open_result", {"n": 1}, cmd.text))

    def do_open_result(self, cmd):
        if not self._browser_ok():
            return
        item = self.web.open_result(cmd.args.get("n", 1))
        if item is None:
            self.say("Нямам такъв резултат. Първо ми кажи какво да потърся.")
            return
        self.say(f"Отварям: {item['title']}.")

    def do_read_result(self, cmd):
        if not self._browser_ok():
            return
        item = self.web.open_result(cmd.args.get("n", 1))
        if item is None:
            self.say("Нямам такъв резултат.")
            return
        self.do_read(cmd)

    def do_read(self, cmd):
        if not self._browser_ok():
            return
        if not self.web.is_open:
            self.say("Няма отворена страница. Кажи ми какво да потърся.")
            return
        title, text = self.web.read_page()
        self.page_text = text
        if len(text) < 80:
            self.say("На тази страница не намирам текст за четене.")
            return
        self.say(f"{title}." if title else "Чета.")
        for s in sentences(text):
            self._speak(s, to_mic=False)

    def do_summarize(self, cmd):
        if not self._browser_ok():
            return
        if not self.web.is_open:
            self.say("Няма отворена страница.")
            return
        title, text = self.web.read_page()
        if len(text) < 80:
            self.say("Тук няма много текст за обобщаване.")
            return
        if self.llm is None:
            self.say(" ".join(sentences(text)[:3]))
            return
        self.ui.state("thinking")
        self.say(self.llm.summarize(f"{title}\n\n{text}"))

    def do_scroll(self, cmd):
        if self._browser_ok() and self.web.is_open:
            self.web.scroll(cmd.args.get("dir", "down"))

    def do_back(self, cmd):
        if self._browser_ok() and self.web.is_open:
            self.web.back()

    def do_forward(self, cmd):
        if self._browser_ok() and self.web.is_open:
            self.web.forward()

    def do_reload(self, cmd):
        if self._browser_ok() and self.web.is_open:
            self.web.reload()

    def do_tab_new(self, cmd):
        if self._browser_ok():
            self.web.new_tab()

    def do_tab_close(self, cmd):
        q = cmd.args.get("n") or cmd.args.get("query")
        if q is not None and self.web is self.brave and self.brave is not None:
            t = self.brave.close_tab(q)
            self.say(f"Затворих {t.get('title', 'таба')}." if t else "Не намирам такъв таб.")
            return
        if self._browser_ok() and self.web.is_open:
            self.web.close_tab()

    # ---- твоя Brave: табове и видео

    def _brave_ok(self) -> bool:
        if self.brave is None or not getattr(self.brave, "available", False):
            self.say(f"Не съм свързана с твоя Brave. Включи разширението {self.cfg.get('name') or 'Пикси'} в brave://extensions.")
            return False
        return True

    def do_tab_go(self, cmd):
        if not self._brave_ok():
            return
        q = cmd.args.get("n") if cmd.args.get("n") is not None else cmd.args.get("query", "")
        t = self.brave.go_tab(q)
        if t is None:
            self.say("Не намирам такъв таб.")
            return
        title = (t.get("title") or "").split(" - ")[0][:60]
        self.say(f"Ето: {title}." if title else "Готово.")

    def do_tab_list(self, cmd):
        if not self._brave_ok():
            return
        tabs = self.brave.tabs()
        if not tabs:
            self.say("Няма отворени табове.")
            return
        names = [(t.get("title") or "").split(" - ")[0][:40] for t in tabs[:6]]
        listed = ", ".join(n for n in names if n)
        if len(tabs) > 6:
            listed += " " + i18n.tr(f"и още {len(tabs) - 6}")
        self.say(f"Имаш един таб: {listed}." if len(tabs) == 1 else f"Имаш {len(tabs)} таба: {listed}.")

    def do_yt_volume(self, cmd):
        if self.brave is None or not getattr(self.brave, "available", False):
            d = cmd.args.get("delta")
            if d is not None and self.pc is not None:
                v = self.pc.change_volume(d)
                self.say(f"Не съм свързана с Brave, затова смених общия звук на {v} процента.")
            else:
                self._brave_ok()
            return
        v, t = self.brave.video_volume(cmd.args.get("level"), cmd.args.get("delta"))
        if t is None:
            self.say("Не виждам отворен Ютуб.")
        elif v is None:
            self.say("В този таб няма видео.")
        else:
            self.say(f"Ютуб е на {v} процента.")

    def do_yt_seek(self, cmd):
        if not self._brave_ok():
            return
        secs = int(cmd.args.get("seconds", 0))
        if self.brave.video("seek", secs) is None:
            self.say("Не виждам отворен Ютуб.")

    def _video_or_key(self, action: str, key: str) -> None:
        if self.brave is not None and getattr(self.brave, "available", False):
            try:
                if self.brave.video(action) is not None:
                    return
            except Exception:
                log.exception("video")
        self._pc("media", key)


def greeting(first_run: bool, name: str = "Pixie") -> str:
    h = datetime.now().hour
    hello = "Добро утро" if 5 <= h < 12 else "Добър ден" if h < 18 else "Добър вечер"
    hello = i18n.tr(hello)                      # поздравът – на избрания език (останалото се превежда от say)
    if first_run:
        intro = i18n.tr(f"Аз съм {name}. Кажи моето име и какво да направя, например: {name}, отвори Ютуб.")
        return f"{hello}! {intro}"
    return f"{hello}! " + i18n.tr("Тук съм!")
