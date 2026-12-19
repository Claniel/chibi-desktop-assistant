"""Настройки: стойности по подразбиране + data/settings.json (ако го има)."""

from __future__ import annotations

import json
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("PIXIE_DATA") or ROOT / "data")
MODELS = ROOT / "models"
ART = ROOT / "art"
BIN = ROOT / "bin"

DEFAULTS: dict = {
    "character": "pixie",             # папка в art/ с кадрите
    "name": "Pixie",                # пише се над нея и с него я викаш (менюто → „Име…“ го сменя)
    "say_name": "",                  # как се изговаря името, ако е на латиница (напр. „Мико“ за Miko)
    # как може да се чуе името – първите две се сравняват „на око“, другите трябва да съвпаднат точно
    "wake_words": ["pixie", "пикси", "pixi", "pixy"],
    "accent": "#E6E6F2",             # цвят на табелката с името
    "show_name": True,
    "gravity": True,                 # хваната с мишката виси и се люлее; пусната във въздуха, пада на пода
    "support": "",                   # към кого да се обърне човек, ако нещо липсва (напр. „Discord: име“)
    "listen_mode": "always",         # always = чака името си; click = микрофонът се отваря само като я кликнеш
    "pos": None,                     # къде е оставена (запомня се при влачене)
    "language": "bg",
    "side": "right",                 # right | left
    "scale": 1.0,                    # размер на героя
    "hide_in_fullscreen": True,      # скрива се, когато играеш на цял екран
    "wander": True,                  # от време на време се разхожда
    "listen": True,                  # слуша ли микрофона
    "mic_device": None,              # None = микрофонът по подразбиране
    "vad_level": 3,                  # 0..3 – колко строго различава говор от шум
    "follow_up_s": 10.0,             # след като спре да говори, слуша още толкова без име
    "auto_sleep_min": 10,            # след толкова минути без команда затваря микрофона (0 = никога); буди се с клик
    "fast_listen": True,             # преписва още докато говориш: чува името веднага, кратките команди – при паузата
    "barge_in": True,                # може да я прекъснеш с глас (името ѝ или „стоп“), докато говори
    "mic_api": "wasapi",             # wasapi = ниско закъснение (ако не тръгне → mme, старият път)
    "spec_llm": True,                # моделът започва да мисли още при паузата (отговорът тръгва по-рано)
    "early_agree": False,            # True = ранна команда само ако два преписа на паузата съвпаднат (+~0,1 s)
    "stt_beam": 3,                   # ширина на търсенето при преписа на пауза и в края на фразата
    "early_ms": 210,                 # толкова тишина стига за кратка безопасна команда
    "quiet_db": -35,                 # затихващ край на думата (толкова dB под най-силното) вече се брои за тишина; 0 = изкл.
    "end_cmd_ms": 300,               # край на фразата, ако казаното е цяла команда без свободен текст
    "end_chat_ms": 420,              # край на фразата, ако изречението е завършено и моделът вече има отговор
    "end_name_ms": 450,              # край на фразата, ако е казано само името
    "end_silence_ms": 600,           # обичайният край на фразата (свободен текст, опасни команди, не към нея)
    "end_long_ms": 900,              # край на фразата, ако изречението изглежда недовършено
    "min_voiced_ms": 300,            # по-кратък звук не се брои за фраза…
    "min_voiced_awake_ms": 120,      # …освен докато чака отговор („да“, „не“, „стоп“)
    # говор → текст
    "stt_model": "large-v3-turbo",   # точен модел (за командите)
    "stt_fast_model": "small",       # бърз модел (само за да чуе името)
    "stt_device": "auto",            # auto | cpu | cuda (видеокартата е ~50 пъти по-бърза)
    "stt_threads": 4,
    # мозък
    "llm_model": "gemma-4-E4B-it-Q4_K_M.gguf",
    "llm_port": 8765,
    "llm_ctx": 8192,
    "llm_gpu_layers": 99,
    "llm_server": "auto",             # auto (CUDA ако има и тръгва, иначе Vulkan) | vulkan | cuda
    "llm_idle_unload_s": 1200,        # след толкова секунди тишина модела се спира (освобождава видео паметта)
    # глас
    "tts_engine": "bgmtts2",         # bgmtts2 (по-естествен, звукът тръгва на парчета) | bgmtts (bgmtts3) | piper
    "bg_voice": "woman2",            # woman1 | woman2 (избраният: мек, среден) | woman3 (най-висок) | man1, man2
    "tts_melody": 1.0,               # над 1 = по-жива интонация
    "tts_small": True,               # True = по-бързият модел (почти същият звук)
    "piper_voice": "bg_BG-dimitar-medium.onnx",
    "tts_speed": 1.0,
    "tts_soft": 1.0,                 # 0..1 – нежно, топло звучене (soften); 0 = без промяна
    "volume": 0.9,
    "mic_out_device": "CABLE Input",  # виртуалният кабел (VB-CABLE): през него я чуват в Discord/игри
    "mic_monitor": True,
    "discord_me": "",                # твоето име в Discord (да не те брои, когато казва кой е във войса)              # когато говори в микрофона, да я чуваш и ти
    # браузър
    "browser_channel": "chrome",
    "sites_in": "brave",             # brave = сайтовете се отварят в твоя Brave (през разширението) | own = в нейния Chrome
    "brave_port": 8777,
    "search_lang": "bg",
    "log_transcripts": True,
    "join_ms": 1200,                  # толкова тишина след фраза, докато още се слепват откъси от същото изречение
    "partial_max": 3,                 # колко пъти най-много се преписва една непълна фраза
    "latency_keep": 200,              # колко последни измервания на закъснението се пазят
    "cut_follow_s": 3.0,              # колко секунди слуша без име, след като е била прекъсната
    "log_audio": False,              # временно: пази последните 20 фрази (data/logs/phrases) за отстраняване на проблеми
    "intents": True,                 # разпознаване по смисъл (малък модел за изречения), когато точните правила мълчат
    "intent_high": 0.75,             # колко близко трябва да е изречението до примерите, за да се изпълни по смисъл
    "intent_margin": 0.02,           # и с колко по-близо от следващата различна команда
    "intent_threads": 3,             # нишки на процесора за модела за смисъла
    "packs": True,                   # свои команди от data/commands.toml
    "voice_id": False,               # слуша само запомнения глас (включва се с „запомни гласа ми“)
    "voice_id_min": 0.30,            # колко трябва да прилича гласът на запомнения (0–1)
    "voice_id_threads": 2,           # нишки на процесора за модела за глас
    "observe_only": False,           # True = само слуша и записва какво е чула, без да изпълнява нищо
}


