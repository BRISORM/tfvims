"""Local image and animated GIF/WebP visual loader with disk caching (zero Textual imports)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import tempfile
from typing import Iterable

import numpy as np
from PIL import Image, ImageOps, ImageSequence

from src.paths import config_dir, visuals_cache_dir

CACHE_SCHEMA_VERSION = 1
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_DIM = 256
MAX_FRAMES = 180
MIN_DURATION_MS = 20
DEFAULT_DURATION_MS = 100
CACHE_MAX_BYTES = 150 * 1024 * 1024
CACHE_MAX_ENTRIES = 24

SUPPORTED_EXTENSIONS = (".gif", ".webp", ".png", ".jpg", ".jpeg")
_CUSTOM_COVER_STEM = "custom_cover"


@dataclass
class VisualAsset:
    """Normalized square-cropped RGB frames and per-frame durations."""

    frames: list[Image.Image]
    durations_ms: list[int]
    source_path: str


def _validate_local_image(path: str) -> str:
    """Expand `~`, verify existence, size <= 25 MB, extension, and Pillow readability."""
    expanded = os.path.expanduser(path)
    if not os.path.isfile(expanded):
        raise ValueError(f"Visual file not found: {path}")

    ext = os.path.splitext(expanded)[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported visual format {ext!r}; expected one of {SUPPORTED_EXTENSIONS}")

    try:
        size = os.path.getsize(expanded)
    except OSError as exc:
        raise ValueError(f"Cannot stat visual file {path}: {exc}") from exc

    if size <= 0 or size > MAX_FILE_BYTES:
        raise ValueError(f"Visual file size {size} bytes exceeds limit ({MAX_FILE_BYTES} bytes)")

    try:
        with Image.open(expanded) as im:
            im.verify()
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Unreadable or corrupt image file {path}: {exc}") from exc

    return expanded


def _iter_custom_cover_paths(cfg_dir: str) -> Iterable[str]:
    if not os.path.isdir(cfg_dir):
        return []
    matches: list[str] = []
    for ext in SUPPORTED_EXTENSIONS:
        candidate = os.path.join(cfg_dir, f"{_CUSTOM_COVER_STEM}{ext}")
        if os.path.isfile(candidate):
            matches.append(candidate)
    return matches


def find_custom_cover() -> str | None:
    """Return the active `custom_cover.<ext>` path in `config_dir()`, if any."""
    for candidate in _iter_custom_cover_paths(config_dir()):
        return candidate
    return None


def clear_custom_cover() -> None:
    """Remove any `custom_cover.*` files from `config_dir()`."""
    for candidate in _iter_custom_cover_paths(config_dir()):
        try:
            os.unlink(candidate)
        except OSError:
            pass


def import_custom_cover(src_path: str) -> str:
    """Validate and atomically copy a local image/GIF into `config_dir()/custom_cover.<ext>`."""
    expanded = _validate_local_image(src_path)
    ext = os.path.splitext(expanded)[1].lower()

    dst_dir = config_dir()
    os.makedirs(dst_dir, exist_ok=True)
    dst_path = os.path.join(dst_dir, f"{_CUSTOM_COVER_STEM}{ext}")

    fd, tmp_path = tempfile.mkstemp(prefix=f"{_CUSTOM_COVER_STEM}.", suffix=".tmp", dir=dst_dir)
    try:
        with os.fdopen(fd, "wb") as dst_fh, open(expanded, "rb") as src_fh:
            while True:
                chunk = src_fh.read(1024 * 1024)
                if not chunk:
                    break
                dst_fh.write(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        os.replace(tmp_path, dst_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    for old_path in _iter_custom_cover_paths(dst_dir):
        if os.path.abspath(old_path) != os.path.abspath(dst_path):
            try:
                os.unlink(old_path)
            except OSError:
                pass

    return dst_path


def _square_crop_and_scale(img: Image.Image) -> Image.Image:
    w, h = img.size
    side = min(w, h)
    x0 = (w - side) // 2
    y0 = (h - side) // 2
    cropped = img.crop((x0, y0, x0 + side, y0 + side))
    if side > MAX_DIM:
        cropped = cropped.resize((MAX_DIM, MAX_DIM), Image.Resampling.LANCZOS)
    return cropped


def _composite_to_rgb(canvas: Image.Image) -> Image.Image:
    """Flatten RGBA canvas onto black RGB so transparent pixels stay black (transparent in TUI)."""
    bg = Image.new("RGB", canvas.size, (0, 0, 0))
    bg.paste(canvas, mask=canvas.getchannel("A"))
    return bg


def _subsample_frames(
    frames: list[Image.Image], durations_ms: list[int]
) -> tuple[list[Image.Image], list[int]]:
    n = len(frames)
    if n <= MAX_FRAMES:
        return frames, durations_ms

    indices = [int(i * n / MAX_FRAMES) for i in range(MAX_FRAMES)]
    sampled_frames: list[Image.Image] = []
    sampled_durations: list[int] = []
    for k, idx in enumerate(indices):
        next_idx = indices[k + 1] if k + 1 < len(indices) else n
        bucket_dur = sum(durations_ms[idx:next_idx])
        sampled_frames.append(frames[idx])
        sampled_durations.append(max(MIN_DURATION_MS, bucket_dur))
    return sampled_frames, sampled_durations


def _decode_visual(path: str) -> VisualAsset:
    """Decode static or animated image with proper RGBA disposal compositing."""
    frames: list[Image.Image] = []
    durations_ms: list[int] = []

    with Image.open(path) as im:
        is_animated = getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1
        if not is_animated:
            transposed = ImageOps.exif_transpose(im)
            rgba = transposed.convert("RGBA")
            rgb = _composite_to_rgb(rgba)
            frames.append(_square_crop_and_scale(rgb))
            durations_ms.append(DEFAULT_DURATION_MS)
            return VisualAsset(frames=frames, durations_ms=durations_ms, source_path=path)

        canvas = Image.new("RGBA", im.size, (0, 0, 0, 0))
        for frame in ImageSequence.Iterator(im):
            disposal = getattr(frame, "disposal_method", frame.info.get("disposal", 0))
            prev_canvas = canvas.copy() if disposal == 3 else None

            rgba = frame.convert("RGBA")
            if rgba.size != canvas.size:
                layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
                layer.paste(rgba, (0, 0))
                rgba = layer

            canvas = Image.alpha_composite(canvas, rgba)
            rgb = _composite_to_rgb(canvas)
            frames.append(_square_crop_and_scale(rgb))

            raw_dur = frame.info.get("duration", DEFAULT_DURATION_MS)
            try:
                dur = int(raw_dur) if raw_dur is not None else DEFAULT_DURATION_MS
            except (TypeError, ValueError):
                dur = DEFAULT_DURATION_MS
            if dur <= 0:
                dur = DEFAULT_DURATION_MS
            durations_ms.append(max(MIN_DURATION_MS, dur))

            if disposal == 2:
                extent = getattr(frame, "dispose_extent", None)
                if extent:
                    canvas.paste((0, 0, 0, 0), extent)
                else:
                    canvas = Image.new("RGBA", im.size, (0, 0, 0, 0))
            elif disposal == 3 and prev_canvas is not None:
                canvas = prev_canvas

    if not frames:
        raise ValueError(f"No frames decoded from visual file: {path}")

    frames, durations_ms = _subsample_frames(frames, durations_ms)
    return VisualAsset(frames=frames, durations_ms=durations_ms, source_path=path)


def _cache_key(path: str, mtime_ns: int, size: int) -> str:
    payload = f"{CACHE_SCHEMA_VERSION}:{os.path.abspath(path)}:{mtime_ns}:{size}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _try_load_cache(cache_path: str, source_path: str) -> VisualAsset | None:
    if not os.path.isfile(cache_path):
        return None
    try:
        with np.load(cache_path, allow_pickle=False) as data:
            schema = int(data["schema_version"])
            if schema != CACHE_SCHEMA_VERSION:
                raise ValueError("Cache schema mismatch")
            frames_arr = data["frames"]
            durations_arr = data["durations_ms"]

            if (
                frames_arr.ndim != 4
                or frames_arr.dtype != np.uint8
                or frames_arr.shape[0] < 1
                or frames_arr.shape[0] > MAX_FRAMES
                or frames_arr.shape[1] != frames_arr.shape[2]
                or frames_arr.shape[1] > MAX_DIM
                or frames_arr.shape[3] != 3
            ):
                raise ValueError("Invalid cached frames shape/dtype")

            if durations_arr.ndim != 1 or len(durations_arr) != frames_arr.shape[0]:
                raise ValueError("Invalid cached durations_ms")

            frames = [Image.fromarray(frames_arr[i], mode="RGB") for i in range(frames_arr.shape[0])]
            durations_ms = [max(MIN_DURATION_MS, int(d)) for d in durations_arr.tolist()]

        try:
            os.utime(cache_path, None)
        except OSError:
            pass
        return VisualAsset(frames=frames, durations_ms=durations_ms, source_path=source_path)
    except Exception:  # noqa: BLE001
        try:
            os.unlink(cache_path)
        except OSError:
            pass
        return None


def _save_cache(cache_path: str, asset: VisualAsset) -> None:
    cache_dir = os.path.dirname(cache_path)
    os.makedirs(cache_dir, exist_ok=True)

    frames_arr = np.stack([np.asarray(f, dtype=np.uint8) for f in asset.frames], axis=0)
    durations_arr = np.asarray(asset.durations_ms, dtype=np.int32)
    schema_arr = np.asarray(CACHE_SCHEMA_VERSION, dtype=np.int32)

    fd, tmp_path = tempfile.mkstemp(prefix="visual-", suffix=".tmp", dir=cache_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            np.savez_compressed(
                fh,
                schema_version=schema_arr,
                frames=frames_arr,
                durations_ms=durations_arr,
            )
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, cache_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _evict_cache(cache_dir: str, keep_path: str | None = None) -> None:
    if not os.path.isdir(cache_dir):
        return
    entries: list[tuple[float, int, str]] = []
    total_bytes = 0
    for name in os.listdir(cache_dir):
        if not name.endswith(".npz"):
            continue
        full = os.path.join(cache_dir, name)
        try:
            st = os.stat(full)
        except OSError:
            continue
        entries.append((st.st_mtime, st.st_size, full))
        total_bytes += st.st_size

    if len(entries) <= CACHE_MAX_ENTRIES and total_bytes <= CACHE_MAX_BYTES:
        return

    entries.sort(key=lambda item: item[0])
    count = len(entries)
    for _, size, full in entries:
        if count <= CACHE_MAX_ENTRIES and total_bytes <= CACHE_MAX_BYTES:
            break
        if keep_path and os.path.abspath(full) == os.path.abspath(keep_path):
            continue
        try:
            os.unlink(full)
            total_bytes -= size
            count -= 1
        except OSError:
            pass


def load_visual(path: str) -> VisualAsset:
    """Load and normalize a local image/GIF, using disk-cached `.npz` frames."""
    expanded = _validate_local_image(path)
    st = os.stat(expanded)
    key = _cache_key(expanded, st.st_mtime_ns, st.st_size)
    cache_dir = visuals_cache_dir()
    cache_path = os.path.join(cache_dir, f"{key}.npz")

    cached = _try_load_cache(cache_path, expanded)
    if cached is not None:
        return cached

    asset = _decode_visual(expanded)
    _save_cache(cache_path, asset)
    _evict_cache(cache_dir, keep_path=cache_path)
    return asset
