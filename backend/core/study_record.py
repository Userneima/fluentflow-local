"""Marking a task's note as studied, and what that tells the note's writer.

Requirement (owner, 2026-11-25): what he does while studying a note counts as
feedback his agent can learn from. When he finishes a lesson he clicks 学完了;
the task leaves the pinned ones (pinned means 正在学) and goes into the 学完的
list, grouped by the folder its recording came from. The page stopped asking
whether the note was 好用, 有错 or 有漏 (owner, 2026-12-01: the changes are
the signal); a verdict is still recorded when he says one in words and his
agent passes it to ``mark_studied``.

At that click the changes he made to the note since it was last written whole
(edits on the page, in Obsidian, pulled back from Feishu, or words an agent
changed at his request) are put into a study record beside the note feedback
(``note_feedback``). A note studied without changes is recorded too: it says
the note needed none. This runs once, on his click, so it is not the product
watching his edits in the background (decision 5.38).

Whether an edit is a corrected fact, a thought of his own or a problem with
how notes are written is a judgement about meaning, left to the agent reading
the record; nothing here sorts the edits.

Stored on the task as ``metadata.studied`` (``STUDIED_KEY``): when, the
verdict, the course (the recording's folder name) and the id of its record.
Set only through ``mark``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend.core import (
    job_store, note_changes, note_feedback, note_versions, original_locator, output_folder, test_copy,
)

logger = logging.getLogger(__name__)

STUDIED_KEY = "studied"
# When the mark last changed, either direction; the phone's page keeps its own
# time beside this one and the newer change wins (``study_page``). Kept at
# millisecond precision, as the page keeps it, so the two compare one value.
STUDIED_CHANGED_KEY = "studied_changed_at"
# The mark a 取消学完 from the phone took back, kept with its study record: a
# later 学完了 restores the verdict he gave. Only his own unmark here deletes it.
STUDIED_PREVIOUS_KEY = "studied_previous"
VERDICTS = ("good", "wrong", "missing")
VERDICT_LABELS = {"good": "好用", "wrong": "有错", "missing": "有漏"}
# Tasks with no recording on this machine (a link, an upload) are grouped here.
NO_FOLDER = "链接和上传"

# Writers that change some words of a note someone already had: the owner on
# the page, in Obsidian or in Feishu, or an agent changing words he asked for.
# Every other writer (a note generated, written by an agent, rewritten,
# restored, times put back) writes the whole note, which is where his changes
# are counted from.
EDITS = (note_versions.WEB_EDIT, note_versions.OBSIDIAN, note_versions.FEISHU_PULL, note_versions.AGENT_EDIT)


# A screenshot is linked one way in the md beside the recording (过程文件/截图/…)
# and another in the task's note (/jobs/<id>/artifacts/frame?file=…); the md's
# kept versions use the first. Both are written as the file name before
# comparing, so the link's form is not counted as his change (seen on a copy
# of real notes edited in Obsidian, 2026-11-25).
_SCREENSHOT = re.compile(r"\]\((?:过程文件/截图/|/jobs/[^/)\s]+/artifacts/frame\?file=)([^)#&\s]+)[^)]*\)")


def _comparable(note: str) -> str:
    return _SCREENSHOT.sub(r"](截图/\1)", note)


# The note as last written whole, and which edits came after it, beside the
# change log in 过程文件 (for a note with no folder, in the task's own
# storage). Kept when the note is saved, not found later in 历史版本: an edit
# on the page keeps its version only when the folder catches up about a minute
# later, and a note with no folder keeps none (found on a test copy,
# 2026-11-25).
WRITTEN_FILE = "写成时的笔记.md"
EDITS_FILE = "写成后的改动.json"


def _written_paths(task_id: str, result: dict[str, Any]) -> tuple[Path, Path]:
    """Where they are, moved first from the task's own storage when the note
    was written there before its folder was set up (an edit can come in
    before the folder catches up)."""
    process = note_changes.path_for(task_id, result).parent
    paths = process / WRITTEN_FILE, process / EDITS_FILE
    early = note_changes.path_for(task_id, {}).parent
    if early != process and not paths[0].is_file() and (early / WRITTEN_FILE).is_file():
        try:
            process.mkdir(parents=True, exist_ok=True)
            for name, path in zip((WRITTEN_FILE, EDITS_FILE), paths):
                if (early / name).is_file():
                    shutil.move(str(early / name), str(path))
        except OSError as exc:
            logger.warning("written note of %s not moved to its folder: %s", task_id, exc)
    return paths


def _replace(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _on_result_saved(task_id: str, before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
    old = str((before or {}).get("summary_markdown") or "")
    new = str((after or {}).get("summary_markdown") or "")
    by = note_versions.changed_by(after)
    if not new.strip() or old == new or by is None or not test_copy.writable(task_id):
        return
    written, edits = _written_paths(task_id, after or {})
    try:
        if by not in EDITS:
            _replace(written, new)
            edits.unlink(missing_ok=True)
            return
        counts: dict[str, int] = {}
        if not written.is_file():
            # Written before this was kept (or by a save that told no
            # listener). When the note before this edit was written whole, it
            # is the note as written; when it was itself an edit (made before
            # 2026-11-25), the note as written is found in 历史版本, or not
            # at all, and then nothing is kept: the study record says it
            # cannot tell rather than leave the earlier edits out.
            if note_versions.changed_by(before) not in EDITS:
                if not old.strip():
                    return
                _replace(written, old)
            else:
                found = _from_history(task_id, before or {})
                if found is None:
                    return
                _replace(written, found[0])
                counts = found[1]
        else:
            try:
                counts = json.loads(edits.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                counts = {}
        label = note_versions.BY_LABELS[by]
        counts[label] = int(counts.get(label) or 0) + 1
        _replace(edits, json.dumps(counts, ensure_ascii=False))
    except OSError as exc:  # the save stands; the study record falls back to 历史版本
        logger.warning("written note of %s not kept: %s", task_id, exc)


job_store.add_result_listener(_on_result_saved)


class StudyError(ValueError):
    pass


def studied_of(job: dict[str, Any] | None) -> dict[str, Any] | None:
    """The user's 学完了 mark on a task (``metadata.studied``), or None.

    The one reading of the key, for the page's own list
    (``frontend/src/lib/jobMappers.js``, ``studiedOf``) and for agents
    (``backend/core/task_records.py``).
    """
    metadata = (job or {}).get("metadata") if isinstance((job or {}).get("metadata"), dict) else {}
    mark = metadata.get(STUDIED_KEY)
    return mark if isinstance(mark, dict) and mark.get("at") else None


def course_of(job: dict[str, Any]) -> str:
    """The name of the folder the task's recording came from."""
    # Finished downloads are "video" too. Their per-video delivery folder
    # is not a course, even when a copy of the original was kept there.
    if output_folder._is_link_task(job) or job.get("source_type") == "video_link":
        return NO_FOLDER
    path = output_folder.original_path(job) or original_locator._recorded(job)[1]
    name = Path(path).parent.name if path else ""
    return name or NO_FOLDER


