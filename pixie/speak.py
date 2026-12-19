"""Текст → глас. Двигателят е сменяем (Piper „Dimitar“, bgmtts3, поточният bgmtts2).

Говори изречение по изречение: докато казва първото, следващото вече се прави.
Подава силата на звука (0..1) на всеки ~30 ms, за да мърда устата на Пикси.

Бързина: кеш на синтезирания звук (prepare/warm), един дълготраен изходен поток (без отваряне на поток за всяко
изречение), поточни двигатели (първият звук идва веднага щом е готов първият къс) и меко озвучаване (soften)."""

from __future__ import annotations

import collections
import logging
import queue
import re
import threading
import time
from typing import Callable

import numpy as np

from .config import MODELS
from .text import sentences

log = logging.getLogger("pixie.speak")

RATE = 24000          # честотата на дълготрайния поток; всичко друго се преизчислява
FADE = 48             # 2 ms омекотяване при прекъсване/подновяване на звука (без прашене)


class PiperEngine:
    def __init__(self, voice: str, speed: float = 1.0):
        self.path = MODELS / "voices" / voice
        self.speed = speed
        self._voice = None

    def synth(self, text: str) -> tuple[np.ndarray, int]:
        from piper_tts import PiperVoice, SynthesisConfig
        if self._voice is None:
            self._voice = PiperVoice.load(str(self.path))
        cfg = SynthesisConfig(length_scale=1.0 / max(0.5, min(2.0, self.speed)))
        chunks = list(self._voice.synthesize(text, syn_config=cfg))
        if not chunks:
            return np.zeros(0, dtype=np.float32), 22050
        audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return audio, chunks[0].sample_rate


class BgmttsEngine:
    """Български глас от „Глас БГ“ (bgmtts3, MIT): женски гласове, ударения, числа с думи. Офлайн, процесор."""

    VOICES = ("woman1", "woman2", "woman3", "man1", "man2", "man3")

    def __init__(self, voice: str = "woman1", speed: float = 0.92, threads: int = 4, melody: float = 1.25,
                 small: bool = False):
        self.voice = voice if voice in self.VOICES else "woman1"
        self.speed = speed
        self.threads = threads
        self.melody = melody            # над 1 = по-жива интонация (по-малко „роботско“)
        self.small = small              # пълният модел звучи по-чисто; малкият е по-лек
        self._tts = None

    def synth(self, text: str) -> tuple[np.ndarray, int]:
        if self._tts is None:
            import warnings
            from bgmtts3 import TTS
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")      # „няма espeak-ng“ – английските думи се четат по български
                self._tts = TTS(model_dir=str(MODELS / "voices" / "bgmtts3"), small=self.small, threads=self.threads)
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            audio = self._tts.synth(text, voice=self.voice, speed=max(0.6, min(1.8, self.speed)),
                                    melody=max(0.8, min(1.6, self.melody)))
        return np.asarray(audio, dtype=np.float32), 24000


def make_engine(cfg: dict):
    """Гласът от настройките; ако не тръгне – по-простият, накрая временният Piper."""
    kind = cfg.get("tts_engine", "bgmtts2")
    voice, speed = cfg.get("bg_voice", "woman2"), cfg.get("tts_speed", 1.0)
    melody, soft = cfg.get("tts_melody", 1.0), float(cfg.get("tts_soft", 1.0) or 0.0)
    from . import i18n
    foreign = i18n.info(cfg.get("language"))["voice"]
    if foreign and i18n.normalize(cfg.get("language")) != "bg":    # друг език → гласът на Piper за него
        if (MODELS / "voices" / foreign).exists():
            eng = PiperEngine(foreign, speed)
            eng.soft = soft
            return eng
        log.warning("липсва гласът %s – пусни tools/fetch_models.py", foreign)
    if kind == "bgmtts2":
        try:
            if (MODELS / "voices" / "bgmtts2").exists():
                from .tts_alt import Bgmtts2Engine
                return Bgmtts2Engine(voice, speed, melody=melody, soft=soft)
        except Exception:
            log.exception("bgmtts2 не тръгна – минавам на bgmtts3")
    if kind in ("bgmtts", "bgmtts2"):
        try:
            import bgmtts3  # noqa: F401
            if (MODELS / "voices" / "bgmtts3" / "voices.json").exists():
                eng = BgmttsEngine(voice, speed, melody=melody, small=cfg.get("tts_small", True))
                eng.soft = soft                              # омекотява го Speaker (soften)
                return eng
        except Exception:
            log.exception("bgmtts3 не тръгна – минавам на Piper")
    eng = PiperEngine(cfg.get("piper_voice", "bg_BG-dimitar-medium.onnx"), speed)
    eng.soft = soft
    return eng


