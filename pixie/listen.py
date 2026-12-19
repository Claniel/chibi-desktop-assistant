"""Микрофон → откриване на говор (webrtcvad) → готови фрази (numpy int16, 16 kHz).

Работи в отделна нишка и харчи ~1% процесор: само сравнява 30 ms парчета звук.
Микрофонът се отваря през WASAPI (ниско закъснение, парчета по ~10 ms); ако не стане – по стария път (MME).
Докато говориш, Segmenter съобщава какво става (начало, пауза, продължение…), за да може асистентът да
преписва още по време на говора и да действа, преди да е изтекла тишината в края на фразата.
Докато Пикси говори, ушите са „затворени“ само ако прекъсването с глас е изключено."""

from __future__ import annotations

import collections
import inspect
import logging
import queue
import threading
import time
from typing import Callable

import numpy as np

log = logging.getLogger("pixie.listen")

RATE = 16000
FRAME_MS = 30
FRAME = RATE * FRAME_MS // 1000  # 480 проби


class Segmenter:
    """Събира 30 ms кадри във фрази. Чиста логика – тества се без микрофон.

    push() връща готовата фраза, когато свърши. Освен това on_event(вид, self) съобщава на момента:
      start   – започна фраза
      partial – мина още малко говор (моментът за частичен препис)
      pause   – pause_ms тишина след говор (моментът да се препише „всичко дотук“)
      tick    – всеки следващ тих кадър, докато паузата трае
      resume  – човекът продължи да говори след обявена пауза
      end     – фразата свърши (push я връща)
      drop    – фразата е изхвърлена (твърде кратка или ушите са затворени)
      cut     – фразата е отрязана по заявка: вече е изпълнена, следващото казано е нова фраза
    Събитията идват от нишката, която вика push(). От други нишки са позволени само cut() и set_end()."""

    def __init__(self, is_speech: Callable[[bytes], bool], start_frames: int = 4, window: int = 6,
                 end_silence_ms: int = 650, pre_roll_ms: int = 300, max_ms: int = 15000,
                 min_ms: int | Callable[[], int] = 350, early_ms: int = 300,
                 on_early: Callable[[np.ndarray, int], None] | None = None,
                 on_event: Callable[[str, "Segmenter"], None] | None = None, pause_ms: int = 90,
                 partial_ms: int = 250, partial_first_ms: int = 450,
                 clock: Callable[[], float] = time.monotonic, quiet_db: float = 0.0):
        self.is_speech = is_speech
        # „тих остатък“: кадър, много по-тих от най-силното във фразата (под quiet_db), вече се брои за тишина,
        # дори детекторът още да го смята за говор → паузата се усеща с ~50–90 ms по-рано. 0 = изключено
        self.quiet = 10 ** (quiet_db / 20.0) if quiet_db < 0 else 0.0
        self.peak = 0.0
        # „ранна“ фраза (стар начин): след early_ms тишина подаваме казаното досега на on_early
        self.early_frames = max(1, early_ms // FRAME_MS)
        self.on_early = on_early
        self.on_event = on_event
        self.clock = clock
        self.early_sent = False
        self.seg_id = 0
        self.last_id = 0
        self.start_frames = start_frames
        self.window = collections.deque(maxlen=window)
        self.end_default = max(1, end_silence_ms // FRAME_MS)
        self.end_frames = self.end_default      # за текущата фраза (set_end го сменя, докато се говори)
        self.pre = collections.deque(maxlen=max(1, pre_roll_ms // FRAME_MS))
        self.max_frames = max_ms // FRAME_MS
        self.min_ms = min_ms                    # число или функция (по-ниско, докато чака отговор)
        self.pause_frames = max(1, pause_ms // FRAME_MS)
        self.partial_frames = max(1, partial_ms // FRAME_MS)
        self.partial_first = max(1, partial_first_ms // FRAME_MS)
        self.active = False
        self.buf: list[bytes] = []
        self.flags: list[bool] = []             # има ли говор във всеки кадър от buf
        self.silence = 0
        self.voiced = 0
        self.paused = False                     # паузата е обявена (събитие pause)
        self.partials = True                    # да идват ли събития partial за тази фраза
        self.t_start = 0.0
        self.t_voice = 0.0                      # кога е бил последният кадър с говор
        self.ready: collections.deque = collections.deque()   # готови фрази, които push още не е върнал
        self._mark = 0
        self._had_partial = False
        self._cut_req: tuple[int, int] | None = None
        self._end_req: tuple[int, int] | None = None

    # ---------------- за потребителя на събитията

    @property
    def min_frames(self) -> int:
        ms = self.min_ms() if callable(self.min_ms) else self.min_ms
        return max(1, int(ms) // FRAME_MS)

    @property
    def silence_ms(self) -> int:
        return self.silence * FRAME_MS

    def audio(self) -> np.ndarray:
        """Всичко казано досега в текущата фраза (копие)."""
        return np.frombuffer(b"".join(self.buf), dtype=np.int16).copy()

    def cut(self, seg_id: int, frames: int) -> None:
        """Заявка от друга нишка: отрежи фраза seg_id след първите frames кадъра (изпълнена е вече)."""
        self._cut_req = (seg_id, int(frames))

    def set_end(self, seg_id: int, ms: int) -> None:
        """Заявка от друга нишка: колко тишина слага край на фраза seg_id (по-малко, ако казаното е завършено)."""
        self._end_req = (seg_id, max(1, int(ms) // FRAME_MS))

    def pop_ready(self) -> np.ndarray | None:
        """Още една готова фраза, ако има (случва се рядко – след рязане на фраза). Нагласява last_id."""
        if not self.ready:
            return None
        audio, self.last_id = self.ready.popleft()
        return audio

    def reset(self) -> None:
        if self.active:
            self.last_id = self.seg_id
            self._emit("drop")
        self._clear()

    # ---------------- вътрешно

    def _emit(self, kind: str) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(kind, self)
        except Exception:
            log.exception("събитие %s", kind)

    def _clear(self) -> None:
        self.active = False
        self.early_sent = False
        self.paused = False
        self.buf = []
        self.flags = []
        self.window.clear()
        self.pre.clear()
        self.silence = 0
        self.voiced = 0
        self.peak = 0.0

    def _start(self, now: float) -> None:
        self.active = True
        self.seg_id += 1
        self.early_sent = False
        self.paused = False
        self.partials = True
        self.buf = [f for f, _s in self.pre]
        self.flags = [s for _f, s in self.pre]
        self.silence = 0
        self.voiced = sum(self.window)
        self.end_frames = self.end_default
        self.t_start = self.t_voice = now
        self._mark = len(self.buf)
        self._had_partial = False
        self._end_req = None
        self._emit("start")

    def _cut(self, upto: int, now: float) -> None:
        """Отрязва фразата дотук. Каквото е казано след това, не се губи: кадрите след мястото на рязане
        минават отново и започват нова фраза."""
        upto = max(0, min(int(upto), len(self.buf)))
        tail = list(zip(self.buf[upto:], self.flags[upto:]))
        self.last_id = self.seg_id
        self._emit("cut")
        self._clear()
        for f, s in tail:
            self._push(f, s, now)

    def _finish(self) -> None:
        frames, voiced, sid = self.buf, self.voiced, self.seg_id
        ok = voiced >= self.min_frames
        self._emit("end" if ok else "drop")
        self.last_id = sid
        self._clear()
        if ok:
            self.ready.append((np.frombuffer(b"".join(frames), dtype=np.int16).copy(), sid))

    def push(self, frame: bytes, now: float | None = None) -> np.ndarray | None:
        """Подава един кадър (30 ms). Връща готовата фраза, когато свърши; иначе None."""
        speech = bool(self.is_speech(frame))
        if self.quiet:
            if speech:
                lv = level(frame)
                if lv < self.peak * self.quiet:
                    speech = False              # затихващият край на думата: за паузата това вече е тишина
                else:
                    self.peak = max(lv, self.peak * 0.998)
            elif not self.active:
                self.peak *= 0.9                # извън фраза силата се забравя бързо (щракване не вдига летвата)
        self._push(frame, speech, self.clock() if now is None else now)
        return self.pop_ready()

    def _push(self, frame: bytes, speech: bool, now: float) -> None:
        if self.active:
            cut = self._cut_req
            if cut is not None:
                self._cut_req = None
                if cut[0] == self.seg_id:
                    self._cut(cut[1], now)      # кадърът по-долу вече е извън отрязаната фраза
        if not self.active:
            self.pre.append((frame, speech))
            self.window.append(speech)
            if sum(self.window) >= self.start_frames:
                self._start(now)
            return
        self.buf.append(frame)
        self.flags.append(speech)
        if speech:
            resumed = self.paused
            self.silence = 0
            self.voiced += 1
            self.paused = False
            self.early_sent = False             # продължи да говори → следващата пауза пак е „ранна“
            self.t_voice = now
            if resumed:
                self._emit("resume")
            n = len(self.buf)
            if self.partials and n - self._mark >= (self.partial_frames if self._had_partial else self.partial_first):
                self._mark = n
                self._had_partial = True
                self._emit("partial")
        else:
            self.silence += 1
            if self.silence == self.pause_frames:
                self.paused = True
                self._emit("pause")
            elif self.silence > self.pause_frames:
                self._emit("tick")
        if (self.on_early is not None and not self.early_sent and self.silence == self.early_frames
                and self.voiced >= self.min_frames and self.early_frames < self.end_frames):
            self.early_sent = True
            self.on_early(self.audio(), self.seg_id)
        req = self._end_req
        if req is not None and req[0] == self.seg_id:
            self.end_frames = req[1]
        if self.silence >= self.end_frames or len(self.buf) >= self.max_frames:
            self._finish()


def level(frame: bytes) -> float:
    a = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a)) / 32768.0) if a.size else 0.0


class Resampler:
    """Прави от int16 звук с друга честота (и 1–2 канала) 16 kHz моно. Резервният път, когато WASAPI не иска
    сам да преобразува. Работи поточно: помни края на предишното парче, за да няма щракане на границите."""

    def __init__(self, rate: int, channels: int = 1, taps: int = 48):
        self.rate = int(rate)
        self.channels = max(1, int(channels))
        self.step = self.rate / RATE
        fc = 0.47 * min(1.0, RATE / self.rate)           # срез малко под новата половин честота
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(taps)
        self.h = (h / h.sum()).astype(np.float32)
        self.hist = np.zeros(taps - 1, dtype=np.float32)  # краят на предишното парче (за филтъра)
        self.prev = 0.0                                   # последната филтрирана проба от предишното парче
        self.pos = 0.0                                    # къде (в пробите на това парче) е следващата изходна

    def __call__(self, data: bytes) -> bytes:
        x = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        if self.channels > 1:
            x = x[: len(x) // self.channels * self.channels].reshape(-1, self.channels).mean(axis=1)
        if x.size == 0:
            return b""
        if self.rate == RATE:
            return x.astype(np.int16).tobytes()
        ext = np.concatenate([self.hist, x])
        y = np.convolve(ext, self.h, mode="valid")        # толкова проби, колкото са в x
        self.hist = ext[-(len(self.h) - 1):]
        count = int(np.floor((len(y) - 1 - self.pos) / self.step)) + 1 if self.pos <= len(y) - 1 else 0
        if count > 0:
            p = self.pos + self.step * np.arange(count)
            out = np.interp(p, np.arange(-1, len(y)), np.concatenate([[self.prev], y]))
        else:
            out = np.zeros(0, dtype=np.float32)
        self.pos = self.pos + self.step * count - len(y)  # спрямо началото на следващото парче (≥ −1)
        self.prev = float(y[-1])
        return np.clip(np.rint(out), -32768, 32767).astype(np.int16).tobytes()


def find_input(sd, device, api: str = "wasapi") -> int | None:
    """Номерът на същия микрофон в друг звуков интерфейс на Windows (напр. WASAPI).
    device: None = микрофонът по подразбиране; число = номер на устройство; текст = част от името."""
    try:
        apis = sd.query_hostapis()
        devs = sd.query_devices()
    except Exception:
        return None
    want = next((i for i, a in enumerate(apis) if api.lower() in str(a.get("name", "")).lower()), None)
    if want is None:
        return None
    if device is None:
        idx = apis[want].get("default_input_device", -1)
        return int(idx) if idx is not None and idx >= 0 else None
    if isinstance(device, int):
        if not 0 <= device < len(devs):
            return None
        if devs[device]["hostapi"] == want:
            return device
        name = str(devs[device]["name"])
    else:
        name = str(device)
    key = name.lower().strip()
    if not key:
        return None
    for i, d in enumerate(devs):                          # MME реже имената до 31 знака → сравняваме по началото
        if d["hostapi"] != want or d.get("max_input_channels", 0) <= 0:
            continue
        dn = str(d["name"]).lower()
        if dn.startswith(key) or key.startswith(dn) or key in dn:
            return i
    return None


class Listener:
    """Пуска микрофона и вика on_phrase(audio, seg_id) за всяка изречена фраза.
    on_event(вид, segmenter) – какво става, докато още се говори (виж Segmenter)."""

    def __init__(self, on_phrase: Callable[..., None], device=None, vad_level: int = 2,
                 on_level: Callable[[float], None] | None = None,
                 on_early: Callable[[np.ndarray, int], None] | None = None,
                 on_event: Callable[[str, Segmenter], None] | None = None, api: str = "wasapi",
                 is_speech: Callable[[bytes], bool] | None = None, **seg):
        if is_speech is None:
            import webrtcvad
            self.vad = webrtcvad.Vad(int(max(0, min(3, vad_level))))
            is_speech = self._vad_speech
        self.on_phrase = on_phrase
        self.on_level = on_level
        self.device = device
        self.api = (api or "wasapi").lower()
        self.seg = Segmenter(is_speech, on_early=on_early, on_event=on_event, **seg)
        self.q: queue.Queue = queue.Queue(maxsize=600)
        self.deaf_until = 0.0          # докато Пикси говори (само ако прекъсването с глас е изключено)
        self.enabled = True
        self.error = ""
        self.dropped = 0               # парчета, изпуснати при препълнена опашка
        self.capture: dict = {}        # през какво е отворен микрофонът (за дневника и измерванията)
        self.input_latency = 0.0       # закъснение на звуковата карта (s) – вади се от времето на парчетата
        self.stats = {"callbacks": 0, "frames": 0, "age": 0.0, "age_max": 0.0}
        self._conv: Resampler | None = None
        self._pending = b""
        self._last_level = 0.0
        self._stream = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        try:
            params = [p for p in inspect.signature(on_phrase).parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)]
            self._two = len(params) >= 2 or any(p.kind == p.VAR_POSITIONAL for p in params)
        except (TypeError, ValueError):
            self._two = True

    def _vad_speech(self, frame: bytes) -> bool:
        return self.vad.is_speech(frame, RATE)

    # ---------------- затваряне на ушите (стар режим, без прекъсване с глас)

    def deafen(self, seconds: float) -> None:
        # предпазител: никога повече от минута наведнъж (ако „спрях да говоря“ се изгуби)
        self.deaf_until = max(self.deaf_until, time.monotonic() + min(seconds, 60.0))

    def undeafen_after(self, seconds: float = 0.35) -> None:
        self.deaf_until = time.monotonic() + seconds

    # ---------------- заявки от асистента (друга нишка)

    def cut(self, seg_id: int, frames: int) -> None:
        self.seg.cut(seg_id, frames)

    def set_end_ms(self, seg_id: int, ms: int) -> None:
        self.seg.set_end(seg_id, ms)

    # ---------------- вход

    def _callback(self, indata, frames, t, status) -> None:  # нишка на звуковата карта – само копира
        data = bytes(indata)
        conv = self._conv
        if conv is not None:
            data = conv(data)
        st = self.stats
        st["callbacks"] += 1
        st["frames"] += frames
        try:
            age = float(t.currentTime - t.inputBufferAdcTime)
            if 0.0 <= age < 2.0:
                st["age"] += age
                if age > st["age_max"]:
                    st["age_max"] = age
        except Exception:
            pass
        self.feed(data, time.monotonic() - self.input_latency)

    def feed(self, data: bytes, t: float | None = None) -> None:
        """Звук 16 kHz, моно, int16 – парче с каквато и да е дължина. Същият път, по който минава и звукът от
        микрофона, затова тестовете и измерванията подават оттук. t = кога е записан краят на парчето."""
        try:
            self.q.put_nowait((time.monotonic() if t is None else t, data))
        except queue.Full:
            self.dropped += 1

    def process(self, data: bytes, t: float | None = None) -> None:
        """Реже на 30 ms кадри и ги подава на Segmenter. Вика се от нишката pixie-listen (или направо от тест)."""
        t = time.monotonic() if t is None else t
        self._pending += data
        while len(self._pending) >= FRAME * 2:
            frame, self._pending = self._pending[:FRAME * 2], self._pending[FRAME * 2:]
            if not self.enabled or time.monotonic() < self.deaf_until:
                if self.seg.active or self.seg.window:
                    self.seg.reset()
                continue
            when = t - len(self._pending) / 2 / RATE      # кога е записан краят на този кадър
            if self.on_level and when - self._last_level > 0.1:
                self._last_level = when
                self.on_level(level(frame))
            phrase = self.seg.push(frame, when)
            while phrase is not None:
                self._deliver(phrase, self.seg.last_id)
                phrase = self.seg.pop_ready()

    def _deliver(self, phrase: np.ndarray, seg_id: int) -> None:
        try:
            if self._two:
                self.on_phrase(phrase, seg_id)
            else:
                self.on_phrase(phrase)
        except Exception:
            log.exception("on_phrase")

    # ---------------- микрофонът

    def _plans(self, sd) -> list[tuple[str, Callable[[], tuple]]]:
        """Начините да се отвори микрофонът, от най-бързия към най-сигурния."""
        plans: list[tuple[str, Callable[[], tuple]]] = []
        if self.api == "wasapi":
            idx = find_input(sd, self.device, "wasapi")
            if idx is not None:
                def auto(idx=idx):
                    return sd.RawInputStream(samplerate=RATE, blocksize=0, channels=1, dtype="int16", device=idx,
                                             latency="low", callback=self._callback,
                                             extra_settings=sd.WasapiSettings(auto_convert=True)), None, RATE

                def native(idx=idx):
                    info = sd.query_devices(idx)
                    rate = int(info["default_samplerate"])
                    ch = max(1, min(2, int(info["max_input_channels"])))
                    return sd.RawInputStream(samplerate=rate, blocksize=0, channels=ch, dtype="int16", device=idx,
                                             latency="low", callback=self._callback), Resampler(rate, ch), rate
                plans += [("wasapi", auto), ("wasapi+resample", native)]

        def mme():
            return sd.RawInputStream(samplerate=RATE, blocksize=FRAME, channels=1, dtype="int16",
                                     device=self.device, callback=self._callback), None, RATE
        plans.append(("mme", mme))
        return plans

    def _open(self) -> bool:
        import sounddevice as sd
        errors = []
        for name, make in self._plans(sd):
            stream = None
            try:
                stream, conv, rate = make()
                self._conv = conv
                self.input_latency = 0.0
                stream.start()
            except Exception as exc:
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
                self._conv = None
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                continue
            self._stream = stream
            try:
                self.input_latency = max(0.0, min(0.5, float(stream.latency)))
            except Exception:
                self.input_latency = 0.0
            self.capture = {"api": name, "rate": rate, "latency_ms": round(self.input_latency * 1000, 1)}
            if errors:
                log.info("микрофон: %s не стана (%s)", ", ".join(e.split(":")[0] for e in errors), "; ".join(errors))
            log.info("микрофон през %s, %d Hz, закъснение ~%.0f ms", name, rate, self.input_latency * 1000)
            return True
        self.error = "; ".join(errors)
        log.warning("микрофонът не тръгна: %s", self.error)
        return False

    def start(self, mic: bool = True) -> bool:
        """mic=False – само нишката за обработка (звукът идва през feed: тестове, измервания)."""
        if mic and not self._open():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="pixie-listen", daemon=True)
        self._thread.start()
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                t, data = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.process(data, t)
            except Exception:
                log.exception("слушане")
            finally:
                self.q.task_done()

    def drain(self, timeout: float = 5.0) -> bool:
        """Чака всичко подадено да е обработено (тестове, измервания)."""
        end = time.monotonic() + timeout
        while self.q.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.002)
        return not self.q.unfinished_tasks

    def stop(self) -> None:
        self._stop.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        th = self._thread
        if th is not None and th is not threading.current_thread():
            th.join(1.5)
        self._thread = None
