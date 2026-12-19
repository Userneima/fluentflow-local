"""A screenshot in a note cut to the box the user drew around it.

The editor shows a screenshot, the user draws a box on it, and the page posts
that picture and the box; the answer is a picture of exactly those pixels at
the original's resolution. What a cut remembers — the picture it came from and
the box — is written beside the screenshots, so opening the cut again shows
the whole picture with the same selection, and choosing the whole picture goes
back to it without writing a file.

Decided here (``AGENTS.md``): which file a note's image reference means
(``output_folder.frame_file``), which pixels a box is, the name a cut is saved
under, and the record of where each cut came from. The note writer's own crops
(``visual_note_job.apply_crops``) are a separate flow and are not touched.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote

from backend.core import output_folder, storage_paths

# What the crops record is called, inside the task's frames folder.
RECORD_NAME = ".crops.json"
# A side shorter than this cannot be read; a picture whose own side is shorter
# still takes its whole side.
MIN_SIDE_PX = 16
# A selection that keeps nearly all of the picture is the picture.
WHOLE_AREA = 0.99

_SAVE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}

# One record write at a time: two crops finishing together would otherwise each
# read the record before the other wrote, and one entry would be lost.
_RECORD_LOCK = threading.Lock()


class NoteImageCropError(Exception):
    """A crop that cannot be made, with a message the user can read."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def describe(task_id: str, src: str) -> dict[str, Any]:
    """The picture a crop tool shows, and the box a recorded cut came from.

    ``src`` is a bare file name or this app's picture address. A ``#crop=``
    fragment is the note writer's syntax and becomes the starting box. A cut
    with a record answers with the picture it came from and the box it kept, so
    the tool opens on the whole picture.
    """
    path, name = _frame_path(task_id, src)
    fragment = _fragment_box(src)
    base_name, box = _origin(task_id, name)
    base_path = path if base_name == name else _frames_dir(task_id) / base_name
    if not base_path.is_file():
        base_name, base_path, box = name, path, None
    if box is None:
        box = fragment
    width, height = _display_size(base_path)
    return {
        "task_id": task_id,
        "file": base_name,
        "url": _url(task_id, base_name),
        "width": width,
        "height": height,
        "box": list(box) if box is not None else None,
    }


def crop(task_id: str, src: str, box: Any) -> dict[str, Any]:
    """Cut ``box`` (fractions of the whole picture) out of ``src``.

    ``box`` is None, or the whole picture, to go back to it. A cut is saved
    under a name that depends on the picture and the pixels, so the same
    selection answers with the same file and is never encoded twice.
    """
    path, name = _frame_path(task_id, src)
    base_name, _ = _origin(task_id, name)
    base_path = path if base_name == name else _frames_dir(task_id) / base_name
    if not base_path.is_file():
        base_name, base_path = name, path

    # One reading of the picture serves its size, its stamp and the cut, so a
    # picture replaced under the same name meanwhile never gets a cut and a
    # record of two different pictures (2026-12-11 extra review).
    try:
        data = base_path.read_bytes()
    except OSError as exc:
        raise NoteImageCropError("这张图片打不开，没法裁。", status_code=400) from exc
    width, height = _display_size(io.BytesIO(data))
    if box is None:
        return _restored(task_id, base_name)
    values = _numbers(box)
    if values is None:
        raise NoteImageCropError(
            "裁的选区不对：要有左上角和右下角两个点，各是 0 到 1 之间的小数，左上的两个数都要小于右下的。",
            status_code=400,
        )
    pixels = _pixels(values, width, height)
    if _is_whole(pixels, width, height):
        return _restored(task_id, base_name)
    suffix = Path(base_name).suffix.lower()
    if suffix not in _SAVE_FORMATS:
        raise NoteImageCropError(_unsupported(suffix), status_code=400)

    stamp = _stamp(data)
    target_name = _cut_name(base_name, pixels, stamp)
    target = _frames_dir(task_id) / target_name
    # A second request can arrive before the first image has a record.
    # Keep the check and publication together so it reuses the finished cut.
    with _RECORD_LOCK:
        records = _records(task_id)
        record = records.get(target_name)
        if not target.is_file() or not record or record.get("stamp") != stamp:
            _encode(io.BytesIO(data), pixels, target, suffix)
            _remember(task_id, target_name, base_name, pixels, width, height, stamp, records)
    return {"ok": True, "file": target_name, "url": _url(task_id, target_name)}


# ── what the note or the page points at ─────────────────────────────────────


def _frames_dir(task_id: str) -> Path:
    return storage_paths._artifact_storage_dir() / str(task_id) / "frames"


def _url(task_id: str, name: str) -> str:
    return f"/jobs/{task_id}/artifacts/frame?file={quote(name, safe='')}"


def _frame_path(task_id: str, src: Any) -> tuple[Path, str]:
    address, _ = _address(src)
    found = output_folder.frame_file(task_id, address) if address else None
    if found is None:
        raise NoteImageCropError("找不到这张截图，它可能已经被删除，或者不属于这个任务。", status_code=404)
    return found, found.name


def _address(src: Any) -> tuple[str, str]:
    """The reference without its ``#`` fragment, and the fragment."""
    if not isinstance(src, str) or not src.strip():
        raise NoteImageCropError("没有给出要裁的图片。", status_code=400)
    address, _, fragment = src.strip().partition("#")
    return address, fragment


def _fragment_box(src: Any) -> tuple[float, float, float, float] | None:
    _, fragment = _address(src)
    if not fragment.startswith("crop="):
        return None
    parts = fragment[len("crop="):].split(",")
    if len(parts) != 4:
        return None
    try:
        values = [float(part) for part in parts]
    except ValueError:
        return None
    return _numbers(values)