_BROKEN: set[str] = set()      # файлове, които load не можа да прочете (save ги архивира, преди да ги презапише)

# Какво носи всеки герой в art/<герой>/character.json: име, думи за повикване, цвят на табелката и глас.
# Там може да има и "persona" – характерът му за езиковия модел (чете се в llm.persona).
PROFILE_KEYS = ("name", "say_name", "wake_words", "accent", "tts_engine", "bg_voice", "tts_melody", "tts_speed",
                "tts_soft")


def base_of(character) -> str:
    """Героят без „_big“: голямата версия е същият герой с други картинки."""
    return str(character or "").removesuffix("_big")


def profile(character) -> dict:
    """art/<герой>/character.json (празно, ако го няма или не се чете)."""
    try:
        d = json.loads((ART / base_of(character) / "character.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def profile_values(character) -> dict:
    """Само настройките от профила на героя, които са с правилния тип."""
    return {k: v for k, v in profile(character).items() if k in PROFILE_KEYS and type_ok(DEFAULTS[k], v)}


def has_art(character) -> bool:
    return bool(character) and (ART / str(character) / "frames" / "idle.png").exists()


def characters() -> list[tuple[str, str]]:
    """Героите, които могат да се изберат: (папка, име). Голямата версия не е отделен герой."""
    if not ART.is_dir():
        return []
    return [(d.name, str(profile(d.name).get("name") or d.name)) for d in sorted(ART.iterdir())
            if d.is_dir() and not d.name.endswith("_big") and has_art(d.name)]


def switch_character(cfg: dict, character: str) -> None:
    """Сменя героя: взима името, думите за повикване, цвета и гласа от профила му (липсващото – по подразбиране)."""
    old, new = profile_values(cfg.get("character")), profile_values(character)
    for k in set(old) | set(new):
        cfg[k] = new.get(k, DEFAULTS[k])
    cfg["character"] = character


def spoken_names(cfg: dict) -> dict[str, str]:
    """Името на латиница → както се казва на глас (за гласа, който чете само кирилица)."""
    name, said = str(cfg.get("name") or ""), str(cfg.get("say_name") or "")
    return {name: said} if name and said and said != name else {}


def type_ok(default, value) -> bool:
    """Стойността е от типа на стойността по подразбиране („false“ в кавички не е булева стойност)."""
    if default is None or value is None:
        return True
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float))
    return isinstance(value, type(default))


def load(path: Path | None = None) -> dict:
    cfg = dict(DEFAULTS)
    p = path or DATA / "settings.json"
    mine: dict = {}
    try:
        user = json.loads(p.read_text(encoding="utf-8-sig"))      # -sig: Notepad и PowerShell слагат BOM
        _BROKEN.discard(str(p))
        if isinstance(user, dict):
            mine = {k: v for k, v in user.items() if k in DEFAULTS and type_ok(DEFAULTS[k], v)}
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        if str(p) not in _BROKEN:
            _BROKEN.add(str(p))
            logging.getLogger("pixie").warning("settings.json не се чете (%s) – ползвам стойностите по подразбиране", e)
    # героят: избраният; ако не е избиран и този по подразбиране липсва – първият с картинки
    # (напр. в пакет само с един герой). Изрично написаното в settings.json не се пипа.
    ch = mine.get("character", cfg["character"])
    if "character" not in mine and not has_art(ch):
        ch = next((c for c, _ in characters()), ch)
    cfg.update(profile_values(ch))       # профилът на героя е над стойностите по подразбиране…
    cfg.update(mine)                     # …а написаното в settings.json – над него
    cfg["character"] = ch
    return cfg


def support_line(cfg: dict) -> str:
    """Какво да направи човек, когато нещо липсва (с контакта от настройките, ако е зададен)."""
    who = str(cfg.get("support") or "").strip()
    return f"Свържи се с поддръжката: {who}." if who else "Свържи се с поддръжката."


def save(cfg: dict, path: Path | None = None) -> None:
    p = path or DATA / "settings.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    base = dict(DEFAULTS)
    base.update(profile_values(cfg.get("character")))         # каквото идва от героя, не се пише
    changed = {k: v for k, v in cfg.items() if k in DEFAULTS and base[k] != v}
    text = json.dumps(changed, ensure_ascii=False, indent=2)
    if str(p) in _BROKEN and p.exists():                          # не губим написаното на ръка
        try:
            p.replace(p.with_name(p.name + ".broken"))
        except OSError:
            pass
        _BROKEN.discard(str(p))
    p.write_text(text, encoding="utf-8")


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    log = logging.getLogger("pixie")
    if log.handlers:
        return log
    (DATA / "logs").mkdir(parents=True, exist_ok=True)
    h = RotatingFileHandler(DATA / "logs" / "pixie.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(h)
    log.setLevel(level)
    return log
