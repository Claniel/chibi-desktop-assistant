# Pixie (package `pixie`) — developer notes for agents

Read this whole file before touching anything. It is the shared contract for everyone working on this project at the same time.

## What this is

A local, voice-controlled anime desktop assistant for Windows 10/11 (an NVIDIA GPU is recommended). The character is called **Пикси / Pixie** (wake word; the package is `pixie`, the character folder `art/pixie`). The assistant works in **Bulgarian**; all user-facing strings, comments and docstrings in the code are Bulgarian — keep that style. Everything runs offline on this PC.

- Project root: the folder of this file
- Python: `.venv\Scripts\python.exe` in the project root (3.12). Always use this interpreter.
- Run tests: `PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest <files> -o addopts="" -p no:cacheprovider -p no:warnings -q`

## Characters and client packages

- A character is a folder `art/<name>/`: sprite sheets from ChatGPT, `frames/` (cut by `tools/slice_art.py <name>`), `layout.json`, and `character.json` = `name`, `say_name` (how a Latin name is spoken, e.g. Miko → Мико; `Speaker.names` replaces it before TTS), `wake_words` (first two fuzzy, the rest exact), `accent`, voice keys (`tts_engine`, `bg_voice`, `tts_melody`, …) and `persona` (LLM intro, read by `llm.persona`). `art/<name>_big/` is the big version of the same character.
- The default character is **Pixie** (folder `art/pixie`, package `pixie`). Menu → „Име…“ calls `Assistant.rename(name)`: `cfg name`, wake words from `i18n.wake_for_name` (Latin + Cyrillic forms, every word of a multi-word name), `i18n.spoken_names` (the voice gets the name in the alphabet it reads), `llm.name` (the persona introduces itself with it). A profile may have `wake_extra` = {lang: [how Whisper writes the name]}; it applies only while the name equals the profile's name.
- The menu row „Герой“ appears when more than one character has frames; `Assistant.set_character(base)` switches frames, name, wake words, persona and voice live.
- `tools/build_client.py <name> [--support "Discord: …"]` → `dist/<Name>/` + `.zip` with only that character (no `data/`, models, tests). The person double-clicks `Инсталирай.cmd` → `tools/install.ps1` (uv → Python 3.12.10, `requirements.lock`, `tools/fetch_models.py` with sha256 + resume, llama.cpp b13361 Vulkan + CUDA 13.5/12.4 by driver version, pinned sha256, desktop + Start shortcuts). `Премахни.cmd` → `tools/uninstall.ps1`. The `.ps1` files must be UTF-8 **with BOM** (PowerShell 5.1).

## Architecture (one process, several threads)