def _from_history(task_id: str, result: dict[str, Any]) -> tuple[str, dict[str, int]] | None:
    """The note as last written whole, from the kept versions, and who edited
    it since; None when no version from before the edits was kept.

    The kept versions say what replaced each one, so the oldest of the
    versions followed only by edits is the note as written. Both the task's
    note and the md beside the recording are looked at: an edit pulled from
    Feishu or made by an agent has kept only the md's version (seen on real
    notes, 2026-11-25).
    """
    kept = [v for v in note_versions.kept(note_versions.md_for(task_id, result))
            if v.side in (note_versions.TASK, note_versions.LOCAL)]
    start = len(kept)
    while start > 0 and kept[start - 1].by in EDITS:
        start -= 1
    if start == len(kept):
        return None
    # One edit keeps a version on each side in the same second: counted once.
    by: dict[str, int] = {}
    for code, _second in dict.fromkeys((v.by, v.stamp[:15]) for v in kept[start:]):
        label = note_versions.BY_LABELS[code]
        by[label] = by.get(label, 0) + 1
    try:
        return kept[start].path.read_text(encoding="utf-8"), by
    except OSError:
        return None


def edits_since_written(task_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """The owner's changes to the note since it was last written whole.

    The note as written is kept on every save (``_on_result_saved``); for a
    note last written before that, it is found in 历史版本 (``_from_history``)
    and compared with the note now.
    """
    note = str(result.get("summary_markdown") or "")
    written_file, edits_file = _written_paths(task_id, result)
    written: str | None = None
    by: dict[str, int] = {}
    try:
        written = written_file.read_text(encoding="utf-8")
        try:
            by = json.loads(edits_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            by = {}
    except OSError:
        changed = note_versions.changed_by(result)
        if changed not in EDITS:
            return {"changes": [], "total": 0, "edited_by": {}, "baseline_kept": True}
        found = _from_history(task_id, result)
        if found is None:
            # Edited, but no version from before the edit was kept.
            return {"changes": [], "total": 0, "edited_by": {note_versions.BY_LABELS[changed]: 1},
                    "baseline_kept": False}
        written, by = found
    # The note as written may be the md's copy, which links screenshots its own way.
    before, after = _comparable(written), _comparable(note)
    found_changes = note_changes.changes(before, after) if before.strip() != after.strip() else []
    return {"changes": found_changes, "total": len(found_changes), "edited_by": by, "baseline_kept": True}


# One mark at a time: two clicks at once would each make a study record and
# the task would name only one of them.
_MARK_LOCK = threading.Lock()


def _moment(text: str | None) -> datetime | None:
    value = str(text or "").strip()
    if not value:
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def later(one: str | None, other: str | None) -> bool:
    """Whether a change's time is later than another; a missing time is the
    oldest, and the same moment is not later. The phone's page and this
    machine both order 学完了 by this one rule (``study_page``)."""
    mine, theirs = _moment(one), _moment(other)
    return mine is not None and (theirs is None or mine > theirs)


def mark(task_id: str, *, studied: bool = True, verdict: str | None = None,
         client_id: str | None = None, changed_at: str | None = None,
         page_id: str | None = None) -> dict[str, Any]:
    """Mark the task studied (and unpin it), or take the mark back.

    Marking again makes the study record again under its id, so changing the
    verdict later also takes in edits made since. Taking the mark back deletes
    the record: a click by mistake must not teach the writer anything.

    ``changed_at`` is the moment the change belongs to when it was made
    elsewhere (the phone's page, ``study_page``): it is kept as the time this
    mark last changed, and nothing is pushed back. A change made here has no
    ``changed_at``, follows the last observed change, and is sent to the page.

    A change from elsewhere is only taken when nothing here has changed since:
    the stored time is read again under the same lock, and a mark made here
    while the page was being read wins. ``page_id`` is the page the change came
    from; a task whose note now has another page does not take it.
    """
    with _MARK_LOCK:
        return _mark(task_id, studied=studied, verdict=verdict, client_id=client_id,
                     changed_at=changed_at, page_id=page_id)


def _mark(task_id: str, *, studied: bool, verdict: str | None, client_id: str | None,
          changed_at: str | None, page_id: str | None) -> dict[str, Any]:
    stamp = changed_at or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    job = job_store.get_job(task_id, client_id=client_id)
    if not job:
        raise StudyError("任务不存在")
    if verdict is not None and verdict not in VERDICTS:
        raise StudyError("verdict 只能是 good（好用）、wrong（有错）或 missing（有漏）")
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    previous = metadata.get(STUDIED_KEY) if isinstance(metadata.get(STUDIED_KEY), dict) else {}
    kept = metadata.get(STUDIED_PREVIOUS_KEY) if isinstance(metadata.get(STUDIED_PREVIOUS_KEY), dict) else {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    stored = str(metadata.get(STUDIED_CHANGED_KEY) or previous.get("at") or "")
    if changed_at is None:
        # A local click follows the state read under the lock, even if the
        # other machine's clock was ahead or both clicks took one millisecond.
        seen = _moment(stored)
        if seen is not None and not later(stamp, stored):
            stamp = (seen.astimezone(timezone.utc) + timedelta(milliseconds=1)).isoformat(timespec="milliseconds")
    else:
        # A change made here while the page was being read is the newer one.
        # Read again under this lock, never from the snapshot that asked for it.
        if page_id is not None:
            page = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
            if str(page.get("id") or "") != page_id:
                return {"studied": previous or None, "unchanged": True}
        if stored and later(stored, changed_at):
            return {"studied": previous or None, "unchanged": True}
        # At the very same moment the page's value is the one that stands, so
        # both sides settle on it; a click made here just before still wins by
        # being later.

    if not studied:
        if changed_at is not None:
            # The phone's 取消学完: keep the record and its verdict for a later
            # 学完了, rather than deleting what an old answer may restore.
            job_store.update_job_marks(task_id, {
                STUDIED_KEY: None,
                STUDIED_PREVIOUS_KEY: previous or kept or None,
                STUDIED_CHANGED_KEY: stamp,
            })
        else:
            record_id = str(previous.get("record_id") or kept.get("record_id") or "")
            if record_id:
                note_feedback.remove_study(record_id)
            job_store.update_job_marks(task_id, {
                STUDIED_KEY: None,
                STUDIED_PREVIOUS_KEY: None,
                STUDIED_CHANGED_KEY: stamp,
            })
        _tell_page(task_id, changed_at)
        return {"studied": None}
    if not str(result.get("summary_markdown") or "").strip():
        raise StudyError("这个任务还没有笔记，没有可以学完的")
    # Marked again without a verdict (the button clicked before the page knew
    # it was studied) keeps the one already given — including one kept through
    # a 取消学完 from the phone.
    base = previous or kept
    if verdict is None:
        verdict = base.get("verdict") if base.get("verdict") in VERDICTS else None
    edits = edits_since_written(task_id, result)
    title = str(result.get("display_title") or metadata.get("display_title") or job.get("source_filename") or "")
    record = note_feedback.record_study(task_id=task_id, title=title, verdict=verdict, edits=edits,
                                        replace_id=str(base.get("record_id") or ""))
    mark = {
        "at": previous.get("at") or datetime.now(timezone.utc).isoformat(),
        "verdict": verdict,
        "course": course_of(job),
        "record_id": record["id"],
        "edits": edits["total"],
    }
    job_store.update_job_marks(task_id, {
        STUDIED_KEY: mark,
        STUDIED_PREVIOUS_KEY: None,
        job_store.PINNED_AT_KEY: None,
        STUDIED_CHANGED_KEY: stamp,
    })
    _tell_page(task_id, changed_at)
    return {"studied": mark}


def _tell_page(task_id: str, changed_at: str | None) -> None:
    """A change made here goes to the phone's page at once, off this thread:
    the page's answer, or the next look, is what makes it agree. The mark is
    already saved; nothing here may raise to the click that made it."""
    if changed_at is not None:
        return
    try:
        from backend.core import study_page

        study_page.schedule_push(task_id)
    except Exception as exc:  # noqa: BLE001 - the next look sends it instead
        logger.warning("could not send 学完了 of %s to the review page yet: %s", task_id, exc)


__all__ = ["EDITS", "NO_FOLDER", "STUDIED_CHANGED_KEY", "STUDIED_KEY", "STUDIED_PREVIOUS_KEY",
           "StudyError", "VERDICTS", "VERDICT_LABELS", "course_of", "edits_since_written", "later", "mark",
           "studied_of"]
