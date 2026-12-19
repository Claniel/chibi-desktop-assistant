"""Друг глас за Пикси: bgmtts2 („Глас БГ“, MIT) – същото семейство като bgmtts3, но звукът излиза НА ПАРЧЕТА:
първите 0,3 s говор са готови за няколко десетки милисекунди, независимо колко е дълго изречението.
Само numpy + onnxruntime (процесор). Моделът е в models/voices/bgmtts2, пакетът – в models/voices/bgmtts2/pkg."""
from __future__ import annotations

import re
import sys
import threading
from pathlib import Path
from typing import Iterator

import numpy as np

MODELS = Path(__file__).resolve().parents[1] / "models"
RATE = 24000
HOP = 600                    # отчета на кадър (25 ms)

# ---- омекотяващ еквалайзер: плавно сваляне на високите + леко затопляне (кривата е описана в REPORT.md)
SOFT_HS_DB, SOFT_HS_HZ, SOFT_HS_SLOPE = -6.0, 4200.0, 3.0
SOFT_WARM_DB, SOFT_WARM_HZ, SOFT_WARM_OCT = 1.5, 260.0, 0.9


def soften_curve_db(freqs: np.ndarray, amount: float = 1.0) -> np.ndarray:
    """Усилване в dB по честота: amount = 0 – без промяна, 1 – пълната крива."""
    lf = np.log2(np.maximum(np.asarray(freqs, dtype=np.float64), 1.0))
    shelf = SOFT_HS_DB / (1.0 + np.exp(-(lf - np.log2(SOFT_HS_HZ)) * SOFT_HS_SLOPE))
    bell = SOFT_WARM_DB * np.exp(-0.5 * ((lf - np.log2(SOFT_WARM_HZ)) / SOFT_WARM_OCT) ** 2)
    return amount * (shelf + bell)