| Module | Role |
|---|---|
| `pixie/app.py` | wiring: builds everything, Qt main loop, tray menu |
| `pixie/i18n.py` + `pixie/locales/` | languages (bg, en, ru, de, es): `tr()` translates everything she says/shows (exact sentences + `{0}` templates, sentence by sentence), voices per language (Piper), dates, `prompt()` tells the LLM which language; `<lang>.json` = translations, `phrases_<lang>.json` = examples for the meaning model |
| `pixie/config.py` | `DEFAULTS` < character profile `art/<character>/character.json` < `data/settings.json`; `save` writes only what differs from defaults+profile; `characters()`, `switch_character()`, `spoken_names()`; `PIXIE_DATA` env moves the data dir (tests use `data/test`) |
| `pixie/listen.py` | mic → 30 ms frames → webrtcvad → `Segmenter` → phrases (`Listener`, thread `pixie-listen`) |
| `pixie/stt.py` | faster-whisper `large-v3-turbo` on CUDA (~0.12 s per phrase), `voice_check` noise gate, hallucination filters |
| `pixie/text.py` | `norm`, numbers/ordinals in Bulgarian, wake word (`split_wake`, `split_wake_raw`), `similar`, `sentences` |
| `pixie/commands.py` | our own rule-based command engine: `parse(text, raw) -> Command(intent, args, text)`; `match_site`; `FUZZY` |
| `pixie/assistant.py` | the conductor (thread `pixie-brain`, a queue): audio → STT → wake → parse → `do_<intent>` handlers; LLM routing for the rest |
| `pixie/intents.py` | semantic matching: multilingual MiniLM (ONNX, CPU, `models/intents`) + `phrases.py` examples, cached in `data/cache`; `decide()` = threshold + margin + word check + argument filling; unavailable model = old behaviour |
| `pixie/phrases.py` | example phrases per intent (+ decoys: chat and dangerous intents that are never run by similarity) |
| `pixie/packs.py` | user commands as data (`data/commands.toml`, example `commands.example.toml`): validation, reload on change, exact match; steps run in `Assistant.do_pack` |
| `pixie/llm.py` | llama.cpp `llama-server` child process (Gemma 4 E4B Q4_K_M), on-demand start, idle stop; `route`, `chat_stream`, `summarize`, `speakable` |
| `pixie/speak.py` | TTS engines (`BgmttsEngine` = bgmtts3 ONNX on CPU, `PiperEngine` fallback) + `Speaker` queue/playback, `to_mic` → VB-CABLE |
| `pixie/tts_alt.py` | `Bgmtts2Engine` – the default voice (bgmtts2, streaming chunks; package in `models/voices/bgmtts2/pkg`) |
| `pixie/ui.py` | PySide6 frameless always-on-top overlay that never takes focus; sprites from `art/<character>/frames`; `Bridge` signals |
| `pixie/browser.py` | her own Chrome via Playwright (`Browser`); an optional CAPTCHA solver can be passed in (none is bundled) |
| `pixie/brave.py` + `brave_ext/` | MV3 extension in the user's Brave ↔ local WebSocket (127.0.0.1:8777 + token): tabs, YouTube volume, read page |
| `pixie/pc.py` | SendInput typing/keys, system volume (pycaw), Start-menu apps, windows, fullscreen detection |
| `pixie/voiceid.py` | the owner's voice: WeSpeaker ResNet34 ONNX on CPU (`models/voiceid`, ~25–50 ms per phrase), numpy Kaldi fbank, voiceprint in `data/voiceprint.npy`; `VoiceId.start/check` run next to STT; no model or no voiceprint = everyone is heard; a click (push-to-talk) always bypasses it |
| `pixie/screen.py` | "what is on my screen": in-memory JPEG of the active monitor → `LLM.see` (needs `models/llm/mmproj-*-BF16.gguf`); never written to disk, never leaves 127.0.0.1 |
| `pixie/ui_click.py` | "click on …": read-only UI Automation scan of the foreground window, name matching (`best`), `press` = Invoke first, mouse click (`pc.click_at`) as fallback; risky names wait for "да" |
| `pixie/discord_ui.py` | read-only UI Automation of the Discord window (who is in voice) |
| `pixie/audio_route.py` | Windows default device / "Listen to this device" via IPolicyConfig |
| `tools/slice_art.py` | cuts ChatGPT sprite sheets into frames (anime-seg matting) |

Threads talk through queues and Qt signals (`Bridge`). The `Assistant` worker handles one item at a time.

## HARD RULES for contributors and AI agents (the app controls a real desktop – tests must never touch it)