def envelope(audio: np.ndarray, rate: int, step_ms: int = 30) -> np.ndarray:
    """Сила на звука по 30 ms (0..1) – за движението на устата."""
    n = max(1, rate * step_ms // 1000)
    usable = len(audio) // n * n
    if usable == 0:
        return np.zeros(0, dtype=np.float32)
    rms = np.sqrt(np.mean(audio[:usable].reshape(-1, n) ** 2, axis=1))
    peak = float(np.percentile(rms, 95)) if rms.size else 1.0
    return np.clip(rms / max(peak, 1e-4), 0.0, 1.0).astype(np.float32)


def soften(audio: np.ndarray, rate: int, amount: float) -> np.ndarray:
    """Нежно, топло звучене: плавно спадане на високите (над ~5 kHz, до −6 dB), по-малко „съскане“ (6–9 kHz),
    лека топлина (+1 dB) около 200–400 Hz. Силата се запазва (±1 dB), без пренатоварване. amount 0 = без промяна."""
    a = np.asarray(audio, dtype=np.float32)
    amount = float(np.clip(amount, 0.0, 1.0))
    n = len(a)
    if amount <= 0.0 or n < 16:
        return a.copy()
    size = 1 << int(np.ceil(np.log2(n + 2048)))
    spec = np.fft.rfft(a.astype(np.float64), size)
    f = np.fft.rfftfreq(size, 1.0 / rate)
    db = -6.0 * amount / (1.0 + np.exp(-(f - 5500.0) / 700.0))
    db = db - 2.0 * amount * np.exp(-0.5 * ((f - 7500.0) / 1000.0) ** 2)
    db = db + 1.0 * amount * np.exp(-0.5 * ((f - 300.0) / 70.0) ** 2)
    out = np.fft.irfft(spec * 10.0 ** (db / 20.0), size)[:n]
    r0 = float(np.sqrt(np.mean(a.astype(np.float64) ** 2)))
    r1 = float(np.sqrt(np.mean(out ** 2)))
    if r1 > 1e-9 and r0 > 0:
        out = out * (r0 / r1)
    peak = float(np.max(np.abs(out))) if n else 0.0
    if peak > 0.99:
        out = out * (0.99 / peak)
    return out.astype(np.float32)


def _resample(a: np.ndarray, r_from: int, r_to: int) -> np.ndarray:
    if r_from == r_to or len(a) == 0:
        return a
    n = max(1, int(round(len(a) * r_to / r_from)))
    return np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)


_RAMP = np.linspace(0.0, 1.0, FADE, dtype=np.float32)


