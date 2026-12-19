"""Нарязва картинките от ChatGPT на кадри за героя.

  python tools/slice_art.py pixie         → art/pixie/*.png → art/pixie/frames/*.png

sheet.png (3×2) → idle, blink, talk, listen, think, happy   (друг ред: art/<герой>/layout.json {"sheet": [...]})
walk.png  (4×1) → walk_0..walk_3
sleep.png (1×1) → sleep
icon.png  (1×1) → icon

Ако фонът не е прозрачен (бял/сив), го маха сам. Всички кадри се подравняват долу в средата и се мащабират
така, че героят да е еднакво висок във всички картинки."""

from __future__ import annotations

import json
import math
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SHEETS = {
    "sheet.png": (3, 2, ["idle", "blink", "talk", "listen", "think", "happy"]),
    "walk.png": (4, 1, ["walk_0", "walk_1", "walk_2", "walk_3"]),
    "sleep.png": (1, 1, ["sleep"]),
    "icon.png": (1, 1, ["icon"]),
}
TARGET_H = 430          # височина на героя в кадъра (пиксели) – рисува се умалено, остава остро


def remove_background(img: Image.Image, tol: int = 28) -> Image.Image:
    """Ако ъглите не са прозрачни – махаме фона с „наводняване“ от краищата (само свързания фон)."""
    a = np.array(img.convert("RGBA"))
    h, w = a.shape[:2]
    corners = [a[0, 0], a[0, w - 1], a[h - 1, 0], a[h - 1, w - 1]]
    if all(c[3] < 20 for c in corners):
        return img.convert("RGBA")
    bg = np.median(np.array([c[:3] for c in corners]), axis=0)
    diff = np.abs(a[:, :, :3].astype(int) - bg).max(axis=2) <= tol
    seen = np.zeros((h, w), dtype=bool)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            if diff[y, x] and not seen[y, x]:
                seen[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if diff[y, x] and not seen[y, x]:
                seen[y, x] = True
                q.append((y, x))
    while q:
        y, x = q.popleft()
        for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
            if 0 <= ny < h and 0 <= nx < w and diff[ny, nx] and not seen[ny, nx]:
                seen[ny, nx] = True
                q.append((ny, nx))
    a[seen, 3] = 0
    return Image.fromarray(a, "RGBA")


MATTE_MODEL = ROOT / "models" / "tools" / "isnetis.onnx"   # skytnt/anime-seg (Apache-2.0)
_session = None


def has_alpha(img: Image.Image) -> bool:
    a = np.array(img.convert("RGBA"))
    h, w = a.shape[:2]
    return all(a[y, x, 3] < 20 for y, x in ((0, 0), (0, w - 1), (h - 1, 0), (h - 1, w - 1)))


def matte(img: Image.Image) -> Image.Image:
    """Отделя аниме героя от фона с модела anime-seg (работи и при преливащ се фон и сияние)."""
    global _session
    import onnxruntime as ort
    if _session is None:
        _session = ort.InferenceSession(str(MATTE_MODEL), providers=["CPUExecutionProvider"])
    rgb = np.array(img.convert("RGB")).astype(np.float32) / 255.0
    h, w = rgb.shape[:2]
    s = 1024
    k = s / max(h, w)
    nh, nw = int(round(h * k)), int(round(w * k))
    small = np.array(Image.fromarray((rgb * 255).astype(np.uint8)).resize((nw, nh), Image.LANCZOS)).astype(np.float32) / 255
    pad = np.zeros((s, s, 3), dtype=np.float32)
    ph, pw = (s - nh) // 2, (s - nw) // 2
    pad[ph:ph + nh, pw:pw + nw] = small
    mask = _session.run(None, {"img": pad.transpose(2, 0, 1)[None]})[0][0, 0]
    mask = np.clip(mask[ph:ph + nh, pw:pw + nw], 0, 1)
    m = Image.fromarray((mask * 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
    a = np.array(m).astype(np.float32) / 255
    a = np.clip((a - 0.15) / 0.7, 0, 1)            # по-стегнат ръб, без сияние около героя
    out = np.dstack([np.array(img.convert("RGB")), (a * 255).astype(np.uint8)])
    return Image.fromarray(out, "RGBA")


def trim(img: Image.Image, alpha_min: int = 12) -> Image.Image | None:
    a = np.array(img)[:, :, 3]
    ys, xs = np.where(a > alpha_min)
    if len(xs) == 0:
        return None
    return img.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))


def cells(img: Image.Image, cols: int, rows: int) -> list[Image.Image]:
    w, h = img.size
    out = []
    for r in range(rows):
        for c in range(cols):
            out.append(img.crop((c * w // cols, r * h // rows, (c + 1) * w // cols, (r + 1) * h // rows)))
    return out


def _offset(ref: np.ndarray, img: np.ndarray, region: float = 1.0, search: int = 18) -> tuple[int, int]:
    """Най-доброто изместване (dx, dy) на img спрямо ref по застъпване на силуета (на половин резолюция).
    region < 1 → сравнява само долната част (краката), когато позата е различна."""
    a = ref[::2, ::2] > 128
    b = img[::2, ::2] > 128
    h = a.shape[0]
    # region > 0 → долната част (краката); region < 0 → горната част (главата) – за кадрите на ходене
    rows = slice(0, int(h * -region)) if region < 0 else slice(int(h * (1 - region)), None)
    best, score, dist = (0, 0), -1.0, 0
    for dy in range(-search, search + 1):
        for dx in range(-search, search + 1):
            bb = np.roll(np.roll(b, dy, axis=0), dx, axis=1)
            x, y = a[rows], bb[rows]
            inter = np.logical_and(x, y).sum()
            union = np.logical_or(x, y).sum() or 1
            sc = inter / union
            d = dx * dx + dy * dy
            if sc > score or (sc == score and d < dist):      # при равни резултати – най-малкото изместване
                best, score, dist = (dx * 2, dy * 2), sc, d
    return best


def align(frames: list[tuple[str, Image.Image]]) -> list[tuple[str, Image.Image]]:
    """Слага всички кадри на еднакво платно, подравнени спрямо първия (idle): мигането и говоренето – по
    целия силует, другите пози – по краката. Така Пикси не „подскача“ при смяна на кадъра."""
    margin = 40
    cw = max(t.width for _, t in frames) + 2 * margin
    ch = max(t.height for _, t in frames) + margin
    ch += margin                       # място отдолу, за да не се режат краката при изместване
    def base(t: Image.Image) -> Image.Image:
        c = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        c.paste(t, ((cw - t.width) // 2, ch - margin - t.height), t)
        return c
    ref = base(frames[0][1])
    ref_a = np.array(ref)[:, :, 3]
    out = [(frames[0][0], ref)]
    for n, t in frames[1:]:
        c = base(t)
        if n.startswith("walk"):        # краката се движат → подравнява се по главата, само хоризонтално
            dx, dy = _offset(ref_a, np.array(c)[:, :, 3], -0.45)
            dy = 0                       # стъпалата остават на една линия
        else:
            region = 1.0 if n in ("blink", "talk") else 0.3
            dx, dy = _offset(ref_a, np.array(c)[:, :, 3], region)
        moved = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        moved.paste(c, (dx, dy), c)
        out.append((n, moved))
    # изрязваме общото празно място отвсякъде (еднакво за всички кадри)
    boxes = [np.array(im)[:, :, 3] for _, im in out]
    union = np.max(np.stack(boxes), axis=0)
    ys, xs = np.where(union > 12)
    box = (max(0, xs.min() - 4), max(0, ys.min() - 4), min(cw, xs.max() + 5), min(ch, ys.max() + 1))
    return [(n, im.crop(box)) for n, im in out]


# листове с движения: (колони, редове, имена). Кадрите им се редят по стъпалата и пазят височината си над
# земята (подскокът остава подскок). Колко висок е най-високият кадър в листа спрямо правия герой казва
# layout.json → "stand": {"sit": 0.83, …} (няма запис = 1.0); или {"frame": 0, "is": 1.0} – мери по този кадър
# (нужно, когато в листа има кадри с вдигнати ръце). Друга мрежа: "grid": {"sleep": [2, 1]}.
ACTIONS = {
    "dance.png": (4, 1, ["dance_0", "dance_1", "dance_2", "dance_3"]),
    "sit.png": (4, 1, ["sit_0", "sit_1", "sit_2", "sit_3"]),
    "wave.png": (4, 1, ["wave_0", "wave_1", "wave_2", "wave_3"]),
    "cheer.png": (4, 1, ["cheer_0", "cheer_1", "cheer_2", "cheer_3"]),
    "listen.png": (2, 1, ["listen", "listen_blink"]),
    "peek.png": (2, 1, ["peek", "peek_blink"]),
    "hang.png": (2, 1, ["hang", "hang_blink"]),
}


def feet_x(alpha: np.ndarray) -> float:
    """Къде по хоризонтала е „тежестта“ на долната третина на героя (стъпалата) – котвата за подреждане."""
    ys, xs = np.where(alpha > 128)
    if len(xs) == 0:
        return alpha.shape[1] / 2
    y0, y1 = ys.min(), ys.max() + 1
    low = alpha[y0 + int((y1 - y0) * 0.65):y1] > 128
    weight = low.sum(axis=0)
    return float((weight * np.arange(alpha.shape[1])).sum() / weight.sum()) if weight.sum() else float(xs.mean())


def place_action(frames: list[tuple[str, Image.Image]], fraction: float = 1.0, shift: float = 0.0,
                 ref: int | None = None) -> tuple[list[tuple[str, Image.Image]], dict[str, int]]:
    """Кадри на движение (още с празното около героя в клетката) → изрязани и мащабирани, със стъпалата в
    средата на картинката (+ shift, колкото са изместени и при основния кадър). Връща и колко пиксела е
    всеки над земята на листа (най-ниският кадър е „на земята“)."""
    found = []
    for name, cell in frames:
        a = np.array(cell)[:, :, 3]
        ys, xs = np.where(a > 12)
        if len(xs):
            found.append((name, cell, int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1, a))
    if not found:
        return [], {}
    # мярката за ръста: най-високият кадър или изрично посочен (ref) – при вдигнати ръце най-високият лъже
    measure = found[ref][5] - found[ref][3] if ref is not None and 0 <= ref < len(found) else \
        max(f[5] - f[3] for f in found)
    scale = TARGET_H * fraction / measure
    ground = max(f[5] for f in found)
    out, lifts = [], {}
    pad = int(math.ceil(abs(shift) / scale))
    for name, cell, x0, y0, x1, y1, a in found:
        cx = int(round(feet_x(a)))
        half = max(cx - x0, x1 - cx) + pad
        crop = Image.new("RGBA", (2 * half, y1 - y0), (0, 0, 0, 0))
        crop.paste(cell.crop((x0, y0, x1, y1)), (half - (cx - x0) + int(round(shift / scale)), 0))
        size = (max(1, round(crop.width * scale)), max(1, round(crop.height * scale)))
        out.append((name, crop.resize(size, Image.LANCZOS)))
        lifts[name] = int(round((ground - y1) * scale))
    return out, lifts


def slice_all(art: Path = ROOT / "art", out: Path | None = None) -> dict[str, Path]:
    out = out or art / "frames"
    out.mkdir(parents=True, exist_ok=True)
    layout = {}
    try:
        layout = json.loads((art / "layout.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    stand, grid = layout.get("stand", {}), layout.get("grid", {})
    saved: dict[str, Path] = {}
    lifts: dict[str, int] = {}
    standing: set[str] = set()               # кадрите от основните листове – по тях е ръстът на екрана
    shift = 0.0
    for fname, (cols, rows, names) in {**SHEETS, **ACTIONS}.items():
        stem = fname.split(".")[0]
        names = layout.get(stem, names)
        cols, rows = grid.get(stem, (cols, rows))
        action = fname in ACTIONS or stem in stand
        f = art / fname
        if not f.exists():
            continue
        raw = Image.open(f)
        if layout.get("rematte") and MATTE_MODEL.exists():   # лошо изрязан или полупрозрачен фон →
            flat = Image.new("RGBA", raw.size, (143, 163, 184, 255))   # слага се на едноцветен и се изрязва наново
            flat.alpha_composite(raw.convert("RGBA"))
            raw = flat.convert("RGB")
        use_model = not has_alpha(raw) and MATTE_MODEL.exists()
        img = raw.convert("RGBA") if use_model else remove_background(raw)
        frames = []
        for name, cell in zip(names, cells(img, cols, rows)):
            if not name:                          # празно име в layout.json = тази клетка не се ползва
                continue
            if use_model:
                m = matte(cell)
                if (np.array(m)[:, :, 3] > 128).mean() < 0.02:   # моделът не видя герой → фон по цвят
                    m = remove_background(cell)
                cell = m
            t = cell if action else trim(cell)
            if t is not None:
                frames.append((name, t))
        if not frames:
            continue
        if fname == "icon.png":
            name, t = frames[0]
            t.thumbnail((256, 256), Image.LANCZOS)
            saved[name] = out / f"{name}.png"
            t.save(saved[name])
            continue
        if action:
            how = stand.get(stem, 1.0)             # число или {"frame": кой кадър, "is": каква част от ръста е той}
            if isinstance(how, dict):
                placed, up = place_action(frames, float(how.get("is", 1.0)), shift, how.get("frame"))
            else:
                placed, up = place_action(frames, float(how), shift)
            lifts.update(up)
        else:
            # мащаб: героят в първия кадър на групата става TARGET_H висок (спящата е по-ниска – седи)
            scale = (TARGET_H * (0.8 if fname == "sleep.png" else 1.0)) / frames[0][1].height
            placed = align([(n, t.resize((max(1, round(t.width * scale)), max(1, round(t.height * scale))),
                                         Image.LANCZOS)) for n, t in frames])
            if fname == "sheet.png":                             # колко са встрани стъпалата в основния кадър
                first = placed[0][1]
                shift = feet_x(np.array(first)[:, :, 3]) - first.width / 2
        for n, canvas in placed:
            saved[n] = out / f"{n}.png"
            canvas.save(saved[n])
            if not action:
                standing.add(n)
    _common_canvas([p for n, p in saved.items() if n != "icon"], lifts, standing)
    return saved


def _common_canvas(paths: list[Path], lifts: dict[str, int] | None = None, standing: set[str] | None = None) -> None:
    """Всички кадри (стоене, ходене, движения) на едно и също платно, стъпили на една и съща линия – иначе
    героят „подскача“ или сменя размера си. lifts: кои кадри са над земята и с колко (подскок в танца)."""
    if len(paths) < 2:
        return
    lifts = lifts or {}
    imgs = [(p, Image.open(p).convert("RGBA")) for p in paths]

    def box(im: Image.Image) -> tuple[int, int, int, int]:
        a = np.array(im)[:, :, 3]
        ys, xs = np.where(a > 12)
        if len(xs) == 0:
            return 0, 0, im.width, im.height
        return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1

    boxes = [box(im) for _, im in imgs]
    left = max((im.width // 2) - b[0] for (_, im), b in zip(imgs, boxes))       # най-много наляво от средата
    right = max(b[2] - (im.width // 2) for (_, im), b in zip(imgs, boxes))
    up = max(b[3] - b[1] + lifts.get(p.stem, 0) for (p, _), b in zip(imgs, boxes))   # най-високото, с подскока
    cw, ch = left + right + 8, up + 8          # малко въздух отгоре, долу – без отстъп
    # ръстът за мащаба на екрана: най-високият кадър от основните листове (стоене, ходене). Движенията с
    # вдигнати ръце и подскоците са по-високи от него и излизат над главата, вместо да смаляват героя.
    base = [b[3] - b[1] for (p, _), b in zip(imgs, boxes) if standing and p.stem in standing]
    if not base:
        base = [b[3] - b[1] for (p, _), b in zip(imgs, boxes) if not lifts.get(p.stem, 0)]
    meta = {"base_h": (max(base) if base else up) + 8}
    if meta["base_h"] != ch:                       # без по-високи движения платното и ръстът съвпадат
        (paths[0].parent / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    for (p, im), b in zip(imgs, boxes):
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        # средата на кадъра отива в средата на платното; най-долният му пиксел – на земята или над нея (lifts)
        canvas.paste(im, (left + 4 - im.width // 2, ch - b[3] - lifts.get(p.stem, 0)), im)
        canvas.save(p)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    who = sys.argv[1] if len(sys.argv) > 1 else "pixie"
    got = slice_all(ROOT / "art" / who)
    if not got:
        print("Няма картинки в art/. Виж art/IMAGE_PROMPTS.md.")
    for n, p in got.items():
        print(f"  {n:8s} → {p}")
