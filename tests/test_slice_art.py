"""Нарязването на картинките от ChatGPT – с изкуствени листове (бял и прозрачен фон)."""

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import slice_art  # noqa: E402


def sheet(path: Path, cols: int, rows: int, w: int, h: int, bg, heights):
    img = Image.new("RGBA", (w, h), bg)
    d = ImageDraw.Draw(img)
    cw, chh = w // cols, h // rows
    i = 0
    for r in range(rows):
        for c in range(cols):
            hh = heights[i % len(heights)]
            x0 = c * cw + cw // 2 - 60
            y1 = (r + 1) * chh - 40
            d.rounded_rectangle((x0, y1 - hh, x0 + 120, y1), 30, fill=(143, 211, 244, 255), outline=(43, 93, 138, 255), width=6)
            i += 1
    img.save(path)


def test_white_background_sheet(tmp_path):
    sheet(tmp_path / "sheet.png", 3, 2, 1536, 1024, (255, 255, 255, 255), [400, 400, 400, 380, 390, 420])
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert set(got) == {"idle", "blink", "talk", "listen", "think", "happy"}
    sizes = {Image.open(p).size for p in got.values()}
    assert len(sizes) == 1                                   # общ размер на кадрите
    a = np.array(Image.open(got["idle"]))
    assert a[0, 0, 3] == 0 and a[-1, a.shape[1] // 2, 3] > 200  # прозрачен ъгъл, героят стъпва долу


def test_transparent_walk_sheet_same_character_height(tmp_path):
    sheet(tmp_path / "sheet.png", 3, 2, 1536, 1024, (0, 0, 0, 0), [400] * 6)
    sheet(tmp_path / "walk.png", 4, 1, 1536, 512, (0, 0, 0, 0), [300] * 4)   # по-малък в оригинала
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    def char_h(p):
        a = np.array(Image.open(p))[:, :, 3]
        ys = np.where(a.max(axis=1) > 12)[0]
        return ys.max() - ys.min()
    assert abs(char_h(got["walk_0"]) - char_h(got["idle"])) <= 3


def test_no_art_is_fine(tmp_path):
    assert slice_art.slice_all(tmp_path, tmp_path / "frames") == {}


def test_real_sheet_if_present(tmp_path):
    """Истинската картинка от ChatGPT (ако я има): 6 кадъра, прозрачни ъгли, мигане/говорене подравнени с idle."""
    real = slice_art.ROOT / "art" / "sheet.png"
    if not real.exists() or not slice_art.MATTE_MODEL.exists():
        import pytest
        pytest.skip("няма картинка или модел")
    import shutil
    shutil.copy(real, tmp_path / "sheet.png")
    got = slice_art.slice_all(tmp_path, tmp_path / "frames")
    assert set(got) == {"idle", "blink", "talk", "listen", "think", "happy"}
    idle = np.array(Image.open(got["idle"]))[:, :, 3] > 128
    for n in ("blink", "talk"):
        b = np.array(Image.open(got[n]))[:, :, 3] > 128
        assert (idle & b).sum() / (idle | b).sum() > 0.93
    a = np.array(Image.open(got["idle"]))
    assert a[0, 0, 3] == 0 and a[0, -1, 3] == 0