1. **Never produce real side effects on the user's desktop.** In tests and experiments NEVER call the real: `pc.type_text`, `pc.press`, `pc.media`, `pc.set_volume`, `pc.change_volume`, `pc.set_mute`, `pc.close_app`, `pc.focus_window`, `pc.focus_app`, `pc.wait_for_app`, `pc.Apps.launch`, `audio_route.set_default`, `audio_route.set_listen`, `Browser.open` on real sites, `discord_ui.read_names` (fine to call read-only once if you truly need it, but tests must use canned data), anything that clicks/types/moves windows. Use fakes / monkeypatch. Pure helpers (`pc.unicode_inputs`, `pc.combo_inputs`, `pc.is_fullscreen_rect`, `Apps.find` with a fake cache, `pc.get_volume` read-only) are fine.
2. **Never play audible sound.** Tests use `Speaker(..., play=False)` or env `PIXIE_SILENT=1`. If you must open a real output stream to measure latency, feed it **digital silence only** (zeros). Never send a non-zero signal to the device whose name starts with `CABLE Input` — the user's friends would hear it.
3. **Never start the real app with the mic** (`python -m pixie` without flags). The orchestrator does that at the very end. Smoke runs are allowed only like this: env `QT_QPA_PLATFORM=offscreen PIXIE_SILENT=1 PIXIE_DATA=<your own temp dir under data/test/>` and flags `--no-mic --quiet --exit-after <seconds>` (add `--no-llm` unless you own the LLM work).
4. **No network except explicitly assigned downloads.** Tests must be offline. Assigned downloads must be: from the official source, sha256-verified against the publisher's hash (GitHub release `digest`, HF `lfs.oid`), then scanned with `"/c/Program Files/Windows Defender/MpCmdRun.exe" -Scan -ScanType 3 -File "<windows path>" -DisableRemediation` before first use. Put each download in its own new folder. Never send anything about the user (name, paths, email) to any service.
5. **Editing source: use the Edit / Write tools only.** Do NOT generate or patch Python/JS source through shell heredocs, `python -c`, `sed` or similar — backslashes get mangled (a regex `\b` silently became a backspace character three times in this project; the test `test_source_has_no_control_characters` guards it). Never rewrite a whole existing file when a small Edit will do: other agents may be editing other parts of the same file at the same time. Re-read a file right before editing it.
6. **File ownership.** You may only edit the files your task lists as yours. If you find a bug in a file you do not own, do not fix it — report it in your final structured output (file, what, evidence, suggested fix). New files you create are yours.
7. **Shared files** (`pixie/config.py`, `requirements.txt`, `tests/conftest.py`): single-line Edits only, in your own area (config keys you own), never reformat.
8. **GPU etiquette** (the GPU may be shared with a game): only tasks that say "GPU: yes" may load models. Before loading run `nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader`; if less than 4 GB is free, wait 30 s and retry (up to 10 min). Use your own port for any `llama-server` you start (ports are assigned per task), always shut down what you start, and never kill processes you did not start.
9. **Run only your own test files while working.** The orchestrator runs the whole suite. Slow tests are marked `@pytest.mark.slow` (real models / real Chromium) — do not run other people's slow tests.
10. **No voice cloning of real people** (no anime actress, no celebrity, nobody without consent). Built-in speaker presets and openly licensed voices only.
11. **Honesty in reports.** If something fails, say so with the output. Do not claim a measurement you did not take. Report numbers with how you measured them.
12. Do not delete or overwrite files you did not create (the built-in safety check also blocks `rm -rf` on workspace dirs). Clean up your own temp files and processes.

## Product goals

- "Test it with 2000 tests, test and optimise everything end to end, fix all bugs."
- "Answer within hundredths of a second." Physically the floor is the pause needed to know the user stopped talking, so the engineering targets are:
  - **instant commands** (pause, volume, time, tabs, open site…): action executed **≤ 350 ms** after the last voiced frame, goal **≤ 250 ms**;
  - **conversation**: first audible syllable **≤ 800 ms** after the last voiced frame, goal **≤ 600 ms**;
  - visible reaction to her name **while the user is still speaking**.
- "Choose a nice, soft female voice."
- "Make the AI mega light; it mostly executes commands like 'read this and tell me about it'."
- Answers are 1–2 short sentences, no filler.

## Interface contracts between the parallel work streams

Keep every existing public name working (other modules and ~530 existing tests use them). New optional capabilities are discovered with `hasattr`, so each stream can land independently.

