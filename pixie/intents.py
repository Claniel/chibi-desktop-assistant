"""Разпознаване по смисъл: изречение → най-близката команда, когато точните правила (commands.parse) мълчат.

Малък многоезичен модел за изречения (paraphrase-multilingual-MiniLM-L12-v2, ONNX, ~118 MB, на процесора) превръща
всяко изречение в 384 числа. Примерните изречения от phrases.py (и тези от потребителските команди, packs.py) са
разчетени един път и пазени на диска; казаното се сравнява с тях за няколко милисекунди. Грешно чута дума
(„спри музиката“ → „спри музиката“) пак е близо до смисъла, затова улучва там, където регулярният израз не.

Правила за безопасност: изпълнява се само при висок резултат И ясна разлика до следващата различна команда;
опасните и свободнотекстовите команди никога не се пускат по прилика; команда с аргументи се изпълнява само
ако аргументите се четат от казаното със съществуващите помощници – иначе решава езиковият модел.
Няма ли модел (или не се зареди) – available е False и всичко е точно както преди."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from pathlib import Path
from typing import Callable

import numpy as np
from rapidfuzz import fuzz

from . import commands, config
from .commands import Command
from .text import find_number, norm, number_at, ordinal, phonetic

log = logging.getLogger("pixie.intents")

MODEL_DIR = config.MODELS / "intents"
CACHE_DIR = config.DATA / "cache"
MODEL_FILE = "model.onnx"
TOKENIZER_FILE = "tokenizer.json"
MAX_WORDS = 12                     # по-дълго изречение е разговор, не команда

# никога по прилика: затваряне, изход, писане, клавиши, говорене и писане към други хора, свободен текст
NEVER_BY_SIMILARITY = frozenset({
    "close_app", "tab_close", "browser_close", "pixie_quit", "type", "press", "mic_say", "mic_mode_on",
    "discord_msg", "search", "site_search", "youtube", "chat", "remind", "open_app", "browser_pick",
    "voice_id", "ui_click", "listen_mode",
})
# без аргументи: изпълняват се направо
ARGLESS = frozenset({
    "stop", "cancel", "help", "repeat", "time", "date", "mute", "unmute", "volume_up", "volume_down",
    "media_pause", "media_play", "media_next", "media_prev", "back", "forward", "reload", "tab_new", "tab_list",
    "read", "summarize", "pixie_hide", "pixie_show", "pixie_sleep", "pixie_wake", "voice_faster", "voice_slower",
    "voice_louder", "voice_quieter", "voice_who", "browser_open", "timer_cancel", "mic_mode_off", "yt_first",
    "screen_look",
})
# аргументите им се четат от казаното
ARGUMENTED = frozenset({
    "volume_set", "timer", "scroll", "open_result", "read_result", "tab_go", "yt_volume", "yt_seek", "open_site",
    "pixie_side", "pixie_monitor", "pixie_act", "pixie_look",     # движенията и размерът: безвредни, и на всички езици
})


# ---------------------------------------------------------------- модел

class OnnxEmbedder:
    """Изречения → единични вектори (средно по думите + L2). Само процесор, няколко нишки."""

    def __init__(self, model_dir: Path | None = None, threads: int = 3):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        d = Path(model_dir or MODEL_DIR)
        model, tok = d / MODEL_FILE, d / TOKENIZER_FILE
        if not model.is_file() or not tok.is_file():
            raise FileNotFoundError(f"няма модел за смисъла в {d}")
        self.key = f"{model.name}-{model.stat().st_size}-{int(model.stat().st_mtime)}"
        self.tokenizer = Tokenizer.from_file(str(tok))
        self.tokenizer.enable_truncation(max_length=96)
        self.tokenizer.enable_padding()
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, int(threads))
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        self.session = ort.InferenceSession(str(model), so, providers=["CPUExecutionProvider"])
        self._names = {i.name for i in self.session.get_inputs()}
        self._lock = threading.Lock()

    def encode(self, texts: list[str]) -> np.ndarray:
        out = []
        with self._lock:
            for i in range(0, len(texts), 32):
                enc = self.tokenizer.encode_batch(texts[i:i + 32])
                ids = np.array([e.ids for e in enc], dtype=np.int64)
                mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
                feed = {"input_ids": ids, "attention_mask": mask}
                if "token_type_ids" in self._names:
                    feed["token_type_ids"] = np.zeros_like(ids)
                hidden = self.session.run(None, feed)[0]
                m = mask[:, :, None].astype(np.float32)
                vec = (hidden * m).sum(1) / np.maximum(m.sum(1), 1e-9)
                out.append(vec / np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-9))
        return np.vstack(out).astype(np.float32) if out else np.zeros((0, 384), np.float32)


class Table:
    """Примерни изречения с отпечатъците им: етикет (команда), изречение, матрица."""

    def __init__(self, labels: list[str], phrases: list[str], matrix: np.ndarray):
        self.labels, self.phrases, self.matrix = labels, phrases, matrix
        self.names = list(dict.fromkeys(labels))
        self.index = np.array([self.names.index(x) for x in labels], dtype=np.int64)

    def vocab(self, label: str) -> set[str]:
        """Думите от примерните изречения на командата (за проверката „всяка дума обяснена ли е“)."""
        cache = self.__dict__.setdefault("_vocab", {})
        if label not in cache:
            cache[label] = {w for lab, p in zip(self.labels, self.phrases) if lab == label for w in p.split()}
        return cache[label]

    def best(self, vec: np.ndarray) -> list[tuple[str, float, str]]:
        """Най-доброто изречение на всяка команда, подредени по резултат."""
        if not len(self.labels):
            return []
        sims = self.matrix @ vec
        out = []
        for k, name in enumerate(self.names):
            idx = np.flatnonzero(self.index == k)
            j = idx[int(np.argmax(sims[idx]))]
            out.append((name, float(sims[j]), self.phrases[j]))
        return out


def _flat(phrases: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    labels, texts = [], []
    for intent, items in phrases.items():
        for p in items:
            n = norm(p)
            if n:
                labels.append(intent)
                texts.append(n)
    return labels, texts


class IntentMatcher:
    """match(text) → [(команда, резултат 0..1, най-близкото изречение)] – до три различни команди."""

    def __init__(self, embedder=None, phrases: dict[str, list[str]] | None = None, cache_dir: Path | None = None,
                 model_dir: Path | None = None, threads: int = 3):
        self._embedder = embedder
        self._phrases = phrases
        self._own_phrases = phrases is None          # примерите са от phrases.py (а не подадени за тест)
        self.language = "bg"                         # на какъв език са примерите (освен българските)
        self._cache_dir = Path(cache_dir) if cache_dir else CACHE_DIR
        self._model_dir = model_dir
        self._threads = threads
        self._table: Table | None = None
        self._extra: Table | None = None
        self._extra_src: dict[str, list[str]] = {}
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self.error = ""
        self.load_s = 0.0

    # ---- състояние

    @property
    def available(self) -> bool:
        return self._table is not None

    def start(self) -> None:
        """Зарежда на заден план – стартът на асистента не чака."""
        if self._thread is None:
            self._thread = threading.Thread(target=self.load, name="pixie-intents", daemon=True)
            self._thread.start()

    def wait(self, timeout: float | None = None) -> bool:
        return self._ready.wait(timeout) and self.available

    def load(self) -> bool:
        import time
        t0 = time.monotonic()
        try:
            if self._embedder is None:
                self._embedder = OnnxEmbedder(self._model_dir, self._threads)
            if self._phrases is None:
                from .phrases import all_phrases
                self._phrases = all_phrases(self.language)
            table = self._build(self._phrases, "intents")
            with self._lock:
                self._table = table
                self._rebuild_extra()
            self.load_s = time.monotonic() - t0
            log.info("смисълът е готов: %d изречения за %d команди (%.1f s)", len(table.labels),
                     len(table.names), self.load_s)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            log.warning("разпознаването по смисъл не е налично (%s) – работя само с точните правила", self.error)
            self._table = None
        finally:
            self._ready.set()
        return self.available

    # ---- отпечатъци и кеш на диска

    def _cache_path(self, name: str, labels: list[str], texts: list[str]) -> Path:
        h = hashlib.sha256()
        h.update(str(getattr(self._embedder, "key", "")).encode("utf-8"))
        for lab, t in zip(labels, texts):
            h.update(b"\x00" + lab.encode("utf-8") + b"\x01" + t.encode("utf-8"))
        return self._cache_dir / f"{name}-{h.hexdigest()[:16]}.npy"

    def _build(self, phrases: dict[str, list[str]], name: str) -> Table:
        labels, texts = _flat(phrases)
        if not texts:
            return Table([], [], np.zeros((0, 1), np.float32))
        path = self._cache_path(name, labels, texts)
        matrix = None
        try:
            if path.is_file():
                m = np.load(path)
                if m.ndim == 2 and m.shape[0] == len(texts):
                    matrix = m.astype(np.float32, copy=False)
        except (OSError, ValueError):
            matrix = None
        if matrix is None:
            matrix = self._embedder.encode(texts)
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp.npy")
                np.save(tmp, matrix)
                tmp.replace(path)
                for old in self._cache_dir.glob(f"{name}-*.npy"):      # остарелите отпечатъци
                    if old != path:
                        old.unlink(missing_ok=True)
            except OSError:
                log.warning("не мога да запиша кеша за смисъла в %s", self._cache_dir)
        return Table(labels, texts, matrix)

    def set_language(self, lang: str) -> None:
        """Примерите и на този език (на заден план; докато се смятат, важат старите)."""
        if lang == self.language or not self._own_phrases:
            self.language = lang
            return
        self.language = lang

        def go():
            try:
                from .phrases import all_phrases
                phrases = all_phrases(lang)
                if self._embedder is None:
                    return
                table = self._build(phrases, "intents")
                with self._lock:
                    if self.language == lang:
                        self._phrases, self._table = phrases, table
                log.info("смисълът за %s: %d изречения", lang, len(table.labels))
            except Exception:
                log.exception("примерите за %s", lang)
        threading.Thread(target=go, name="pixie-intents-lang", daemon=True).start()

    def set_extra(self, phrases: dict[str, list[str]]) -> None:
        """Изреченията на потребителските команди (етикет → изречения); заменят предишните."""
        with self._lock:
            self._extra_src = {k: list(v) for k, v in phrases.items() if v}
            self._rebuild_extra()

    def _rebuild_extra(self) -> None:
        if self._table is None or self._embedder is None:
            return
        try:
            self._extra = self._build(self._extra_src, "extra") if self._extra_src else None
        except Exception:
            log.exception("отпечатъци за потребителските команди")
            self._extra = None

    # ---- разпознаване

    def embed(self, text: str) -> np.ndarray:
        return self._embedder.encode([norm(text)])[0]

    def vocab(self, label: str) -> set[str]:
        for t in (self._table, self._extra):
            if t is not None and label in t.names:
                return t.vocab(label)
        return set()

    def match(self, text: str) -> list[tuple[str, float, str]]:
        table, extra = self._table, self._extra
        n = norm(text)
        if table is None or not n:
            return []
        try:
            vec = self._embedder.encode([n])[0]
        except Exception:
            log.exception("смисъл")
            return []
        found = table.best(vec)
        if extra is not None:
            found += extra.best(vec)
        found.sort(key=lambda r: -r[1])
        return found[:3]


# ---------------------------------------------------------------- аргументи от казаното

def _find_duration(words: list[str]) -> int | None:
    """Първата продължителност в изречението („след половин час“ → 1800), с помощника на commands."""
    for i in range(len(words)):
        best = None
        for j in range(i + 1, min(len(words), i + 8) + 1):
            d = commands._duration(" ".join(words[i:j]))
            if d:
                best = d
        if best:
            return best
    return None


def _site_in(words: list[str]) -> tuple[str, str] | None:
    """Име на сайт някъде в изречението → (адрес, име). Най-дългото съвпадение печели."""
    for size in (3, 2, 1):
        for i in range(len(words) - size + 1):
            cand = " ".join(words[i:i + size])
            if len(cand) < 3:
                continue
            url = commands.match_site(cand)
            if url:
                return url, cand
    return None


def _fill_volume_set(t: str, w: list[str]):
    lv = commands._level(t)
    return {"level": lv} if lv is not None else None


_HALF_HOUR = re.compile(r"\b(?:half an hour|half a hour|half hour|halbe stunde|halben stunde|полчаса|пол часа|"
                        r"media hora|половин час|половина час)\b")


def _fill_timer(t: str, w: list[str]):
    if _HALF_HOUR.search(t):                       # „half an hour“ иначе би се прочело като „hour“ = 1 час
        return {"seconds": 1800, "what": ""}
    secs = _find_duration(w)
    return {"seconds": secs, "what": ""} if secs else None


# думите за посоките на другите езици (текстът е вече през norm: „ё“ е станало „йо“)
_SCROLL_BOTTOM = (r"най[- ]?(?:долу|надолу)|в края|края|дъното|\bvery bottom\b|\bbottom\b|end of the page|"
                  r"самый низ|самом низу|конец страницы|конца страницы|в конец|ganz (?:nach )?unten|ende der seite|"
                  r"ans ende|hasta el fondo|al final|fondo|abajo del todo")
_SCROLL_TOP = (r"най[- ]?(?:горе|нагоре)|в началото|началото|\bvery top\b|\btop of the page\b|\bback to the top\b|"
               r"самый верх|начало страницы|в начало|ganz (?:nach )?oben|anfang der seite|arriba del todo|"
               r"al principio|al inicio")
_SCROLL_UP = r"нагоре|горе|качи|\bup\b|вверх|наверх|поднимись|oben|hoch|\bsube\b|subir|arriba"
_SCROLL_DOWN = r"надолу|долу|слез|\bdown\b|вниз|спустись|unten|runter|hinunter|\bbaja\b|bajar|abajo"


def _fill_scroll(t: str, w: list[str]):
    if re.search(_SCROLL_BOTTOM, t):
        return {"dir": "bottom"}
    if re.search(_SCROLL_TOP, t):
        return {"dir": "top"}
    up = re.search(_SCROLL_UP, t)
    down = re.search(_SCROLL_DOWN, t)
    if bool(up) == bool(down):
        return None
    return {"dir": "up" if up else "down"}


def _fill_n(t: str, w: list[str]):
    n = ordinal(t)
    if n is None:
        num = find_number(t)
        n = int(num) if num is not None and num == int(num) and 0 < num < 100 else None
    return {"n": n} if n is not None else None


_YT_DOWN = (r"по[- ]?тих|намали|свали|понижи|\bdown\b|quieter|lower|softer|decrease|leiser|runter|\bbaja\b|bajar|"
            r"más bajo|mas bajo|тише|потише|убавь|уменьши|понизь")
_YT_UP = (r"по[- ]?силн|усили|вдигни|\bup\b|louder|higher|raise|increase|lauter|hoch|\bsube\b|subir|más alto|"
          r"mas alto|громче|погромче|прибавь|увеличь|повысь")
_YT_TO = re.compile(r"\b(?:to|auf|al|hasta|zu)\b")          # „…up to 50“ – ниво, не промяна


def _fill_yt_volume(t: str, w: list[str]):
    num = find_number(t)
    down = re.search(_YT_DOWN, t)
    up = re.search(_YT_UP, t)
    # промяна със стъпка: „с десет“, „by ten“, „um zehn“, „прибавь … на десять“, „sube el vídeo diez“
    relative = (re.search(r"(?:^| )(?:с|със|by|um|por(?! ciento)) ", t) is not None
                or (num is not None and re.search(r"\b(?:прибавь|убавь|добавь|уменьши|увеличь|повысь|понизь)\b", t))
                or (num is not None and (up or down) and not re.search(r"[а-я]", t) and not _YT_TO.search(t)
                    and not re.search(r"\b(?:percent|prozent|ciento)\b", t)))
    if relative or (num is None and (up or down)):
        if bool(up) == bool(down):
            return None
        step = int(num) if num else 15
        return {"delta": -step if down else step}
    lv = commands._level(t)
    return {"level": lv} if lv is not None else None


_SEEK_FWD = r"напред|\bforward\b|\bahead\b|\bvor\b|vorwärts|adelante|adelanta|avanza|вперед|вперйод|дальше"
_SEEK_BACK = (r"назад|върни|обратно|\bback\b|rewind|zurück|atrás|atras|retrocede|retrasa|atrasa|верни|вернись|"
              r"отмотай")


def _fill_yt_seek(t: str, w: list[str]):
    secs = _find_duration(w)
    if not secs:
        return None
    fwd, back = re.search(_SEEK_FWD, t), re.search(_SEEK_BACK, t)
    if bool(fwd) == bool(back):
        return None
    return {"seconds": -secs if back else secs}


def _fill_open_site(t: str, w: list[str]):
    got = _site_in([x for x in re.split(r"[\s\-]+", t) if x])          # „netflix-seite“ → netflix
    return {"url": got[0], "name": got[1]} if got else None


def _fill_side(t: str, w: list[str]):
    left = re.search(r"ляв|лява|лево|вляво|наляво|отляво|влево|слева|левую|левой|левый|\bleft\b|\blinks\b|\blinke|izquierd", t)
    right = re.search(r"дяс|вдясно|надясно|отдясно|направо|вправо|справа|правую|правой|правый|\bright\b|"
                      r"\brechts\b|\brechte|derech", t)
    if bool(left) == bool(right):
        return None
    return {"side": "left" if left else "right"}


def _fill_monitor(t: str, w: list[str]):
    if re.search(r"предишн|предыдущ|\bprevious\b|\bprev\b|vorherig|anterior", t):
        return {"which": "prev"}
    if re.search(r"главн|основн|\bmain\b|\bprimary\b|haupt|principal", t):
        return {"which": "main"}
    n = ordinal(t)
    if n is not None and 0 < n < 10:
        return {"which": str(n)}
    if re.search(r"друг|следващ|следующ|\bother\b|\bnext\b|\banother\b|ander|nächst|nachst|siguiente|otro|otra", t):
        return {"which": "next"}
    return None


# „танцувай“, „dance“, „танцуй“, „tanz“, „baila“ … – кое движение (само една от петте; иначе не гадаем)
_ACTS = {
    "dance": r"танц|\bdanc|\btanz|\bbaila|\bdanza",
    "sit": r"седни|почини|\bsit\b|\bsetz\b|\bsetz dich|nimm platz|take a seat|siéntate|sientate|asiento|сядь|присядь|садись|"
           r"посиди|отдохни|\brest\b|\bdescansa|\bruh dich",
    "stand": r"стани|изправи|\bstand up|\bstand\b|steh auf|richte dich auf|\bstell dich auf|levántate|levantate|"
             r"de pie|ponte derecha|встань|вставай",
    "wave": r"помах|помаш|махни|\bwave\b|\bwaving|\bwinke|\bsaluda|\bagita",
    "cheer": r"подскочи|подскачай|скочи|радвай|зарадвай|\bjump\b|\bcheer\b|\bhüpf|\bjubel|freu dich|salta de|"
             r"da un salto|\balégrate|\bcelebra|подпрыгни|прыгай|порадуйся|\bbrinca",
}


def _fill_act(t: str, w: list[str]):
    found = [act for act, rx in _ACTS.items() if re.search(rx, t)]
    return {"act": found[0]} if len(found) == 1 else None


def _fill_look(t: str, w: list[str]):
    big = re.search(r"голям|порасни|\bbig\b|\bbigger\b|\blarge\b|\bgrow\b|\bgroß|\bgross|\bgrande|\bwachs|"
                    r"\bcrece|\bagranda|больш|вырасти|\bvergrößer", t)
    small = re.search(r"малк|мъничка|чиби|смали|\bsmall|\btiny\b|\bsmaller\b|\bshrink|\bklein|\bschrumpf|\bpeque|"
                      r"\benc[oó]ge|маленьк|меньш|уменьш|\bchibi\b|verkleiner", t)
    if bool(big) == bool(small):
        return None
    return {"which": "big" if big else "small"}


FILLERS: dict[str, Callable[[str, list[str]], dict | None]] = {
    "volume_set": _fill_volume_set, "timer": _fill_timer, "scroll": _fill_scroll, "open_result": _fill_n,
    "read_result": _fill_n, "tab_go": _fill_n, "yt_volume": _fill_yt_volume, "yt_seek": _fill_yt_seek,
    "open_site": _fill_open_site, "pixie_side": _fill_side, "pixie_monitor": _fill_monitor,
    "pixie_act": _fill_act, "pixie_look": _fill_look,
}


def fill_args(intent: str, text: str) -> dict | None:
    """Аргументите на командата от казаното; None = не може да се прочете сигурно (тогава не гадаем)."""
    t = norm(text)
    fn = FILLERS.get(intent)
    if fn is None:
        return {}
    try:
        return fn(t, t.split())
    except Exception:
        log.exception("аргументи за %s", intent)
        return None


# ---------------------------------------------------------------- решение

# думи, които не носят смисъл за команда
_STOP = frozenset("ми ме ти те си се да на в във с със от до за по и а но ли бе де ей ех ами е са съм ще го я ги му "
                  "им ни ви той тя то това този тази тези моля те бързо веднага още пак сега малко нещо там тук тука "
                  "ако може можеш хайде айде дай".split())


# думи, с които изреченията не са заповед към нея: въпрос с „ли“, говорещият или друг човек е подлог, друго време
_NOT_ORDERS = frozenset("ли аз той тя те ние вие вчера снощи довечера миналата утре".split())


def _near(w: str, vocab: set[str]) -> bool:
    if w in vocab:
        return True
    if len(w) < 4:
        return False
    pw = phonetic(w)
    return any(len(v) >= 4 and fuzz.ratio(pw, phonetic(v)) >= 75 for v in vocab)


def unexplained(words: list[str], vocab: set[str]) -> list[str]:
    """Думите на изречението, които не са нито обичайна дума, нито число, нито близки до дума от примерите."""
    out = []
    for i, w in enumerate(words):
        if w in _STOP or w.isdigit() or _near(w, vocab):
            continue
        if number_at(words, i)[1] or ordinal(w) is not None or (len(w) >= 3 and commands.match_site(w)):
            continue
        out.append(w)
    return out

def decide(matcher: IntentMatcher | None, text: str, high: float, margin: float,
           extra_ok: Callable[[str], bool] | None = None) -> Command | None:
    """Команда по смисъл за казаното или None (тогава решава езиковият модел).
    extra_ok(етикет) – дали етикет на потребителска команда („pack:име“) още съществува."""
    if matcher is None or not matcher.available:
        return None
    words = norm(text).split()
    if not words or len(words) > MAX_WORDS:
        return None
    if _NOT_ORDERS.intersection(words):
        return None                                             # въпрос с „ли“, разказ за друг човек или за друго време
    found = matcher.match(text)
    if not found:
        return None
    intent, score, phrase = found[0]
    if score < high:
        return None
    need = 0.0 if len(found) > 1 and found[1][0] == "chat" else margin      # разговорът само не бива да печели
    if len(found) > 1 and score - found[1][1] < need:
        log.info("по смисъл: %r → %s (%.2f) – неясно спрямо %s (%.2f), пропускам", text, intent, score,
                 found[1][0], found[1][1])
        return None
    if len(unexplained(words, matcher.vocab(intent))) > 0:
        log.info("по смисъл: %r → %s (%.2f) – има думи, които не са от командата, пропускам", text, intent, score)
        return None
    if intent.startswith("pack:"):
        if extra_ok is not None and not extra_ok(intent):
            return None
        log.info("по смисъл: %r → %s (%.2f)", text, intent, score)
        return Command("pack", {"name": intent[5:], "semantic": True}, text)
    if intent in NEVER_BY_SIMILARITY or (intent not in ARGLESS and intent not in ARGUMENTED):
        return None
    if intent in ARGLESS:
        if intent in ("volume_up", "volume_down") and find_number(text) is not None:
            return None                                         # „усили с 20“ – числото иска точното правило
        args: dict | None = {}
    else:
        args = fill_args(intent, text)
        if args is None:
            log.info("по смисъл: %r → %s (%.2f) – аргументите не се четат, пропускам", text, intent, score)
            return None
    log.info("по смисъл: %r → %s (%.2f)", text, intent, score)
    return Command(intent, args, text)