def soften_fir(rate: int, amount: float, taps: int = 512) -> np.ndarray:
    """Същата крива като къс филтър с минимална фаза (без закъснение) – за звук на парчета."""
    n = 4096
    mag_db = soften_curve_db(np.fft.rfftfreq(n, 1.0 / rate), amount)
    log_mag = mag_db * (np.log(10.0) / 20.0)
    cep = np.fft.irfft(log_mag, n)                       # реален кепстър на амплитудата
    fold = np.zeros(n)
    fold[0] = cep[0]
    fold[1: n // 2] = 2.0 * cep[1: n // 2]
    fold[n // 2] = cep[n // 2]
    h = np.fft.irfft(np.exp(np.fft.rfft(fold)), n)[:taps]
    h[taps - 32:] *= np.hanning(64)[32:]                 # мек край
    return h.astype(np.float64)


class _Fir:
    """Филтър за поток: помни опашката между парчетата (точна конволюция, през FFT)."""

    def __init__(self, h: np.ndarray):
        self.h = h
        self.tail = np.zeros(len(h) - 1)

    def push(self, x: np.ndarray) -> np.ndarray:
        if len(x) == 0:
            return x
        n = len(x) + len(self.h) - 1
        size = 1 << int(np.ceil(np.log2(n)))
        y = np.fft.irfft(np.fft.rfft(x.astype(np.float64), size) * np.fft.rfft(self.h, size), size)[:n]
        y[: len(self.tail)] += self.tail
        self.tail = y[len(x):].copy()
        return y[: len(x)].astype(np.float32)


class Bgmtts2Engine:
    """bgmtts2 с поточен звук. synth(text) -> (звук, 24000), както другите двигатели;
    stream(text) дава същия звук на парчета (първото – ~0,3 s говор), за най-бърз първи звук.

    voice: woman1 | woman2 | woman3 | man1 | man2; speed: 1.0 = нормално; melody: над 1 = по-жива интонация;
    pitch: полутонове нагоре/надолу; soft: 0..1,5 омекотяване; de_ess_db: по-меки с/ш/ц/ч (0 = изключено)."""

    VOICES = {"woman1": 0, "man1": 1, "woman2": 2, "man2": 3, "woman3": 4}
    _END_PAUSE = {".": 0.65, "?": 0.8, "!": 0.8, "…": 1.05}

    def __init__(self, voice: str = "woman2", speed: float = 1.0, melody: float = 1.0, pitch: float = 0.0,
                 small: bool = False, threads: int = 4, soft: float = 0.0, de_ess_db: float = 6.0,
                 first: int = 12, end_pause: float | None = None, model_dir: str | Path | None = None):
        self.voice = voice if voice in self.VOICES else "woman2"
        self.speed = speed
        self.melody = melody
        self.pitch = pitch
        self.small = small
        self.threads = threads
        self.soft = soft
        self.de_ess_db = de_ess_db
        self.first = first                 # кадри (по 25 ms) в първото парче
        self.end_pause = end_pause         # секунди тишина след изречението (None = според знака накрая)
        self.dir = Path(model_dir) if model_dir else MODELS / "voices" / "bgmtts2"
        self._tts = None
        self._parts = None
        self._lock = threading.Lock()
        self._fir_cache: tuple[float, np.ndarray] | None = None

    # ------------------------------------------------------------------ зареждане
    def _load(self) -> None:
        with self._lock:
            if self._tts is not None:
                return
            try:
                import bgmtts2  # noqa: F401
            except ImportError:
                pkg = str(self.dir / "pkg")
                if pkg not in sys.path:
                    sys.path.insert(0, pkg)
            import onnxruntime as ort
            from bgmtts2 import TTS
            from bgmtts2.stream import _Parts
            tts = TTS(model_dir=str(self.dir), small=self.small, threads=self.threads)
            so = ort.SessionOptions()      # в пакета поточните половини се зареждат без ограничение на нишките
            so.intra_op_num_threads = self.threads
            self._parts = _Parts(self.dir, so, small=self.small)
            self._tts = tts

    def _fir(self) -> np.ndarray | None:
        if not self.soft:
            return None
        if self._fir_cache is None or self._fir_cache[0] != self.soft:
            self._fir_cache = (self.soft, soften_fir(RATE, self.soft))
        return self._fir_cache[1]

    # ------------------------------------------------------------------ звук
    def _sentences(self, text: str) -> list[str]:
        from bgmtts2.frontend.normalize import alone_text
        from bgmtts2.tts import _sentences
        s = alone_text(text) or text
        return _sentences(self._tts._marked(s.strip()))

    def _sentence(self, s: str, last: bool) -> Iterator[np.ndarray]:
        from bgmtts2.stream import _chunks, _phase_table, prepare, span
        from bgmtts2.tts import GAIN, de_ess
        tts, parts = self._tts, self._parts
        vi = self.VOICES[self.voice]
        speed = max(0.6, min(1.8, self.speed))
        asr, f0, n, T = prepare(tts, s, speed, vi, parts)
        if self.melody != 1.0 or self.pitch:
            f = f0.reshape(-1)
            v = f > 50
            if v.sum() > 5:
                l0 = np.log(f[v])
                f[v] = np.exp(l0.mean() + self.melody * (l0 - l0.mean()) + self.pitch * np.log(2.0) / 12.0)
        st, en = span(n, T, True)
        S, E = st // HOP, -(-en // HOP)
        phase = _phase_table(f0.reshape(-1)).astype(np.float32)
        v = np.array([vi], np.int64)
        ctx, xfade_ms, max_chunk = 6, 20.0, 96
        h = min(int(round(xfade_ms * RATE / 1000)) // 2, ctx * HOP, self.first * HOP // 2)
        xf = 2 * h
        fade = (0.5 - 0.5 * np.cos(np.pi * (np.arange(xf) + 0.5) / xf)).astype(np.float32) if xf else None
        fir = self._fir()
        filt = _Fir(fir) if fir is not None else None
        tail = None
        ch = _chunks(S, E, self.first, max_chunk)
        for i, (a, b) in enumerate(ch):
            is_last = i == len(ch) - 1
            wa, wb = max(0, a - ctx), min(T, b + ctx)
            y = parts.gen.run(["wav"], {"asr": asr[:, :, wa:wb], "f0": f0[:, 2 * wa:2 * wb], "n": n[:, 2 * wa:2 * wb],
                                        "voice": v, "phase": phase[2 * wa][None]})[0].reshape(-1)
            g0 = wa * HOP
            lo = st if i == 0 else a * HOP - h
            hi = en if is_last else min(b * HOP + h, wb * HOP)
            if self.de_ess_db > 0:
                y = de_ess(y, self.de_ess_db)
            seg = y[lo - g0:hi - g0].astype(np.float32) * GAIN[vi]
            if tail is not None and xf:
                seg[:xf] = tail * fade[::-1] + seg[:xf] * fade
            if is_last:
                out = seg
            else:
                out = seg[:-xf] if xf else seg
                tail = seg[-xf:] if xf else None
            if filt is not None:
                out = filt.push(out)
            yield np.clip(out, -0.99, 0.99).astype(np.float32)
        if filt is not None:                                   # опашката на филтъра (няколко милисекунди)
            yield np.clip(filt.tail[:256], -0.99, 0.99).astype(np.float32)
        mark = re.sub(r"[\"»“”'\s]+$", "", s)[-1:]
        sec = self._END_PAUSE.get(mark, 0.65) if (self.end_pause is None or not last) else max(0.0, self.end_pause)
        if sec > 0:
            yield np.zeros(int(round(sec * RATE / speed)), np.float32)

    def stream(self, text: str) -> Iterator[np.ndarray]:
        """Звукът на парчета (float32, 24 kHz), всяко веднага щом е готово."""
        if self._tts is None:
            self._load()
        sents = self._sentences(text)
        for k, s in enumerate(sents):
            yield from self._sentence(s, k == len(sents) - 1)

    def synth(self, text: str) -> tuple[np.ndarray, int]:
        parts = list(self.stream(text))
        audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        return audio.astype(np.float32), RATE
