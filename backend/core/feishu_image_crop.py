"""A screenshot cropped in the Feishu copy, cut out of the note's own picture.

Requirement (owner, 2026-12-01): cropping a screenshot in Feishu and letting it
stay only there is not enough; the cut comes back into the note, so the md, the
PDF and the Feishu copy all show the same picture.

Read from the document as lark-cli's ``docs +fetch --detail full`` shows it:
each picture is ``<img id="..." name="..." src="<file token>"
crop="[left,top,right,bottom]" .../>``, the box as fractions of the whole
picture. A picture never cropped carries no ``crop``; the whole picture may
also be written as ``[0,0,1,1]``. Neither is a cut.

What the note keeps is a cut file of its own (``note_image_crop``): the note
line is pointed at it, so the whole picture is still there to open the cut
again from. Nothing is cut twice for the same box — the box is remembered per
document, and the same picture and pixels are the same file.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable

logger = logging.getLogger(__name__)

# A picture block as the full-detail fetch writes it.
_IMG = re.compile(r"<img\b([^>]*)/?>", re.DOTALL)
_ATTR = re.compile(r'([a-zA-Z_][\w-]*)="([^"]*)"')
# `![alt](src)` — the note's own way of writing a picture.
_NOTE_IMAGE = re.compile(r"(!\[[^\]]*\]\()([^)\s]+)(\))")
# What counts as the whole picture: a box that keeps nearly all of it.
WHOLE = 0.001


def _box(text: str | None) -> tuple[float, float, float, float] | None:
    """The box in a ``crop`` attribute, or None when it is missing, unreadable
    or the whole picture."""
    if not text:
        return None
    numbers = re.findall(r"-?\d+(?:\.\d+)?", text)
    if len(numbers) != 4:
        return None
    try:
        left, top, right, bottom = (float(number) for number in numbers)
    except ValueError:
        return None
    if not (0.0 <= left < right <= 1.0 and 0.0 <= top < bottom <= 1.0):
        return None
    if left <= WHOLE and top <= WHOLE and right >= 1.0 - WHOLE and bottom >= 1.0 - WHOLE:
        return None
    return left, top, right, bottom


def crops(document_xml: str) -> dict[str, tuple[float, float, float, float]]:
    """Each picture of the document that is cropped, by its file token."""
    found: dict[str, tuple[float, float, float, float]] = {}
    for match in _IMG.finditer(document_xml or ""):
        attributes = dict(_ATTR.findall(match.group(1)))
        token = (attributes.get("src") or "").strip()
        box = _box(attributes.get("crop"))
        if token and box is not None:
            found[token] = box
    return found


def _line_for(images: Iterable[dict], token: str) -> str | None:
    for image in images or ():
        if str(image.get("file_token") or "") == token and image.get("line"):
            return str(image["line"])
    return None


def apply(
    note: str,
    images: Iterable[dict],
    wanted: dict[str, tuple[float, float, float, float] | None],
    task_id: str,
) -> tuple[str, dict[str, list[float] | None], dict[str, str]]:
    """The note with each picture in ``wanted`` cut to its box.

    A box of None puts the whole picture back, for a crop undone in Feishu.
    ``images`` is what the push recorded: each picture's file token and the
    note line it was written as. A token the note no longer has, or a picture
    that cannot be cut, is left as it is and not reported as cut.

    Returns the note, what was cut, and the line each cut picture now reads as
    (what a later undo must be matched against, the note having changed)."""
    from backend.core import note_image_crop

    lines = note.split("\n")
    cut: dict[str, list[float] | None] = {}
    now: dict[str, str] = {}
    for token, box in wanted.items():
        line = _line_for(images, token)
        if line is None:
            continue
        picture = _NOTE_IMAGE.search(line)
        if picture is None:
            continue
        try:
            answer = note_image_crop.crop(task_id, picture.group(2), None if box is None else list(box))
        except Exception as exc:  # noqa: BLE001 - the note is better unchanged than broken
            logger.warning("picture %s of %s not cut: %s", token, task_id, exc)
            continue
        source = answer.get("url") or answer.get("file")
        if not source:
            continue
        replacement = _NOTE_IMAGE.sub(lambda m: f"{m.group(1)}{source}{m.group(3)}", line, count=1)
        for position, existing in enumerate(lines):
            if existing == line:
                lines[position] = replacement
                break
        else:
            continue
        cut[token] = None if box is None else list(box)
        now[token] = replacement
    return "\n".join(lines), cut, now
