"""Гласът на стопанина: Пикси изпълнява само казаното от твоя глас – не от телевизора, видео или гост.

Моделът е WeSpeaker ResNet34 (VoxCeleb, CC BY 4.0): малък ONNX на процесора. От звука се смятат 80 мел-ленти
(както в Kaldi), моделът ги превръща в „отпечатък“ на гласа (256 числа), а той се сравнява със запомнения.
Отпечатъкът стои само на този компютър (data/voiceprint.npy) и никъде не се праща.

Няма ли модел или запомнен глас – чуват се всички (както досега). Счупен модел никога не я прави глуха."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np

from .config import DATA, MODELS

log = logging.getLogger("pixie.voiceid")

MODEL = MODELS / "voiceid" / "voxceleb_resnet34_LM.onnx"
SR = 16000
FRAME, HOP, NFFT, BINS = 400, 160, 512, 80       # 25 ms прозорец, 10 ms стъпка, 80 мел-ленти
CHUNK = 320                                      # 20 ms – на такива парчета се търси къде има глас
# изречения за запомняне на гласа (показват се в балонче; докато се учи, нищо от тях не се изпълнява)
LINES = [
    "Пикси, колко е часът и какъв ден сме днес?",
    "Пикси, пусни ми музика и намали звука наполовина.",
    "Пикси, отвори браузъра и потърси нещо интересно.",
]


@lru_cache(maxsize=1)
def _bank() -> np.ndarray:
    """80 триъгълни мел-филтъра върху 256 честотни ленти (20 Hz – 8 kHz), както ги прави Kaldi."""
    def mel(f):
        return 1127.0 * np.log(1.0 + np.asarray(f, dtype=np.float64) / 700.0)

    edges = np.linspace(mel(20.0), mel(SR / 2), BINS + 2)
    freqs = mel(np.arange(NFFT // 2) * SR / NFFT)
    left, mid, right = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    up, down = (freqs - left) / (mid - left), (right - freqs) / (right - mid)
    return np.maximum(0.0, np.minimum(up, down)).astype(np.float32)


@lru_cache(maxsize=1)
def _window() -> np.ndarray:
    return (0.54 - 0.46 * np.cos(2 * np.pi * np.arange(FRAME) / (FRAME - 1))).astype(np.float32)


def as_float(audio) -> np.ndarray:
    """Звук от микрофона (int16) или вече в [-1, 1] → float32 в [-1, 1]."""
    a = np.asarray(audio)
    if a.dtype.kind in "iu":
        return a.astype(np.float32).reshape(-1) / 32768.0
    return a.astype(np.float32).reshape(-1)


def voiced(audio) -> np.ndarray:
    """Само частите с глас: 20 ms парчета, по-силни от една десета от най-силното (и от прага за тишина)."""
    x = as_float(audio)
    n = len(x) // CHUNK
    if n == 0:
        return x[:0]
    parts = x[:n * CHUNK].reshape(n, CHUNK)
    rms = np.sqrt((parts.astype(np.float64) ** 2).mean(axis=1))
    keep = rms >= max(0.1 * float(rms.max()), 0.004)
    return parts[keep].reshape(-1)


def speech_seconds(audio) -> float:
    return len(voiced(audio)) / SR


def chunks(clips: list, seconds: float = 1.5) -> list[np.ndarray]:
    """Слива записите (само частите с глас) на парчета с поне seconds глас – кратко изречение само
    дава неточен отпечатък, затова отива при съседното."""
    out: list[np.ndarray] = []
    cur: list[np.ndarray] = []
    for c in clips:
        cur.append(voiced(c))
        if sum(len(x) for x in cur) >= seconds * SR:
            out.append(np.concatenate(cur))
            cur = []
    rest = np.concatenate(cur) if cur else np.zeros(0, np.float32)
    if len(rest) and out and len(rest) < seconds * SR:
        out[-1] = np.concatenate([out[-1], rest])
    elif len(rest):
        out.append(rest)
    return out


def fbank(audio) -> np.ndarray:
    """Мел-ленти [кадри, 80] като на Kaldi (без шум, прозорец на Хаминг), с извадена средна стойност."""
    x = as_float(audio) * 32768.0
    if len(x) < FRAME:
        return np.zeros((0, BINS), np.float32)
    n = 1 + (len(x) - FRAME) // HOP
    fr = x[np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]]
    fr = fr - fr.mean(axis=1, keepdims=True)
    fr = np.concatenate([fr[:, :1] * (1 - 0.97), fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1) * _window()
    spec = np.fft.rfft(fr, NFFT, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2)[:, :NFFT // 2].astype(np.float32)
    out = np.log(np.maximum(power @ _bank().T, np.finfo(np.float32).eps))
    return (out - out.mean(axis=0, keepdims=True)).astype(np.float32)


def _unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32).reshape(-1)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


class VoiceId:
    """Запомнен глас + проверка „ти ли говориш“. Всичко е по желание: без модел/отпечатък active е False."""

    def __init__(self, model: Path | None = None, store: Path | None = None, threshold: float = 0.30,
                 min_seconds: float = 0.8, threads: int = 2, embedder=None):
        self.model = Path(model) if model is not None else MODEL
        self.store = Path(store) if store is not None else DATA / "voiceprint.npy"
        self.threshold = float(threshold)
        self.min_seconds = float(min_seconds)     # по-кратко („да“, „спри“) не може да се прецени → пуска се
        self.threads = int(threads)
        self.enabled = True
        self._embedder = embedder                 # тестовете подават свой (без модел)
        self._session = None
        self._owner: np.ndarray | None = None
        self._loaded = False
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self._jobs: dict = {}

    # ---- състояние
    @property
    def available(self) -> bool:
        return self._embedder is not None or self.model.exists()

    @property
    def enrolled(self) -> bool:
        return self.owner() is not None

    @property
    def active(self) -> bool:
        return self.enabled and self.available and self.enrolled

    def owner(self) -> np.ndarray | None:
        if not self._loaded:
            self._loaded = True
            try:
                if self.store.exists():
                    v = np.load(self.store, allow_pickle=False)
                    self._owner = _unit(v) if v.ndim == 1 and v.size >= 16 and np.isfinite(v).all() else None
            except Exception:
                log.exception("отпечатъкът на гласа не се чете")
                self._owner = None
        return self._owner

    # ---- отпечатък
    def embed(self, audio) -> np.ndarray:
        """Отпечатък на гласа в звука (само от частите с глас), с дължина 1."""
        speech = voiced(audio)
        if self._embedder is not None:
            return _unit(self._embedder(speech))
        feats = fbank(speech)
        if len(feats) < 20:
            raise ValueError("твърде кратък звук")
        with self._lock:
            if self._session is None:
                import onnxruntime as ort
                opt = ort.SessionOptions()
                opt.intra_op_num_threads = self.threads
                opt.inter_op_num_threads = 1
                self._session = ort.InferenceSession(str(self.model), opt, providers=["CPUExecutionProvider"])
            name = self._session.get_inputs()[0].name
            out = self._session.run(None, {name: feats[None]})[0]
        return _unit(out[0])

    def warm(self) -> None:
        """Зарежда модела предварително (на заден план), за да не чака първата проверка."""
        if self.active and self._embedder is None:
            try:
                self.embed(np.sin(np.arange(SR) * 0.05).astype(np.float32) * 0.3)
            except Exception:
                log.exception("моделът за глас не се зареди")

    def enroll(self, clips: list) -> float:
        """Запомня гласа от няколко изречения. Връща колко си приличат помежду си (0–1; ниско = лош запис)."""
        embs = [self.embed(c) for c in clips]
        if not embs:
            raise ValueError("няма записи")
        mean = _unit(np.mean(embs, axis=0))
        same = [float(a @ b) for i, a in enumerate(embs) for b in embs[i + 1:]]
        self.store.parent.mkdir(parents=True, exist_ok=True)
        np.save(self.store, mean)
        self._owner, self._loaded = mean, True
        return min(same) if same else 1.0

    def forget(self) -> bool:
        had = self.store.exists()
        try:
            self.store.unlink(missing_ok=True)
        except OSError:
            log.exception("отпечатъкът не се изтри")
        self._owner, self._loaded = None, True
        return had

    # ---- проверка
    def score(self, audio) -> float | None:
        """Прилика със запомнения глас (-1…1). None = не може да се прецени (кратко, няма отпечатък)."""
        own = self.owner()
        if own is None or speech_seconds(audio) < self.min_seconds:
            return None
        emb = self.embed(audio)
        return float(emb @ own) if emb.shape == own.shape else None

    def is_owner(self, audio) -> bool:
        return self.check(None, audio)[0]

    def start(self, key, audio) -> Future | None:
        """Започва проверката на заден план (докато върви преписът), за да не бави командата."""
        if not self.active:
            return None
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pixie-voiceid")
            fut = self._pool.submit(self.score, audio)
            if key is not None:
                self._jobs[key] = fut
                for old in list(self._jobs)[:-12]:
                    self._jobs.pop(old, None)
        return fut

    def check(self, key, audio=None, timeout: float = 2.0) -> tuple[bool, float | None]:
        """(твоят глас ли е, прилика). При съмнение, грешка или липсващ модел – пуска (True)."""
        if not self.active:
            return True, None
        fut = self._jobs.get(key) if key is not None else None
        if fut is None and audio is not None:
            fut = self.start(key, audio)
        if fut is None:
            return True, None
        try:
            s = fut.result(timeout)
        except Exception:
            log.exception("проверката на гласа се провали – пускам фразата")
            return True, None
        return (s is None or s >= self.threshold), s

    def shutdown(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
