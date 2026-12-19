"""Говор → текст с faster-whisper. Два модела:
  бърз (small) – слуша всяка фраза само за да чуе името;
  точен (large-v3-turbo) – превежда самата команда.
Моделите се зареждат при първа нужда и се освобождават след дълга тишина.

SttWorker е отделна нишка за преписи по време на говора (частични и при пауза): чака най-много една
заявка и новата измества старата, така че слушането никога не чака Whisper."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import numpy as np

from .config import MODELS

log = logging.getLogger("pixie.stt")


def _cuda_dlls() -> bool:
    """cuBLAS от пакета nvidia-cublas-cu12 (Windows не го намира сам)."""
    import os
    import sys
    base = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    ok = False
    for sub in ("cublas", "cudnn", "cuda_runtime"):
        d = base / sub / "bin"
        if d.is_dir():
            try:
                os.add_dll_directory(str(d))
            except (OSError, AttributeError):
                pass
            os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
            ok = ok or sub == "cublas"
    return ok


def pick_device(want: str = "auto") -> str:
    if want in ("cpu", "cuda"):
        if want == "cuda":
            _cuda_dlls()
        return want
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0 and _cuda_dlls():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def voice_check(audio: np.ndarray, rate: int = 16000) -> tuple[bool, float, str]:
    """Има ли истински глас във фразата? (float32 -1..1)
    Връща (да/не, колко да се усили, причина). Тишина, съскане и щракания не минават."""
    if audio.size < rate // 4:
        return False, 1.0, "твърде кратко"
    peak = float(np.abs(audio).max())
    if peak < 0.004:                      # под −48 dBFS – микрофонът е спрян или много далеч
        return False, 1.0, f"тишина (пик {peak:.4f})"
    n = rate // 50                         # 20 ms
    frames = audio[: len(audio) // n * n].reshape(-1, n)
    rms = np.sqrt(np.mean(frames ** 2, axis=1)) + 1e-9
    floor = float(np.percentile(rms, 15))
    loud = float(np.percentile(rms, 90))
    snr_db = 20 * np.log10(loud / floor)
    if snr_db < 9:                         # няма изпъкващ глас над шума
        return False, 1.0, f"шум (SNR {snr_db:.1f} dB)"
    # гласът е в 100–1000 Hz; съскането и щраканията – високо
    spec = np.abs(np.fft.rfft(audio * np.hanning(len(audio))))
    freqs = np.fft.rfftfreq(len(audio), 1 / rate)
    band = spec[(freqs >= 80) & (freqs <= 1000)].sum()
    total = spec[freqs >= 80].sum() + 1e-9
    if band / total < 0.22:
        return False, 1.0, f"не прилича на глас ({band / total:.2f})"
    gain = float(min(25.0, max(1.0, 0.5 / peak)))
    return True, gain, "ok"


class Whisper:
    def __init__(self, name: str, device: str = "auto", threads: int = 4, language: str = "bg",
                 prompt: str | None = None):
        self.name = name
        self.device = pick_device(device)
        self.threads = threads
        self.language = language
        self.prompt = prompt                # БЕЗ подсказка: с нея Whisper я „преписва“ при тишина
        self._model = None
        self._lock = threading.Lock()
        self.last_used = 0.0
        self.load_seconds = 0.0
        self.last_seconds = 0.0             # колко отне последният препис
        self.last_reason = ""

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def _load(self):
        from faster_whisper import WhisperModel
        t = time.monotonic()
        compute = "int8" if self.device == "cpu" else "int8_float16"
        self._model = WhisperModel(self.name, device=self.device, compute_type=compute,
                                   cpu_threads=self.threads, download_root=str(MODELS / "whisper"))
        self.load_seconds = time.monotonic() - t
        log.info("whisper %s зареден за %.1f s", self.name, self.load_seconds)

    def warm(self) -> None:
        """Зарежда модела предварително и го „загрява“ с половин секунда тишина, за да не се чака
        точно когато трябва (вика се на заден план – при пускане и щом започне фраза)."""
        with self._lock:
            if self._model is not None:
                return
            self._load()
            self.last_used = time.monotonic()
            try:
                segments, _info = self._model.transcribe(
                    np.zeros(8000, dtype=np.float32), language=self.language, beam_size=1, vad_filter=False,
                    condition_on_previous_text=False, without_timestamps=True, temperature=0.0)
                for _seg in segments:
                    pass
            except Exception:
                log.exception("загряване на whisper")

    def transcribe(self, audio: np.ndarray, beam: int = 1, language: str | None = None,
                   check: bool = True) -> str:
        """audio: int16 или float32, 16 kHz, моно. Връща "" ако няма сигурен говор."""
        if audio.dtype == np.int16:
            audio = audio.astype(np.float32) / 32768.0
        if check:
            ok, gain, why = voice_check(audio)
            if not ok:
                self.last_reason = why
                log.info("пропусната фраза: %s", why)
                return ""
            audio = np.clip(audio * gain, -1.0, 1.0)
        with self._lock:
            if self._model is None:
                self._load()
            started = self.last_used = time.monotonic()
            segments, _info = self._model.transcribe(
                audio, language=language or self.language, beam_size=beam, vad_filter=False,
                condition_on_previous_text=False, initial_prompt=self.prompt, without_timestamps=True,
                temperature=0.0)
            kept = []
            for seg in segments:
                # Whisper сам казва колко е сигурен; несигурното е най-често „измислено“
                if seg.no_speech_prob > 0.6 and seg.avg_logprob < -0.5:
                    continue
                if seg.avg_logprob < -1.2 or seg.compression_ratio > 2.6:
                    continue
                kept.append(seg.text.strip())
            text = " ".join(kept).strip()
            self.last_seconds = time.monotonic() - started
        out = _clean(text)
        self.last_reason = "ok" if out else "несигурно"
        return out

    def unload_if_idle(self, idle_s: float) -> bool:
        with self._lock:
            if self._model is not None and time.monotonic() - self.last_used > idle_s:
                self._model = None
                log.info("whisper %s освободен", self.name)
                return True
        return False


_HALLUCINATIONS = (
    "абонирайте се", "благодаря за гледането", "субтитри", "thanks for watching", "subscribe",
    "продължение следва", "редактор на субтитрите", "благодаря ви за вниманието", "до нови срещи",
)


def _clean(text: str) -> str:
    t = text.strip()
    low = t.lower()
    if any(h in low for h in _HALLUCINATIONS) and len(low) < 60:
        return ""
    if len(t) <= 1:
        return ""
    return t


class SttWorker:
    """Отделна нишка само за преписи (pixie-stt), за да не чака слушането, докато Whisper работи.

    Чака най-много една заявка: новата измества старата („последната печели“), така че остарял частичен
    препис не се прави никога. Изместената заявка получава отговор None. sync=True изпълнява на място (тестове)."""

    def __init__(self, stt, sync: bool = False, name: str = "pixie-stt"):
        self.stt = stt
        self.sync = sync
        self.name = name
        self._cv = threading.Condition()
        self._pending: tuple | None = None
        self._busy = False
        self._closed = False
        self._thread: threading.Thread | None = None
        self.done = 0               # направени преписи
        self.replaced = 0           # изместени, преди да започнат
        self.last_seconds = 0.0

    def submit(self, audio: np.ndarray, callback, beam: int = 1, tag=None) -> bool:
        """callback(text | None, tag, seconds) – вика се от нишката за преписи (None = изместена или грешка)."""
        job = (audio, callback, beam, tag)
        if self.sync:
            if self._closed:
                return False
            self._do(job)
            return True
        with self._cv:
            if self._closed:
                return False
            old, self._pending = self._pending, job
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
                self._thread.start()
            self._cv.notify_all()
        if old is not None:
            self.replaced += 1
            self._answer(old, None, 0.0)
        return True

    def _answer(self, job: tuple, text: str | None, seconds: float) -> None:
        try:
            job[1](text, job[3], seconds)
        except Exception:
            log.exception("отговор от преписа")

    def _do(self, job: tuple) -> None:
        t = time.monotonic()
        try:
            text = self.stt.transcribe(job[0], beam=job[2])
        except Exception:
            log.exception("препис")
            text = None
        self.last_seconds = time.monotonic() - t
        self.done += 1
        self._answer(job, text, self.last_seconds)

    def _run(self) -> None:
        while True:
            with self._cv:
                while self._pending is None and not self._closed:
                    self._cv.wait()
                if self._closed:
                    return
                job, self._pending = self._pending, None
                self._busy = True
            try:
                self._do(job)
            finally:
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()

    @property
    def idle(self) -> bool:
        with self._cv:
            return self._pending is None and not self._busy

    def join(self, timeout: float = 10.0) -> bool:
        """Чака да няма нищо за преписване (тестове, бенч)."""
        end = time.monotonic() + timeout
        with self._cv:
            while self._pending is not None or self._busy:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._cv:
            self._closed = True
            self._pending = None
            self._cv.notify_all()
            th = self._thread
        if th is not None and th is not threading.current_thread():
            th.join(timeout)