def _numbers(box: Any) -> tuple[float, float, float, float] | None:
    """The four fractions of a box, or None when they are not a box."""
    if isinstance(box, (str, bytes)) or not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    values: list[float] = []
    for value in box:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if not math.isfinite(number):
            return None
        values.append(number)
    x0, y0, x1, y1 = values
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        return None
    return x0, y0, x1, y1


def _display_size(path: Path | io.BytesIO) -> tuple[int, int]:
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as picture:
            return ImageOps.exif_transpose(picture).size
    except (OSError, ValueError, SyntaxError) as exc:
        raise NoteImageCropError("这张图片打不开，没法裁。", status_code=400) from exc


def _pixels(
    box: tuple[float, float, float, float], width: int, height: int
) -> tuple[int, int, int, int]:
    left, top, right, bottom = (
        round(box[0] * width), round(box[1] * height), round(box[2] * width), round(box[3] * height),
    )
    if right - left < min(MIN_SIDE_PX, width) or bottom - top < min(MIN_SIDE_PX, height):
        raise NoteImageCropError(f"选区太小了，宽和高都至少要 {MIN_SIDE_PX} 像素。", status_code=400)
    return left, top, right, bottom


def _is_whole(pixels: tuple[int, int, int, int], width: int, height: int) -> bool:
    left, top, right, bottom = pixels
    if pixels == (0, 0, width, height):
        return True
    return (right - left) * (bottom - top) >= WHOLE_AREA * width * height


def _unsupported(suffix: str) -> str:
    if suffix == ".gif":
        return "这张图是 GIF 动图，不能裁。能裁的是 JPEG、PNG 和 WebP 的图。"
    kind = suffix.lstrip(".").upper() or "这种"
    return f"这张图是 {kind} 格式，不能裁。能裁的是 JPEG、PNG 和 WebP 的图。"


def _restored(task_id: str, base_name: str) -> dict[str, Any]:
    return {"ok": True, "file": base_name, "url": _url(task_id, base_name)}


# ── cutting and saving ──────────────────────────────────────────────────────


def _cut_name(base_name: str, pixels: tuple[int, int, int, int], stamp: str) -> str:
    """The picture a box is saved as: the same picture and the same pixels,
    the same file. A picture replaced under the same name gets a cut of a new
    name, so an output folder, PDF or Feishu document that copied the old cut
    by name is never left showing it (2026-12-11 extra review)."""
    stem, suffix = os.path.splitext(base_name)
    key = f"{base_name}:{pixels[0]},{pixels[1]},{pixels[2]},{pixels[3]}:{stamp}"
    digest = hashlib.sha1(key.encode()).hexdigest()[:8]
    return f"{stem}_crop_{digest}{suffix}"


def _encode(source: io.BytesIO, pixels: tuple[int, int, int, int], target: Path, suffix: str) -> None:
    from PIL import Image, ImageOps

    fmt = _SAVE_FORMATS[suffix]
    with Image.open(source) as picture:
        region = ImageOps.exif_transpose(picture).crop(pixels)
        if fmt == "JPEG":
            region = region.convert("RGB")
            options = {"format": fmt, "quality": 92}
        elif fmt == "PNG":
            # PNG keeps transparency: a palette or alpha picture is saved as it is.
            if region.mode not in ("1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"):
                region = region.convert("RGBA")
            options = {"format": fmt}
        else:
            if region.mode not in ("RGB", "RGBA"):
                transparent = "A" in region.mode or "transparency" in region.info
                region = region.convert("RGBA" if transparent else "RGB")
            options = {"format": fmt, "quality": 92}
        _write_atomic(target, lambda temp: region.save(temp, **options))


def _write_atomic(target: Path, write) -> None:
    """Write beside the target and put it in place, so a request that fails or
    two arriving together never leave half a file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    os.close(handle)
    temp = Path(temp_name)
    try:
        write(temp)
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


# ── what each cut came from ─────────────────────────────────────────────────


def _origin(task_id: str, name: str) -> tuple[str, tuple[float, float, float, float] | None]:
    with _RECORD_LOCK:
        entry = _records(task_id).get(name)
    if entry is None:
        return name, None
    return entry["base"], entry["box"]


def _stamp(data: bytes) -> str:
    """Which version of a picture this is: a digest of its bytes. Size and
    modification time are not enough: a picture restored from a backup or
    copied with ``cp -p`` keeps both while showing something else."""
    return hashlib.sha256(data).hexdigest()


def _records(task_id: str) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads((_frames_dir(task_id) / RECORD_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    found: dict[str, dict[str, Any]] = {}
    for name, entry in data.items():
        if not isinstance(name, str) or not _plain_name(name) or not isinstance(entry, dict):
            continue
        base = entry.get("base")
        box = _numbers(entry.get("box"))
        stamp = entry.get("stamp")
        if not isinstance(stamp, str):
            stamp = None
        if isinstance(base, str) and _plain_name(base) and box is not None:
            found[name] = {"base": base, "box": box, "stamp": stamp}
    return found


def _remember(
    task_id: str,
    name: str,
    base_name: str,
    pixels: tuple[int, int, int, int],
    width: int,
    height: int,
    stamp: str,
    records: dict[str, dict[str, Any]],
) -> None:
    box = [
        round(pixels[0] / width, 4),
        round(pixels[1] / height, 4),
        round(pixels[2] / width, 4),
        round(pixels[3] / height, 4),
    ]
    records[name] = {"base": base_name, "box": box, "stamp": stamp}
    path = _frames_dir(task_id) / RECORD_NAME
    text = json.dumps(records, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _write_atomic(path, lambda temp: temp.write_text(text, encoding="utf-8"))


def _plain_name(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name
