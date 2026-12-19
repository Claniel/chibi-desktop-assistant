"""Сваля моделите, които не са в хранилището (твърде големи са), и проверява подписа (sha256) на всеки.

  python tools/fetch_models.py            → сваля каквото липсва (общо около 10 GB)
  python tools/fetch_models.py --check    → само проверява файловете, които вече са тук
  python tools/fetch_models.py --from D:\папка → взима ги от друга папка с моделите (подписите пак се проверяват)

Всичко идва от официалните страници на авторите в Hugging Face и GitHub. Whisper (разпознаването на говор)
се сваля накрая през библиотеката на Hugging Face в models/whisper (ако липсва, асистентът го сваля и сам)."""

from __future__ import annotations

import hashlib
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HF = "https://huggingface.co/"
# (къде отива, адрес, sha256)
FILES = [
    ("models/llm/gemma-4-E4B-it-Q4_K_M.gguf",
     HF + "lmstudio-community/gemma-4-E4B-it-GGUF/resolve/main/gemma-4-E4B-it-Q4_K_M.gguf",
     "0ffb122c8b6921f13cbc34186e052524d0b5803b17f4867b7197a561400b3770"),          # мозъкът (Gemma 4 E4B)
    ("models/llm/mmproj-gemma-4-E4B-it-BF16.gguf",
     HF + "lmstudio-community/gemma-4-E4B-it-GGUF/resolve/main/mmproj-gemma-4-E4B-it-BF16.gguf",
     "bdfc4935857658dfdc8d1adebfa3897c2fec8b3323410f4f73ade36d6efa02be"),          # зрението му („какво има на екрана“)
    ("models/intents/model.onnx",
     HF + "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/main/onnx/model_quint8_avx2.onnx",
     "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f"),          # разбиране по смисъл
    ("models/intents/tokenizer.json",
     HF + "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/main/tokenizer.json",
     "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8"),
    ("models/voiceid/voxceleb_resnet34_LM.onnx",
     HF + "Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx",
     "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"),          # „слушай само мен“
    ("models/tools/isnetis.onnx", HF + "skytnt/anime-seg/resolve/main/isnetis.onnx",
     "f15622d853e8260172812b657053460e20806f04b9e05147d49af7bed31a6e99"),          # изрязване на героя от картинките
    ("models/voices/bg_BG-dimitar-medium.onnx",
     HF + "rhasspy/piper-voices/resolve/main/bg/bg_BG/dimitar/medium/bg_BG-dimitar-medium.onnx",
     "2305bc55def71c799fbfc866d15415f57a3465097b7bf9be41a14a26574ad6f3"),          # резервен глас (Piper)
    ("models/voices/bg_BG-dimitar-medium.onnx.json",
     HF + "rhasspy/piper-voices/resolve/main/bg/bg_BG/dimitar/medium/bg_BG-dimitar-medium.onnx.json",
     "5e604812cfc68864643ae2b76bdfaea24142afb21f1830f099f2362a3280d514"),
    # гласовете за другите езици (Piper, MIT) – менюто → „Език“
    *[(f"models/voices/{name}{ext}", f"{HF}rhasspy/piper-voices/resolve/main/{path}/{name}{ext}", sha)
      for name, path, ext, sha in [
          ("en_US-amy-medium", "en/en_US/amy/medium", ".onnx",
           "cf9ccdec59f05adee47173f6fb4d89e8b0c5f30c178748d2572fe4efd1d2724c"),
          ("en_US-amy-medium", "en/en_US/amy/medium", ".onnx.json",
           "27490c2197e3e7b566b051fc0b1dae21200e72b44c209731419effdbbe0789e5"),
          ("ru_RU-irina-medium", "ru/ru_RU/irina/medium", ".onnx",
           "4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd"),
          ("ru_RU-irina-medium", "ru/ru_RU/irina/medium", ".onnx.json",
           "f525573fbc96f2f8c07cb4a1299496bd1aee3b807c81a27f408a6a282310491f"),
          ("de_DE-kerstin-low", "de/de_DE/kerstin/low", ".onnx",
           "d352a7641892cebf2903859af94e9ba81a141110215fe3943bcda7f7da401b7a"),
          ("de_DE-kerstin-low", "de/de_DE/kerstin/low", ".onnx.json",
           "56e708556b7b9b7a53c4f8957e021421e69f11a600962bba554cffbe72cf2d47"),
          ("es_AR-daniela-high", "es/es_AR/daniela/high", ".onnx",
           "7ceb1fc0dab349418c5b54a639ae9ee595212d7c9ea422220d8419163d5cc985"),
          ("es_AR-daniela-high", "es/es_AR/daniela/high", ".onnx.json",
           "aedbf69647e1d754c62ecf8e0366ca5f16af3e768e3c6b5329af6eb6bde3852b"),
      ]],
]
VOICE_REPO = "monydochev/bgmtts2"            # основният ѝ глас (MIT): файловете отиват в models/voices/bgmtts2
VOICE_DIR = "models/voices/bgmtts2"
VOICE_REV = "b5385e1f0ed732bcff7d3172445de6f0f3650787"      # заковано издание: пакетът (.whl) се изпълнява, затова не се следва «main»
VOICE_FILES = [        # (файл, sha256; None = малък текстов файл)
    ("LICENSE", None),
    ("bgmtts2-0.4.9-py3-none-any.whl", "3aa406ed1999b8b3abf35776b8c3f1fc2256cf3ff1783a1fceea1bdb7b5e7ffa"),
    ("decoder.mix.onnx", "777e6d3c82a9ccfa9f9ef2d9766d85d3bdd7330955447fd3835c8576b8465103"),
    ("decoder.onnx", "4c12ed692698bbd3beec27059e1a59f02a3d9e0f3b53b6cad4d0820da3d57e39"),
    ("decoder_gen.mix.onnx", "c38e8deaf56d402db88f66cc9e3b121ff11cc6e5a6dafeefa7dea8db7dfcfb10"),
    ("decoder_gen.onnx", "c8691b8417a5fe43cf73b4a6f9c9f6eed033d897c2a9583390897400c47ad17a"),
    ("decoder_prosody.fp16.onnx", "84e8880449c2b1716c27488222dab42b16ba1b884ee4a72bccb5b4033d69a959"),
    ("decoder_prosody.onnx", "e3879b1d9807bf30da920d9a5800efd65883ee662f0ea58250119fef6477dfbc"),
    ("stress_small.onnx", "608529df8a9050bb18e2c2ba586b0d5bc7aa095ad91cf0c470b20d3cfef6f5c8"),
    ("text.fp16.onnx", "c15474d6576b480438502b0225dc94c20536b4df3e77ed5470d349c1c3e0a598"),
    ("text.onnx", "b142c5e6d345ea62fd8f7e3773a36f14c9fdfbf58e57679345b3d979cf6e7a2d"),
]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, want: str | None, tries: int = 5) -> bool:
    """Сваля в <файл>.part с проценти; ако връзката прекъсне, продължава оттам, докъдето е стигнало."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    print("  свалям", url)
    for attempt in range(1, tries + 1):
        have = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": "fetch-models"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                if have and r.status != 206:          # сървърът не може да продължи → отначало
                    have = 0
                size = int(r.headers.get("Content-Length") or 0) + have
                shown = -1
                with open(part, "ab" if have else "wb") as f:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        have += len(chunk)
                        if size > (50 << 20):          # проценти само за големите файлове
                            pct = have * 100 // size
                            if pct // 5 != shown:
                                shown = pct // 5
                                print(f"    {pct:3d}%  ({have >> 20} от {size >> 20} MB)", flush=True)
            break
        except OSError as e:
            if attempt == tries:
                print("  връзката прекъсна:", e)
                return False
            print(f"  връзката прекъсна ({e}) – продължавам след малко…", flush=True)
            time.sleep(3 * attempt)
    if want and sha256(part) != want:
        print("  ГРЕШЕН ПОДПИС – файлът не се приема:", dest.name)
        part.unlink()
        return False
    part.replace(dest)
    return True


LOCAL: Path | None = None       # --from <папка>: взима файловете оттам (напр. от флашка), подписът пак се проверява


def copy_local(rel: str, dest: Path, want: str | None) -> bool | None:
    """Копира от LOCAL, ако файлът е там (None = няма го, свали го)."""
    src = LOCAL / rel if LOCAL is not None else None
    if src is None or not src.is_file():
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    print("  копирам", src)
    shutil.copyfile(src, part)
    if want and sha256(part) != want:
        print("  ГРЕШЕН ПОДПИС – файлът не се приема:", dest.name)
        part.unlink()
        return False
    part.replace(dest)
    return True


def one(rel: str, url: str, want: str | None, check_only: bool) -> bool:
    dest = ROOT / rel
    if dest.exists():
        ok = want is None or sha256(dest) == want
        print(("наред      " if ok else "ГРЕШЕН ПОДПИС ") + rel)
        return ok
    if check_only:
        print("липсва     " + rel)
        return False
    got = copy_local(rel, dest, want)
    return got if got is not None else download(url, dest, want)


def voice(check_only: bool) -> bool:
    """Гласът bgmtts2: заковани файлове (издание + sha256) + разопакован пакет."""
    ok = True
    for name, want in VOICE_FILES:
        ok = one(VOICE_DIR + "/" + name, f"{HF}{VOICE_REPO}/resolve/{VOICE_REV}/{name}", want, check_only) and ok
    pkg = ROOT / VOICE_DIR / "pkg"
    wheels = sorted((ROOT / VOICE_DIR).glob("bgmtts2-*.whl"))
    if not pkg.exists() and wheels and not check_only:
        tmp = pkg.with_name("pkg.part")          # разопакова се настрани: недовършен пакет не бива да остава като «готов»
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(wheels[-1]) as z:
            z.extractall(tmp)
        tmp.rename(pkg)
        print("  разопакован пакет →", pkg)
    return ok and pkg.exists()


WHISPER = "large-v3-turbo"      # разпознаването на говор (иначе се сваля само при първото пускане)


def whisper(check_only: bool) -> bool:
    """Whisper в models/whisper – там, където го търси асистентът (Hugging Face проверява файловете)."""
    cache = ROOT / "models" / "whisper"
    have = any(cache.glob("models--*--faster-whisper-" + WHISPER + "/snapshots/*/model.bin"))
    if have or check_only:
        print(("наред      " if have else "липсва     ") + "models/whisper (" + WHISPER + ")")
        return have
    src = LOCAL / "models" / "whisper" if LOCAL is not None else None
    if src is not None and any(src.glob("models--*--faster-whisper-" + WHISPER + "/snapshots/*/model.bin")):
        print("  копирам", src)
        for d in src.glob("models--*--faster-whisper-" + WHISPER):
            shutil.copytree(d, cache / d.name, dirs_exist_ok=True)
        return True
    print("  свалям Whisper (" + WHISPER + ", около 1.6 GB)…", flush=True)
    from faster_whisper.utils import download_model
    download_model(WHISPER, cache_dir=str(cache))
    return True


def main() -> int:
    global LOCAL
    check_only = "--check" in sys.argv
    if "--from" in sys.argv[:-1]:
        LOCAL = Path(sys.argv[sys.argv.index("--from") + 1])
    good = all([one(rel, url, want, check_only) for rel, url, want in FILES])
    good = voice(check_only) and good
    good = whisper(check_only) and good
    print("Всичко е наред." if good else "Има липсващи или сгрешени файлове – виж по-горе.")
    return 0 if good else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
