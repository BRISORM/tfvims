"""Unit tests for `src/visuals.py`, `src/cava.py`, and `src/ascii.py` compatibility."""

from __future__ import annotations

import ast
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
from PIL import Image
import pytest

from src import ascii as ascii_art
from src.cava import Cava
from src.paths import config_dir, visuals_cache_dir
from src import visuals


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "config"
    cache = tmp_path / "cache"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    return tmp_path


def test_visuals_has_zero_textual_imports() -> None:
    source = Path(visuals.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("textual")
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("textual")


def test_transparent_gif_rgba_compositing_and_disposal(tmp_path: Path) -> None:
    gif_path = tmp_path / "anim.gif"

    # Frame 0: red square at top-left, transparent elsewhere, disposal=1 (keep)
    f0 = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    for y in range(4, 12):
        for x in range(4, 12):
            f0.putpixel((x, y), (255, 0, 0, 255))

    # Frame 1: blue square at bottom-right, transparent elsewhere, disposal=2 (restore bg)
    f1 = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    for y in range(20, 28):
        for x in range(20, 28):
            f1.putpixel((x, y), (0, 0, 255, 255))

    # Frame 2: green square at center; since frame 1 had disposal=2, previous canvas was cleared
    f2 = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    for y in range(12, 20):
        for x in range(12, 20):
            f2.putpixel((x, y), (0, 255, 0, 255))

    f0.save(
        gif_path,
        save_all=True,
        append_images=[f1, f2],
        duration=[10, 60, 120],
        disposal=[1, 2, 1],
        loop=0,
    )

    asset = visuals.load_visual(str(gif_path))
    assert len(asset.frames) == 3
    assert asset.durations_ms == [20, 60, 120]  # 10ms clamped to min 20ms
    assert all(f.mode == "RGB" and f.size == (32, 32) for f in asset.frames)

    # Frame 1 should retain frame 0's red square AND show frame 1's blue square
    assert asset.frames[1].getpixel((8, 8))[0] > 200
    assert asset.frames[1].getpixel((24, 24))[2] > 200

    # Frame 2 should have green center, and frame 1's blue square cleared by disposal=2
    assert asset.frames[2].getpixel((16, 16))[1] > 200
    assert asset.frames[2].getpixel((24, 24)) == (0, 0, 0)


def test_frame_cap_and_square_crop_resize(tmp_path: Path) -> None:
    gif_path = tmp_path / "long.gif"
    raw_frames = []
    for i in range(220):
        img = Image.new("RGB", (320, 280), (i % 256, (i * 2) % 256, 50))
        raw_frames.append(img)
    raw_frames[0].save(gif_path, save_all=True, append_images=raw_frames[1:], duration=30, loop=0)

    asset = visuals.load_visual(str(gif_path))
    assert len(asset.frames) <= visuals.MAX_FRAMES
    assert len(asset.frames) == visuals.MAX_FRAMES
    assert len(asset.durations_ms) == len(asset.frames)
    assert all(d >= visuals.MIN_DURATION_MS for d in asset.durations_ms)
    assert all(f.size == (visuals.MAX_DIM, visuals.MAX_DIM) and f.mode == "RGB" for f in asset.frames)


def test_disk_cache_hit_and_corrupt_self_healing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    img_path = tmp_path / "cover.png"
    Image.new("RGB", (128, 128), (12, 34, 56)).save(img_path)

    asset1 = visuals.load_visual(str(img_path))
    npz_files = list(Path(visuals_cache_dir()).glob("*.npz"))
    assert len(npz_files) == 1

    # Second load must hit disk cache without calling _decode_visual
    monkeypatch.setattr(visuals, "_decode_visual", MagicMock(side_effect=AssertionError("should use cache")))
    asset2 = visuals.load_visual(str(img_path))
    assert len(asset2.frames) == len(asset1.frames) == 1
    assert asset2.frames[0].getpixel((64, 64)) == (12, 34, 56)

    # Corrupt the .npz file and restore _decode_visual -> should self-heal
    npz_files[0].write_bytes(b"corrupt-npz-payload")
    monkeypatch.undo()
    asset3 = visuals.load_visual(str(img_path))
    assert len(asset3.frames) == 1
    assert asset3.frames[0].getpixel((64, 64)) == (12, 34, 56)
    assert npz_files[0].exists()


def test_cache_lru_eviction(tmp_path: Path) -> None:
    cache_dir = Path(visuals_cache_dir())
    for i in range(visuals.CACHE_MAX_ENTRIES + 4):
        p = tmp_path / f"img_{i}.png"
        Image.new("RGB", (16, 16), (i, 10, 20)).save(p)
        visuals.load_visual(str(p))
        time.sleep(0.002)

    npz_files = list(cache_dir.glob("*.npz"))
    assert len(npz_files) <= visuals.CACHE_MAX_ENTRIES


def test_import_find_and_clear_custom_cover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    png_src = home / "pic.png"
    Image.new("RGB", (64, 64), (200, 100, 50)).save(png_src)

    assert visuals.find_custom_cover() is None
    dest1 = visuals.import_custom_cover("~/pic.png")
    assert dest1 == os.path.join(config_dir(), "custom_cover.png")
    assert os.path.isfile(dest1)
    assert visuals.find_custom_cover() == dest1

    # Importing a .gif removes prior custom_cover.png
    gif_src = home / "anim.gif"
    Image.new("RGB", (64, 64), (10, 200, 10)).save(gif_src)
    dest2 = visuals.import_custom_cover(str(gif_src))
    assert dest2 == os.path.join(config_dir(), "custom_cover.gif")
    assert not os.path.exists(dest1)
    assert visuals.find_custom_cover() == dest2

    visuals.clear_custom_cover()
    assert visuals.find_custom_cover() is None


def test_import_custom_cover_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        visuals.import_custom_cover(str(tmp_path / "missing.png"))

    bad_ext = tmp_path / "bad.bmp"
    Image.new("RGB", (16, 16)).save(bad_ext)
    with pytest.raises(ValueError):
        visuals.import_custom_cover(str(bad_ext))

    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not a png")
    with pytest.raises(ValueError):
        visuals.import_custom_cover(str(corrupt))

    oversized = tmp_path / "huge.png"
    with open(oversized, "wb") as fh:
        fh.truncate(visuals.MAX_FILE_BYTES + 1)
    with pytest.raises(ValueError):
        visuals.import_custom_cover(str(oversized))


@pytest.mark.parametrize("fps", [24, 60])
def test_cava_framerate_config_generation(fps: int, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, str] = {}

    class DummyProc:
        def __init__(self, cmd: list[str], **kwargs: object) -> None:
            self.stdout = None
            captured["cfg"] = Path(cmd[2]).read_text(encoding="utf-8")

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float = 1.0) -> None:
            pass

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/cava")
    monkeypatch.setattr("subprocess.Popen", lambda cmd, **kw: DummyProc(cmd, **kw))
    monkeypatch.setattr(Cava, "_read", lambda self: None)

    cava = Cava(bars=128, framerate=fps)
    assert cava.start() is True
    try:
        assert "bars = 128" in captured["cfg"]
        assert f"framerate = {fps}" in captured["cfg"]
    finally:
        cava.stop()


def test_ascii_backwards_compatibility(tmp_path: Path) -> None:
    assert ascii_art.ART_MODES == ("ascii", "blocks", "braille", "hd")
    assert callable(ascii_art.fetch_image)
    img_path = tmp_path / "tile.png"
    Image.new("RGB", (64, 64), (100, 150, 200)).save(img_path)
    asset = visuals.load_visual(str(img_path))

    strips = ascii_art.render_cover_strips(asset.frames[0], box_w=20, box_h=10, art_mode="hd")
    assert len(strips) == 10
    vinyl = ascii_art.render_vinyl_strips(20, 10, 0.5, "#ff00ff", "#00ffff", "#ffffff")
    assert len(vinyl) == 10