### `pixie/llm.py` (owner: LLM stream)
Existing (must keep): `LLM(model, port, ctx, gpu_layers, idle_unload_s, server=None, character="pixie")`, `.ensure()`, `.prewarm()`, `.stop()`, `.shutdown()`, `.running`, `.url`, `.starts`, `.route(said, context="", history=None, reply=True) -> dict{action, query?, number?, reply?}`, `.chat_stream(history, max_tokens=160) -> Iterator[str]` (sentences), `.chat(history)`, `.summarize(text)`, module functions `speakable`, `now_text`, `persona`, constant `ACTIONS`.

New (to add):
```python
def respond(self, said: str, context: str = "", history: list[dict] | None = None) -> Iterator[tuple[str, object]]:
    """Един поточен отговор. Първо ("action", {"action": str, "query": str, "number": float | None}) – възможно
    най-рано; после, само ако action == "chat": нула или повече ("say", изречение), всяко веднага щом е готово.
    Затварянето на генератора (generator.close()) прекъсва заявката към сървъра веднага."""
```

### `pixie/speak.py` (owner: speaker stream)
Existing (must keep): `Speaker(engine, volume=0.9, on_mouth=None, on_start=None, on_end=None, play=True, mic_device="CABLE Input", mic_monitor=True)`, `.say(text, to_mic=False)`, `.stop()`, `.wait(timeout)`, `.speaking`, `.chime()`, `.spoken`, `.spoken_mic`, `.mic_available`, `.mic_index()`, `.volume`, `.mic_volume`, `.engine` (with `.speed`), `make_engine(cfg)`, `BgmttsEngine`, `PiperEngine`, `envelope`. Engines expose `synth(text) -> (np.float32 mono, sample_rate)`.

New (to add): `.prepare(text) -> None` (synthesise into a cache in the background without playing — used for speculation), `.on_first_audio: Callable[[float], None] | None` (called with `time.monotonic()` when the first sample of an utterance is handed to the audio device; in `play=False` mode call it when playback would have started).

### `pixie/listen.py`, `pixie/stt.py`, `pixie/assistant.py`, `pixie/app.py` (owner: pipeline stream)
`Assistant(cfg, speaker, stt_fast, stt_full, llm, browser, apps, pc, ui, brave=None)`; inputs `on_phrase(audio, seg_id=None)`, `on_early(audio, seg_id)`, `on_text(text, addressed)`, `listen_now()`, `speech_ended()`; handlers `do_<intent>(cmd)`; `Assistant.q.join()` is how tests wait. `UI` protocol: `state(s)`, `bubble(text, who)`, `side(s)`, `visible(on)`, `quit()` (+ optional `monitor(which)`); `state("pout")` is an expression, not a state.

### `pixie/commands.py`, `pixie/text.py` (owner: parser stream)
`parse(text, raw=None) -> Command | None`. `None` means "not a command → the LLM decides". Intents are listed by the `rule("<intent>", …)` lines and `_build`. The assistant has a `do_<intent>` for each.

## Known pitfalls

- Windows console is cp1252: print Bulgarian only after `sys.stdout.reconfigure(encoding="utf-8")` or with `PYTHONIOENCODING=utf-8`.
- Whisper with a long `initial_prompt` copies the prompt on silence — there is deliberately no prompt.
- Whisper often mishears the name: «Сура», «Соро», «Сорра» and words in general («с коговора» for «с кого говоря»). Robustness to that is a feature.
- `threads=0` for bgmtts3 (onnxruntime) is 7× slower than `threads=4` (oversubscription).
- `faster-whisper` on CUDA needs `nvidia-cublas-cu12` DLL dir added (see `stt._cuda_dlls`).
- llama.cpp Gemma needs `chat_template_kwargs: {"enable_thinking": false}` and `--reasoning-budget 0`.
- MME audio devices add ~100–180 ms latency each way; WASAPI is the low-latency host API on Windows.
