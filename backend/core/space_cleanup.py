"""What a quiet task gives back to the disk once its cut is safe on disk.

The owner's rule, 2026-12-15 (decision 6.135): the recording before the cut
may go, as far as the copy a link download put into its output folder; the
screenshots the note uses stay, the others go. The recordings in the owner's
own folders (read in place) are never touched, and nothing goes from a task
without a verified cut: the cut is what still plays afterwards.

``history_retention`` decides when a task is due and records what was done;
this module only says which files and removes them.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from backend.core.storage_cleanup import remove_tree
from backend.core.storage_paths import _artifact_storage_dir, find_source_file

logger = logging.getLogger(__name__)

PLAYBACK_AUDIO_KINDS = ("playback_audio", "playback_audio_enhanced")
_CROP = re.compile(r"^(?P<base>.+)_crop_[0-9a-f]+(?P<ext>\.[A-Za-z0-9]+)$")
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
_WORK_LISTS = {"frames_sent", "frames_opened"}


def _size(path: Path) -> int:
    try:
        return path.stat().st_size if path.stat().st_nlink <= 1 else 0
    except OSError:
        return 0


def plays_cut(result: dict[str, Any]) -> bool:
    """Whether the editor plays the cut for this task, the same test as the
    page's ``editor-helpers.playbackMediaChoice``: a transcript made from the
    original (cut by hand afterwards) plays the original, which must stay."""
    return "debreath_media" in (str(result.get("transcript_media") or ""), str(result.get("playback_media_kind") or ""))


def link_folder_original(task_id: str, job: dict[str, Any]) -> Path | None:
    """The original a link download left in its output folder, when it is
    provably FluentFlow's download: the same file (one inode) as the task's
    own copy, under the link output root, with the cut delivered beside it."""
    from backend.core.output_folder import RESULT_KEY, link_root

    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    recorded = str(metadata.get("kept_original_path") or "").strip()
    own = find_source_file(task_id)
    folder = result.get(RESULT_KEY) if isinstance(result.get(RESULT_KEY), dict) else {}
    cut = str(folder.get("cut_path") or "").strip()
    if not recorded or own is None or not cut:
        return None
    kept = Path(recorded).expanduser()
    try:
        if not (kept.is_file() and Path(cut).is_file() and os.path.samefile(kept, own)):
            return None
        if link_root().resolve() not in kept.resolve().parents:
            return None
    except OSError:
        return None
    return kept


def remove_link_folder_original(path: Path) -> bool:
    """Delete the link download's original from the owner's output folder.

    The one deletion outside FluentFlow's own storage, so it is narrow:
    only a path :func:`link_folder_original` returned, and only a file."""
    try:
        path.unlink()
        return True
    except OSError as exc:
        logger.warning("link original not removed: %s (%s)", path, exc)
        return False


def playback_audio_files(task_id: str, result: dict[str, Any], cut: Path) -> dict[str, Path]:
    """The whole uncut audio kept for playback, when the cut is a video:
    for an audio task the cut is itself audio and the kept one is not a
    leftover of a deleted original in the same way, so it stays."""
    if cut.suffix.lower() in {".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg", ".opus"}:
        return {}
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    found: dict[str, Path] = {}
    root = _artifact_storage_dir() / task_id
    for kind in PLAYBACK_AUDIO_KINDS:
        record = artifacts.get(kind)
        name = str(record.get("filename") or "") if isinstance(record, dict) else ""
        if name and (root / name).is_file():
            found[kind] = root / name
    return found


def _texts_naming_frames(task_id: str, result: dict[str, Any]) -> str:
    from backend.core.output_folder import RESULT_KEY

    # The lists of every frame extracted, sent to or opened by the writer
    # name them all; they record the work, not what the note uses.
    kept = {k: v for k, v in result.items() if k != "frame_artifacts"}
    if isinstance(kept.get("visual_note"), dict):
        kept["visual_note"] = {k: v for k, v in kept["visual_note"].items() if k not in _WORK_LISTS}
    parts = [json.dumps(kept, ensure_ascii=False)]
    root = _artifact_storage_dir() / task_id
    folder = result.get(RESULT_KEY) if isinstance(result.get(RESULT_KEY), dict) else {}
    places = [root]
    if folder.get("path"):
        places.append(Path(str(folder["path"])))
    for place in places:
        if not place.is_dir():
            continue
        for path in place.rglob("*"):
            if path.suffix.lower() in {".md", ".json"} and path.is_file():
                try:
                    parts.append(path.read_text(encoding="utf-8", errors="ignore"))
                except OSError:
                    continue
    return "\n".join(parts)


def unused_frames(task_id: str, result: dict[str, Any]) -> list[Path]:
    """Screenshots in the task's ``frames/`` that nothing names: not the note,
    any stored answer or version, the task's own md and json, nor the output
    folder (its history versions included). A crop that is used keeps the
    frame it was cut from, which a later re-crop needs."""
    frames = _artifact_storage_dir() / task_id / "frames"
    if not frames.is_dir():
        return []
    images = [p for p in frames.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES]
    if not images:
        return []
    text = _texts_naming_frames(task_id, result)
    used = {p.name for p in images if p.name in text}
    for name in list(used):
        crop = _CROP.match(name)
        if crop:
            used.add(f"{crop.group('base')}{crop.group('ext')}")
    return [p for p in images if p.name not in used]


def remove_files(paths: list[Path]) -> tuple[list[str], int]:
    removed: list[str] = []
    freed = 0
    for path in paths:
        size = _size(path)
        if remove_tree(path):
            removed.append(str(path))
            freed += size
    return removed, freed