class _Lane:
    """Една опашка от звук към едно устройство (мониторът или кабелът)."""

    def __init__(self, name: str):
        self.name = name
        self.lock = threading.Lock()
        self.chunks: collections.deque = collections.deque()   # [масив, отместване, on_first]
        self.over: collections.deque = collections.deque()     # наслагване (звънче) [масив, отместване]
        self.pushed = 0
        self.played = 0
        self.dry = True
        self.stream = None
        self.device = None
        self.dead = False
        self.closing = False
        self.last_use = time.monotonic()

    def cb(self, outdata, frames, t, status):
        fire = []
        try:
            out = outdata[:, 0]
            out[:] = 0.0
            with self.lock:
                n = 0
                while n < frames and self.chunks:
                    c = self.chunks[0]
                    arr, off = c[0], c[1]
                    take = min(frames - n, len(arr) - off)
                    if take > 0:
                        if c[2] is not None:
                            fire.append(c[2])
                            c[2] = None
                        out[n:n + take] = arr[off:off + take]
                        n += take
                        c[1] = off + take
                    if c[1] >= len(arr):
                        self.chunks.popleft()
                self.played += n
                if n > 0:
                    if self.dry:
                        k = min(n, FADE)
                        out[:k] *= _RAMP[:k]
                    self.dry = False
                if n < frames:
                    if n > 0:
                        k = min(n, FADE)
                        out[n - k:n] *= _RAMP[:k][::-1]
                    self.dry = True
                if self.over:
                    for o in list(self.over):
                        m = min(frames, len(o[0]) - o[1])
                        out[:m] += o[0][o[1]:o[1] + m]
                        o[1] += m
                        if o[1] >= len(o[0]):
                            self.over.remove(o)
                    np.clip(out, -1.0, 1.0, out=out)
            now = time.monotonic()
            for f in fire:
                try:
                    f(now)
                except Exception:
                    pass
        except Exception:
            try:
                outdata[:] = 0.0
            except Exception:
                pass

    def finished(self):
        if not self.closing:
            self.dead = True


