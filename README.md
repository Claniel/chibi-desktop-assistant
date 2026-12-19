<div align="center">

<img src="docs/banner.png" alt="Pixie – Chibi Desktop Assistant" width="100%">

**Meet Pixie – a cute voice assistant that lives on your Windows desktop. She listens, talks back, and does things for you,<br>and everything runs on your own PC.**

![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Offline](https://img.shields.io/badge/100%25-offline-2ea44f)
![Languages](https://img.shields.io/badge/languages-5-9FD6F2)
![License](https://img.shields.io/badge/license-MIT-lightgrey)
[![Sponsor](https://img.shields.io/badge/Sponsor-%E2%9D%A4-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/Claniel)

[Features](#-features) · [Lightweight](#-light-on-your-pc) · [Languages](#-languages) · [Install](#-install) · [How to use](#-how-to-use) · [Your own character](#-make-your-own-character) · [Developers](#-for-developers)

</div>

---

## ✨ Features

<table>
<tr>
<td width="50%" valign="top">

### 🎙 Talk to her
Say her name and what you want:
- **Open things:** websites, apps, YouTube music
- **Look things up:** search Google, read an article aloud or summarize it
- **Control your PC:** volume, music, timers and reminders
- **Ask anything:** questions you would ask a chatbot
- **See and click:** look at your screen, click buttons by their name

### 🏷 Give her any name
**Right-click → Name…**, type a name and press Enter. She answers to it right away – in Latin or Cyrillic letters – says it correctly in every language and introduces herself with it.

### 🧠 Smart and private
- She hears you with **Whisper** running on your graphics card.
- She thinks with **Gemma** running locally through llama.cpp.
- She speaks with a local voice.
- **No accounts, no cloud, no tracking.**

</td>
<td width="50%" align="center">

<img src="docs/moves.gif" alt="Pixie blinking, talking, dancing, waving, jumping and sitting" width="300">

<sub>She blinks, talks, dances, waves, jumps and sits.<br>Drag her and she swings like a real pendulum.</sub>

</td>
</tr>
<tr>
<td align="center">

<img src="docs/swing.gif" alt="Carrying Pixie with the mouse – she swings with inertia" width="300">

<sub>Real pendulum physics: she leans and swings with your mouse.</sub>

</td>
<td valign="top">

### 🖱 Feels like a little desktop pet
- **Drag her anywhere:** any monitor, any corner.
- **Right-click** for her menu:
  - type instead of speaking;
  - animations;
  - characters;
  - **language**;
  - **her name**;
  - a **size slider** (50–250%).
- **Hides by herself** while a full-screen game or movie runs.
- **Never steals focus**, so your typing and games are never interrupted.
- **Remembers your voice** if you want (say „remember my voice“), so she ignores the TV and guests.

</td>
</tr>
</table>

## 🪶 Light on your PC

The assistant is built to sit on the desktop all day without you noticing it:

| While she… | CPU | RAM | Video memory |
|---|---|---|---|
| **waits for her name** (most of the time) | **≈ 0.1% of one core** | ≈ 250 MB | ≈ 1.2 GB (Whisper) |
| **hears a phrase** | a short burst on the GPU (≈ 0.13 s) | – | – |
| **chats or thinks** | low | – | + ≈ 4.5 GB, **only while the language model is loaded** |
| **after 20 minutes of quiet** | – | – | the language model **unloads itself** and frees it all |

<sub>Measured on a desktop PC with an NVIDIA RTX graphics card, while she was waiting for her name.</sub>

- **She only listens for speech.** A tiny voice detector runs continuously, and Whisper only runs when somebody actually talks.
- **She draws at 20 frames per second when idle**, and 60 only while you drag her.
- **She steps aside:** she hides in full-screen games, so they get the whole PC.

## 🌍 Languages

Switch the language any time: **right-click → Language**. She then listens, answers, speaks and shows her menu in that language.

| Language | Speech recognition | Voice | Commands |
|---|---|---|---|
| 🇧🇬 Български | Whisper | bgmtts2 („Глас БГ“) | full rule-based engine + meaning model |
| 🇬🇧 English | Whisper | Piper · Amy | meaning model + language model |
| 🇷🇺 Русский | Whisper | Piper · Irina | meaning model + language model |
| 🇩🇪 Deutsch | Whisper | Piper · Kerstin | meaning model + language model |
| 🇪🇸 Español | Whisper | Piper · Daniela | meaning model + language model |

**Commands in each language:**

- Bulgarian has a hand-written command engine with hundreds of phrasings.
- In the other languages, commands are understood in two ways:
  - by a **multilingual meaning model**, using translated example phrases (`pixie/locales/phrases_*.json`);
  - by the **local language model**, which works out what you want from any wording.
- Translations of everything she says are in `pixie/locales/*.json`. Corrections are welcome.

> **Good to know:** Whisper sometimes hears her name a bit differently in some languages, for example "Pixia" in Spanish or "Bixi" in German.
> The common variants are already added for each language. If she still doesn't react to your accent, add the way Whisper writes her name
> (you'll see it in `data/logs/pixie.log`) to `"wake_extra"` in `art/pixie/character.json`.

## 🚀 Install

> **You need:** Windows 10 or 11, about 16 GB of free space, and a microphone (or just type to her).
> An NVIDIA graphics card with 8 GB or more is recommended. Others work too, more slowly.

1. **Download:** click **Code → Download ZIP**, then extract it where it should live (for example, Documents).
2. **Double-click `Install.cmd`.**
   - If Windows asks, click **Run**.
   - On a blue "Windows protected your PC" screen: **More info → Run anyway**.
3. **Wait 15–60 minutes**, depending on your internet.

A shortcut with her name appears on your desktop and in the Start menu.

<details>
<summary><b>What does the installer do?</b></summary>
<br>

[`tools/install.ps1`](tools/install.ps1) downloads everything **into the same folder** and changes nothing else on your system:

- a private Python 3.12 (through [uv](https://github.com/astral-sh/uv));
- the Python packages from `requirements.lock`;
- the models, about 10 GB;
- [llama.cpp](https://github.com/ggml-org/llama.cpp): Vulkan, plus CUDA on NVIDIA cards.

**Every download is checked against a pinned SHA-256 hash.** If the connection drops, run `Install.cmd` again and it continues where it stopped.

To remove everything, double-click **`Uninstall.cmd`**.

</details>

## 💬 How to use

Say **her name**, then what you want. A few examples:

| You say | She does |
|---|---|
| "Pixie, what time is it?" | tells the time |
| "Pixie, open YouTube" | opens YouTube |
| "Pixie, play lo-fi music on YouTube" | finds and plays music |
| "Pixie, search for pancake recipes" | searches Google |
| "Pixie, read this page" / "summarize this page" | reads or summarizes the open page |
| "Pixie, set the volume to 30" | sets the volume |
| "Pixie, set a timer for 10 minutes" | sets a timer |
| "Pixie, what's on my screen?" | describes your screen |
| "Pixie, click Settings" | clicks a button by its name (asks first for risky ones) |
| "Pixie, dance" / "sit down" / "wave" | dances, sits, waves |

Anything that isn't a command becomes a chat with her.

| Mouse | |
|---|---|
| **Left click** | she listens without hearing her name |
| **Drag** | move her anywhere; she swings while you carry her |
| **Right click** | her menu: type to her, animations, character, **name**, language, size, hide |

<details>
<summary><b>More things she can do</b></summary>
<br>

- **Listen only to you:** "remember my voice", then three sentences.
- **Your own commands:** copy `commands.example.toml` to `data/commands.toml`. Each command has phrases, plus steps: open a site, start an app, press keys, type, say something.
- **Your Brave browser:** load `brave_ext/` as an unpacked extension. She can then switch tabs, read pages and control YouTube in your own browser.
- **Big version:** "become big" / "become small" switches to a tall (non-chibi) version of the character, if it has pictures.

</details>

## 🎨 Make your own character

<table>
<tr>
<td valign="top">

1. Open **[art/IMAGE_PROMPTS.md](art/IMAGE_PROMPTS.md)**. It has ready-made prompts for ChatGPT (or any image model). Put your character's description into them.
2. Save the images into `art/<name>/`.
3. Cut them into frames:

   ```
   .venv\Scripts\python tools\slice_art.py <name>
   ```

4. Copy [`art/pixie/character.json`](art/pixie/character.json) to `art/<name>/`. Set the name, the wake words, the voice and a short personality.
5. Pick your character: **right-click → Character**.

**Share it with a friend:**

```
.venv\Scripts\python tools\build_client.py <name>
```

This builds a zip with a one-click installer and only that character.

</td>
</tr>
</table>

## 🛠 For developers

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python tools\fetch_models.py
.venv\Scripts\pythonw.exe -m pixie
```

For the language model, put a [llama.cpp](https://github.com/ggml-org/llama.cpp/releases) Windows build into `bin\llama-cuda\` (CUDA) or `bin\llama\` (Vulkan).

Tests, the fast part with no models needed:

```
.venv\Scripts\python -m pytest -m "not slow"
```

- Settings are saved to `data\settings.json`, and logs to `data\logs\pixie.log`.
- The architecture is described in [DEV_NOTES.md](DEV_NOTES.md).
- A Bulgarian guide is in [README.bg.md](README.bg.md).

<details>
<summary><b>What's inside</b></summary>
<br>

| Part | Uses |
|---|---|
| Listening | webrtcvad + WASAPI microphone (about 22 ms latency) |
| Speech → text | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) `large-v3-turbo` on the GPU |
| Commands | a Bulgarian rule engine + a multilingual sentence model (MiniLM) for meaning |
| Chat, routing, vision | Gemma 4 E4B (Q4_K_M) via llama.cpp, loaded on demand |
| Voice | bgmtts2 (Bulgarian) · [Piper](https://github.com/rhasspy/piper) (English, Russian, German, Spanish) |
| Browser | Chrome or Edge via Playwright, or your Brave via the extension |
| Window | PySide6, a frameless overlay that never takes focus |

</details>

## 📜 Licenses

The code is under the [MIT License](LICENSE).

The models are downloaded at install time and keep their own licenses:

- Gemma: [Gemma Terms of Use](https://ai.google.dev/gemma/terms)
- Whisper: MIT
- bgmtts2/bgmtts3: MIT
- Piper voices: MIT / CC
- MiniLM: Apache-2.0
- WeSpeaker: Apache-2.0
- anime-seg: Apache-2.0
- llama.cpp: MIT

The images of the character Pixie were made with ChatGPT for this project.