class PersistentOutput:
    """Един дълготраен нисколатентен изходен поток към устройство (WASAPI споделено с автоматично преизчисляване,
    иначе MME). Отваря се при нужда, затваря се след `idle_s` тишина, отваря се пак след грешка.
    Интерфейсът е същият като на тестовия FakeBackend: ensure/push/mix/remaining/played_s/pushed_s/flush/maintain/close."""

    def __init__(self, sd_module=None, idle_s: float = 20.0):
        self._sd = sd_module
        self.idle_s = idle_s
        self.lanes: dict[str, _Lane] = {}
        self._open_lock = threading.Lock()

    def _mod(self):
        if self._sd is None:
            import sounddevice
            self._sd = sounddevice
        return self._sd

    def _open_lane(self, lane: _Lane, device) -> None:
        sd = self._mod()
        kw = dict(samplerate=RATE, channels=1, dtype="float32", callback=lane.cb, finished_callback=lane.finished,
                  blocksize=RATE * 20 // 1000)
        stream = None
        if lane.name == "main" and device is None:
            try:
                apis = sd.query_hostapis()
                idx = next(i for i, a in enumerate(apis) if "WASAPI" in a["name"])
                dev = apis[idx]["default_output_device"]
                if dev < 0:
                    raise RuntimeError("няма изход")
                stream = sd.OutputStream(device=dev, latency="low", extra_settings=sd.WasapiSettings(auto_convert=True),
                                         **kw)
                stream.start()
            except Exception:
                log.info("WASAPI не стана – обикновеният изход")
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
                stream = None
        if stream is None:
            stream = sd.OutputStream(device=device, **kw)
            stream.start()
        lane.stream = stream
        lane.device = device
        lane.dead = False
        lane.closing = False
        lane.dry = True

    def _close_lane(self, lane: _Lane) -> None:
        s, lane.stream = lane.stream, None
        lane.closing = True
        with lane.lock:
            lane.chunks.clear()
            lane.over.clear()
            lane.pushed = lane.played = 0
        if s is not None:
            try:
                s.abort()
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass

    def ensure(self, devices: dict) -> bool:
        with self._open_lock:
            try:
                for name, dev in devices.items():
                    lane = self.lanes.get(name)
                    if lane is None:
                        lane = self.lanes[name] = _Lane(name)
                    if lane.stream is not None:
                        alive = True
                        try:
                            alive = bool(lane.stream.active)
                        except Exception:
                            alive = False
                        if lane.dead or not alive or lane.device != dev:
                            self._close_lane(lane)
                    if lane.stream is None:
                        self._open_lane(lane, dev)
                    lane.last_use = time.monotonic()
                return True
            except Exception:
                log.exception("изходният поток не се отвори")
                return False

    def push(self, name: str, audio: np.ndarray, rate: int, on_first=None) -> None:
        lane = self.lanes.get(name)
        if lane is None or len(audio) == 0:
            return
        a = np.ascontiguousarray(_resample(np.asarray(audio, dtype=np.float32), rate, RATE))
        with lane.lock:
            lane.chunks.append([a, 0, on_first])
            lane.pushed += len(a)
        lane.last_use = time.monotonic()

    def mix(self, name: str, audio: np.ndarray, rate: int) -> None:
        lane = self.lanes.get(name)
        if lane is None:
            return
        a = np.ascontiguousarray(_resample(np.asarray(audio, dtype=np.float32), rate, RATE))
        with lane.lock:
            lane.over.append([a, 0])
        lane.last_use = time.monotonic()

    def remaining(self, name: str | None = None) -> float:
        lanes = [self.lanes[name]] if name in self.lanes else ([] if name else list(self.lanes.values()))
        return max([(ln.pushed - ln.played) / RATE for ln in lanes] + [0.0])

    def played_s(self, name: str) -> float:
        ln = self.lanes.get(name)
        return ln.played / RATE if ln else 0.0

    def pushed_s(self, name: str) -> float:
        ln = self.lanes.get(name)
        return ln.pushed / RATE if ln else 0.0

    def flush(self) -> None:
        for ln in list(self.lanes.values()):
            with ln.lock:
                ln.chunks.clear()
                ln.pushed = ln.played = 0

    def maintain(self) -> None:
        now = time.monotonic()
        with self._open_lock:
            for ln in self.lanes.values():
                if ln.stream is not None and now - ln.last_use > self.idle_s and ln.pushed - ln.played <= 0:
                    self._close_lane(ln)

    def close(self) -> None:
        with self._open_lock:
            for ln in self.lanes.values():
                self._close_lane(ln)


def _ekey(engine) -> tuple:
    try:
        items = tuple(sorted((k, v) for k, v in vars(engine).items()
                             if not k.startswith("_") and isinstance(v, (int, float, str, bool, type(None)))))
    except Exception:
        items = ()
    return (type(engine).__name__, items)


class Speaker:
    """Опашка за говорене. say() не блокира; stop() прекъсва веднага.
    say(text, to_mic=True) – казва го и в микрофона (виртуалния кабел), за да я чуват в Discord/игри."""

    def __init__(self, engine, volume: float = 0.9, on_mouth: Callable[[float], None] | None = None,
                 on_start: Callable[[], None] | None = None, on_end: Callable[[], None] | None = None,
                 play: bool = True, mic_device: str | None = "CABLE Input", mic_monitor: bool = True,
                 backend=None, persistent: bool = True):
        self.engine = engine
        self.volume = volume
        self.on_mouth = on_mouth
        self.on_start = on_start
        self.on_end = on_end
        self.on_first_audio: Callable[[float], None] | None = None
        self.play = play
        self.soft = 0.0                    # 0..1; ако е 0, важи engine.soft (от настройките tts_soft)
        self.mic_device = mic_device       # част от името на изхода на виртуалния кабел
        self.mic_monitor = mic_monitor     # да го чуваш и ти в слушалките
        self.mic_volume = 1.0
        self.names: dict[str, str] = {}   # думи на латиница → как да се изговорят („Miko“ → „Мико“)
        self.q: queue.Queue = queue.Queue()
        self._gen = 0
        self._speaking = threading.Event()
        self._abort = threading.Event()
        self._lock = threading.RLock()
        self.spoken: list[str] = []      # за тестовете
        self.spoken_mic: list[str] = []  # за тестовете
        # кеш на синтезирания звук
        self.cache_max_items = 64
        self.cache_max_s = 60.0
        self._cache: collections.OrderedDict = collections.OrderedDict()
        self._cache_s = 0.0
        self._clock = threading.Lock()
        self._inflight: dict = {}
        self._synth_lock = threading.Lock()
        self._prep_pending = 0
        self.stats = {"hit": 0, "miss": 0}
        # изходен поток
        self._backend = backend
        self._persistent = persistent and play
        self._bad_until = 0.0
        self._first_armed = False
        self._segs: list = []
        self._drv: str | None = None
        threading.Thread(target=self._run, name="pixie-speak", daemon=True).start()

    # ---------- състояние ----------
    @property
    def speaking(self) -> bool:
        return self._speaking.is_set() or self.q.unfinished_tasks > 0     # и докато първото изречение още се синтезира

    def mic_index(self) -> int | None:
        """Номерът на изхода „CABLE Input“ (MME – приема всякаква честота)."""
        if not self.mic_device:
            return None
        try:
            import sounddevice as sd
            apis = sd.query_hostapis()
            for i, d in enumerate(sd.query_devices()):
                if d["max_output_channels"] > 0 and d["name"].lower().startswith(self.mic_device.lower()) \
                        and apis[d["hostapi"]]["name"] == "MME":
                    return i
        except Exception:
            log.exception("микрофонен изход")
        return None

    @property
    def mic_available(self) -> bool:
        return self.mic_index() is not None

    # ---------- кеш ----------
    def _soft(self) -> float:
        """Колко да омекотява Speaker. Двигател със собствено меко озвучаване (атрибут soft + stream) си го прави сам."""
        if callable(getattr(self.engine, "stream", None)) and hasattr(self.engine, "soft"):
            return 0.0
        s = self.soft if self.soft and self.soft > 0 else float(getattr(self.engine, "soft", 0.0) or 0.0)
        return float(min(1.0, max(0.0, s)))

    def _key(self, text: str) -> tuple:
        return (_ekey(self.engine), round(self._soft(), 3), text)

    def _store(self, key, audio: np.ndarray, rate: int) -> None:
        with self._clock:
            if key in self._cache:
                self._cache_s -= len(self._cache[key][0]) / max(1, self._cache[key][1])
            self._cache[key] = (audio, rate)
            self._cache.move_to_end(key)
            self._cache_s += len(audio) / max(1, rate)
            while len(self._cache) > 1 and (len(self._cache) > self.cache_max_items or self._cache_s > self.cache_max_s):
                _, (a, r) = self._cache.popitem(last=False)
                self._cache_s -= len(a) / max(1, r)

    def _cached(self, key):
        with self._clock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
            return hit

    def _audio(self, text: str) -> tuple[np.ndarray, int]:
        """Звукът за текста – от кеша или синтезиран (грешка на двигателя се вдига нагоре)."""
        key = self._key(text)
        while True:
            with self._clock:
                hit = self._cache.get(key)
                if hit is not None:
                    self._cache.move_to_end(key)
                    self.stats["hit"] += 1
                    return hit
                ev = self._inflight.get(key)
                if ev is None:
                    ev = self._inflight[key] = threading.Event()
                    break
            ev.wait(30)
        try:
            self.stats["miss"] += 1
            with self._synth_lock:
                a, r = self.engine.synth(text)
            a = np.asarray(a, dtype=np.float32)
            s = key[1]
            if s > 0 and len(a):
                a = soften(a, r, s)
            self._store(key, a, r)
            return a, r
        finally:
            with self._clock:
                self._inflight.pop(key, None)
            ev.set()

    def prepare(self, text: str) -> None:
        """Синтезира на заден план без да пуска (спекулация); после say(text) ползва кеша."""
        parts = sentences(self.spell(text))[:3]
        if not parts:
            return
        with self._clock:
            if self._prep_pending >= 4:
                return
            self._prep_pending += 1

        def go():
            try:
                for p in parts:
                    try:
                        self._audio(p)
                    except Exception:
                        log.exception("prepare")
            finally:
                with self._clock:
                    self._prep_pending -= 1
        threading.Thread(target=go, name="pixie-prepare", daemon=True).start()

    def warm(self, phrases) -> threading.Thread:
        """Зарежда двигателя и предварително синтезира кратки постоянни фрази (на заден план)."""
        phrases = list(phrases or [])

        def go():
            for ph in phrases:
                for p in sentences(self.spell(ph)):
                    try:
                        self._audio(p)
                    except Exception:
                        log.exception("warm")
            if not phrases:
                try:
                    with self._synth_lock:
                        self.engine.synth("Да.")
                except Exception:
                    log.exception("warm")
        th = threading.Thread(target=go, name="pixie-warm", daemon=True)
        th.start()
        return th

    # ---------- изход ----------
    def _get_backend(self):
        if not self.play:
            return None
        if self._backend is None and self._persistent:
            self._backend = PersistentOutput()
        if self._backend is None or time.monotonic() < self._bad_until:
            return None
        return self._backend

    def _route(self, to_mic: bool):
        """(устройства, [(лента, усилване)], водеща лента) или None, ако дълготрайният поток не е наличен."""
        be = self._get_backend()
        if be is None:
            return None
        mic = self.mic_index() if to_mic else None
        devices: dict = {}
        targets: list = []
        if mic is not None:
            devices["mic"] = mic
            targets.append(("mic", self.mic_volume))
        if mic is None or self.mic_monitor:
            devices["main"] = None
            targets.append(("main", self.volume))
        try:
            ok = be.ensure(devices)
        except Exception:
            log.exception("ensure")
            ok = False
        if not ok:
            self._bad_until = time.monotonic() + 30.0
            return None
        return devices, targets, targets[-1][0]

    def _fire_first(self, ts: float) -> None:
        cb = self.on_first_audio
        if cb is None:
            return

        def go():
            try:
                cb(ts)
            except Exception:
                log.exception("on_first_audio")
        threading.Thread(target=go, daemon=True).start()

    def _push_chunk(self, gen: int, info, audio: np.ndarray, rate: int, env: np.ndarray) -> bool:
        """Подава къс звук на лентите. False, ако междувременно е имало stop()."""
        if len(audio) == 0:
            return True
        be = self._backend
        _, targets, drv = info
        with self._lock:
            if gen != self._gen:
                return False
            start = be.pushed_s(drv)
            for lane, gain in targets:
                first = None
                if lane == drv and self._first_armed:
                    first = self._fire_first
                    self._first_armed = False
                be.push(lane, audio * gain, rate, on_first=first)
            self._drv = drv
            self._segs.append((start, env))
        return True

    def _mouth_tick(self) -> None:
        if not self.on_mouth or self._drv is None or self._backend is None:
            return
        try:
            segs = self._segs
            if not segs:
                return
            pos = self._backend.played_s(self._drv)
            while len(segs) > 1 and pos >= segs[1][0]:
                segs.pop(0)
            s0, env = segs[0]
            i = int((pos - s0) / 0.03)
            self.on_mouth(float(env[i]) if 0 <= i < len(env) else 0.0)
        except (IndexError, ValueError):
            pass

    @staticmethod
    def _chunk_env(chunk: np.ndarray, rate: int, peak: list) -> np.ndarray:
        n = max(1, rate * 30 // 1000)
        usable = len(chunk) // n * n
        if usable == 0:
            return np.zeros(0, dtype=np.float32)
        rms = np.sqrt(np.mean(chunk[:usable].reshape(-1, n) ** 2, axis=1))
        peak[0] = max(peak[0] * 0.98, float(np.percentile(rms, 95)), 1e-4)
        return np.clip(rms / peak[0], 0.0, 1.0).astype(np.float32)

    def chime(self) -> None:
        """Кратко нежно „дин-дон“ (0,15 s) – „слушам те“. Не затваря ушите ѝ, за да не изпусне командата."""
        if not self.play:
            self.spoken.append("<chime>")
            return

        def go():
            try:
                sr = 24000
                t = np.arange(int(sr * 0.075)) / sr
                env = np.sin(np.pi * t / t[-1]) ** 2
                tone = (np.concatenate([np.sin(2 * np.pi * 880 * t) * env, np.sin(2 * np.pi * 1320 * t) * env])
                        * 0.18 * self.volume).astype(np.float32)
                be = self._get_backend()
                if be is not None:
                    try:
                        if be.ensure({"main": None}):
                            be.mix("main", tone, sr)
                            return
                    except Exception:
                        log.exception("chime през потока")
                import sounddevice as sd
                sd.play(tone, sr, blocking=True)
            except Exception:
                log.exception("chime")
        threading.Thread(target=go, daemon=True).start()

    def set_engine(self, engine) -> None:
        """Друг глас (при смяна на героя). Кешът е по двигател, затова старите фрази не се бъркат."""
        self.stop()
        with self._synth_lock:
            self.engine = engine

    def spell(self, text: str) -> str:
        """Имената на латиница – както се изговарят (гласът чете само кирилица)."""
        for written, said in self.names.items():
            if written and said:
                text = re.sub(rf"(?<!\w){re.escape(written)}(?!\w)", said, text, flags=re.IGNORECASE)
        return text

    def say(self, text: str, to_mic: bool = False) -> None:
        parts = sentences(self.spell(text))
        gen = self._gen
        for p in parts:
            self.q.put((gen, p, to_mic))

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._abort.set()
            try:
                while True:
                    self.q.get_nowait()
                    self.q.task_done()
            except queue.Empty:
                pass
            self._segs.clear()
            if self._backend is not None:
                try:
                    self._backend.flush()
                except Exception:
                    log.exception("flush")
        self._finished()

    def _finished(self) -> None:
        """Казва навън „спрях да говоря“ (отваря ушите, затваря устата) – винаги, дори при прекъсване."""
        with self._lock:
            was = self._speaking.is_set()
            self._speaking.clear()
            self._first_armed = False
        if was:
            if self.on_mouth:
                self.on_mouth(0.0)
            if self.on_end:
                self.on_end()

    def wait(self, timeout: float = 60.0) -> None:
        end = time.monotonic() + timeout
        while self.speaking and time.monotonic() < end:
            time.sleep(0.05)

    # ---------- работната нишка ----------
    def _can_stream(self, text: str) -> bool:
        return (self.play and callable(getattr(self.engine, "stream", None)) and self._soft() == 0.0
                and self._get_backend() is not None and self._cached(self._key(text)) is None)

    def _prepare_item(self, item):
        """(item, звук, честота); звук None = ще се пуска поточно."""
        try:
            if self._can_stream(item[1]):
                return (item, None, RATE)
            a, r = self._audio(item[1])
            return (item, a, r)
        except Exception:
            log.exception("синтез")
            return None

    def _finish_utterance(self) -> None:
        """Изчаква опашката звук в потока да изсвири и чак тогава казва „свърших“."""
        be = self._backend
        if be is not None and self.play:
            g0 = self._gen
            try:
                limit = time.monotonic() + be.remaining() + 2.0
                while be.remaining() > 0 and g0 == self._gen and self.q.empty() and time.monotonic() < limit:
                    self._mouth_tick()
                    time.sleep(0.02)
            except Exception:
                log.exception("drain")
            if not self.q.empty() and g0 == self._gen:
                return
        self._finished()

    def _run(self) -> None:
        ahead = None
        while True:
            if ahead is None:
                if self.q.empty():
                    self._finish_utterance()
                try:
                    item = self.q.get(timeout=2.0)
                except queue.Empty:
                    if self._backend is not None:
                        try:
                            self._backend.maintain()
                        except Exception:
                            pass
                    continue
                if item[0] != self._gen:
                    self.q.task_done()
                    continue
                ahead = self._prepare_item(item)
                if ahead is None:
                    self.q.task_done()
                    continue
            item, audio, rate = ahead
            ahead = None
            gen, text, to_mic = item
            with self._lock:
                if gen != self._gen:
                    self.q.task_done()
                    continue
                self._abort.clear()
                if not self._speaking.is_set():
                    self._speaking.set()
                    self._first_armed = True
                    if self.on_start:
                        self.on_start()
            # следващото изречение се прави, докато това звучи
            nxt: dict = {}
            th = None
            if not self.q.empty():
                def prep():
                    try:
                        it = self.q.get_nowait()
                    except queue.Empty:
                        return
                    if it[0] != self._gen:
                        self.q.task_done()
                        return
                    nxt["v"] = self._prepare_item(it)
                    if nxt["v"] is None:
                        self.q.task_done()
                th = threading.Thread(target=prep, daemon=True)
                th.start()
            self.spoken.append(text)
            if to_mic:
                self.spoken_mic.append(text)
            try:
                if audio is None:
                    if not self._play_engine_stream(gen, text, to_mic):
                        audio, rate = self._audio(text)
                if audio is not None:
                    self._play(audio, rate, to_mic, gen)
            except Exception:
                log.exception("говорене")
            self.q.task_done()
            if th is not None:
                while th.is_alive():
                    self._mouth_tick()
                    th.join(0.03)
                ahead = nxt.get("v")
            if ahead is None and self.q.empty():
                self._finish_utterance()

    def _play_engine_stream(self, gen: int, text: str, to_mic: bool) -> bool:
        """Поточен двигател: свири къс по къс, още докато се синтезира. False = нищо не е подадено (върни се на synth)."""
        if not self._can_stream(text):
            return False
        info = self._route(to_mic)
        if info is None:
            return False
        key = self._key(text)
        parts: list = []
        peak = [1e-4]
        started = False
        complete = False
        with self._synth_lock:
            try:
                g = self.engine.stream(text)
            except Exception:
                log.exception("stream")
                return False
            try:
                for ch in g:
                    if gen != self._gen or self._abort.is_set():
                        return True
                    ch = np.asarray(ch, dtype=np.float32)
                    parts.append(ch)
                    if not self._push_chunk(gen, info, ch, RATE, self._chunk_env(ch, RATE, peak)):
                        return True
                    started = True
                complete = True
            except Exception:
                log.exception("поточен синтез")
                return started
            finally:
                try:
                    g.close()
                except Exception:
                    pass
        if complete and parts:
            self._store(key, np.concatenate(parts), RATE)
        return True

    def _play(self, audio: np.ndarray, rate: int, to_mic: bool = False, gen: int | None = None) -> None:
        env = envelope(audio, rate)
        if not self.play:
            if self._first_armed:
                self._first_armed = False
                if self.on_first_audio:
                    try:
                        self.on_first_audio(time.monotonic())
                    except Exception:
                        log.exception("on_first_audio")
            for v in env[:3]:
                if self.on_mouth:
                    self.on_mouth(float(v))
            return
        info = self._route(to_mic)
        if info is not None:
            self._push_chunk(self._gen if gen is None else gen, info, audio, rate, env)
            return
        self._play_legacy(audio, rate, to_mic)

    def _play_legacy(self, audio: np.ndarray, rate: int, to_mic: bool = False) -> None:
        """Резервният път: нов поток за всяко изречение (както преди)."""
        import sounddevice as sd
        step = rate * 30 // 1000
        env = envelope(audio, rate)
        targets: list[tuple[int | None, np.ndarray]] = []
        mic = self.mic_index() if to_mic else None
        if mic is not None:
            targets.append((mic, (audio * self.mic_volume).astype(np.float32)))
        if mic is None or self.mic_monitor:
            targets.append((None, (audio * self.volume).astype(np.float32)))
        streams, dones, positions = [], [], []

        def make_cb(data, k):
            def cb(outdata, frames, t, status):
                if self._abort.is_set():
                    outdata[:] = 0
                    raise sd.CallbackStop
                if k == len(targets) - 1 and self._first_armed:
                    self._first_armed = False
                    self._fire_first(time.monotonic())
                p = positions[k]
                chunk = data[p:p + frames]
                outdata[:len(chunk), 0] = chunk
                positions[k] = p + frames
                if len(chunk) < frames:
                    outdata[len(chunk):] = 0
                    raise sd.CallbackStop
            return cb

        try:
            for k, (dev, data) in enumerate(targets):
                positions.append(0)
                done = threading.Event()
                dones.append(done)
                s = sd.OutputStream(samplerate=rate, channels=1, dtype="float32", device=dev,
                                    callback=make_cb(data, k), finished_callback=done.set, blocksize=step)
                streams.append(s)
            for s in streams:
                s.start()
            limit = time.monotonic() + len(audio) / rate + 3.0      # предпазител: никога не „заседва“
            while not all(d.is_set() for d in dones) and time.monotonic() < limit:
                time.sleep(0.03)
                i = min(len(env) - 1, positions[-1] // max(1, step)) if len(env) else 0
                if self.on_mouth and len(env):
                    self.on_mouth(float(env[i]))
        except Exception:
            log.exception("възпроизвеждане")
        finally:
            for s in streams:
                try:
                    s.abort() if not s.stopped else None
                    s.close()
                except Exception:
                    pass
