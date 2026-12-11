"""A task's note versions as an agent reads and restores them.

Requirement (owner, 2026-10-22, after a 40,000-character note was saved over
with its 240-character preview and found again only by hand): an agent can
list the kept versions of a task's note with what replaced each one and how
long each was, read any of them, and put one back. Putting one back keeps the
note it replaces first and then goes through the note's ordinary save, so the
md in the output folder and the Feishu copy follow; it names the note version
it started from and is refused when the note changed since.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.core import note_changes, note_versions
from backend.core.job_store import get_job, save_result_changes
from backend.core.result_schema import content_versions


class NoteHistoryError(Exception):
    def __init__(self, message: str, *, status: int = 409, code: str = "refused") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


STALE = ("笔记在你读取版本列表之后又被改过（网页、Obsidian、飞书或别的 agent），这次恢复没有执行，"
         "笔记没有改动。重新列出历史版本，确认要恢复的还是那一版，再用新的 base_version 恢复。")


def _job(task_id: str, client_id: str | None) -> dict[str, Any]:
    job = get_job(task_id, client_id=client_id)
    if not job:
        raise NoteHistoryError("任务不存在", status=404, code="not_found")
    return job


def _result(job: dict[str, Any]) -> dict[str, Any]:
    return dict(job.get("result") or {}) if isinstance(job.get("result"), dict) else {}


def _by(code: str | None) -> dict[str, Any]:
    return {"changed_by": code, "changed_by_label": note_versions.BY_LABELS.get(code or "", note_versions.NOT_RECORDED)}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise NoteHistoryError(f"这一版读不出来（{exc}）", status=404, code="unreadable") from exc


def list_versions(task_id: str, *, client_id: str | None = None) -> dict[str, Any]:
    """The note now and every kept version, newest first: when it was kept,
    where it lived, what replaced it, its length and the change from the
    previous version on the same side, a sharp drop flagged."""
    result = _result(_job(task_id, client_id))
    md = note_versions.md_for(task_id, result)
    kept = note_versions.kept(md)
    rows: list[dict[str, Any]] = []
    # Each side is compared with its own previous version: the Feishu copy is
    # Feishu's export format, a few hundred characters longer than the same
    # note on the other sides, and comparing across sides showed that as a
    # change every time (seen on a copy of a real note's 56 versions).
    previous: dict[str, int] = {}
    for version in kept:
        size = note_versions.chars(_read(version.path))
        before = previous.get(version.side)
        rows.append({
            "version_id": version.id,
            "saved_at": version.saved_at.isoformat(timespec="seconds"),
            "side": version.side,
            # What wrote over this version; the version after it (or the
            # current note) is what that writer left.
            "replaced_by": version.by,
            "replaced_by_label": note_versions.BY_LABELS.get(version.by or "", note_versions.NOT_RECORDED),
            "chars": size,
            "chars_change": None if before is None else size - before,
            "sharp_drop": note_versions.sharp_drop(before, size),
            "restorable": version.side != note_versions.FEISHU,
        })
        previous[version.side] = size
    note = str(result.get("summary_markdown") or "")
    size = note_versions.chars(note)
    # The task's note against the last version it had; the folder's md when
    # the task's note was never kept.
    before = previous.get(note_versions.TASK, previous.get(note_versions.LOCAL))
    current = {
        "note_version": content_versions(result).get("note_version"),
        "chars": size,
        "chars_change": None if before is None else size - before,
        "sharp_drop": note_versions.sharp_drop(before, size),
        **_by(note_versions.changed_by(result)),
    }
    return {
        "ok": True,
        "task_id": task_id,
        "current": current,
        "versions": list(reversed(rows)),
        "kept_in": str(note_versions.folder_for(md)),
        "change_log": str(note_versions.folder_for(md).parent / note_changes.FILENAME),
    }


def _find(task_id: str, result: dict[str, Any], version_id: str) -> note_versions.Version:
    md = note_versions.md_for(task_id, result)
    for version in note_versions.kept(md):
        if version.id == version_id:
            return version
    raise NoteHistoryError(f"这个任务的笔记没有叫 {version_id} 的历史版本。先列出历史版本，用列表里的 version_id。",
                           status=404, code="no_such_version")


def read_version(task_id: str, version_id: str, *, client_id: str | None = None) -> dict[str, Any]:
    result = _result(_job(task_id, client_id))
    version = _find(task_id, result, version_id)
    text = _read(version.path)
    return {
        "ok": True,
        "task_id": task_id,
        "version_id": version.id,
        "saved_at": version.saved_at.isoformat(timespec="seconds"),
        "side": version.side,
        "replaced_by": version.by,
        "replaced_by_label": note_versions.BY_LABELS.get(version.by or "", note_versions.NOT_RECORDED),
        "chars": note_versions.chars(text),
        "markdown": text,
        "path": str(version.path),
    }


def _stored(task_id: str, md: Path, text: str) -> str:
    """``text`` as the task keeps its note: screenshots pointing at
    ``过程文件/截图…/`` beside the md go back to the task's own pictures. Text
    already in the task's form is unchanged. A copy of the md, and the task's
    note kept when an Obsidian edit replaced it (written as the md was), both
    point there."""
    from backend.core import output_folder

    process = md.parent / output_folder.PROCESS_DIRNAME
    shots = [path for path in process.glob(f"{output_folder.SHOTS_DIRNAME}*") if path.is_dir()] \
        if process.is_dir() else []
    prefixes = tuple(p for path in shots for p in (path.relative_to(md.parent).as_posix(), path.name))
    return output_folder._stored_form(task_id, text, prefixes)


def _keep_current(task_id: str, md: Path, result: dict[str, Any], by: str = note_versions.RESTORE) -> None:
    """Everything a restore or an agent's edit is about to replace, kept first. The task's note
    is the note now: the md in the folder catches up with it only after a
    minute without edits, so a copy of the md alone could miss the last edit.
    When the md says the same, that copy is kept instead, so the folder's own
    refresh after the restore finds it already kept; when it says something
    else (an Obsidian edit not yet taken in), it is kept as well."""
    note = str(result.get("summary_markdown") or "")
    try:
        on_disk = md.read_text(encoding="utf-8")
    except OSError:
        on_disk = ""
    if on_disk.strip() and _stored(task_id, md, on_disk).strip() == note.strip():
        note_versions.keep(md, on_disk, note_versions.LOCAL, by)
        return
    note_versions.keep(md, note, note_versions.TASK, by)
    if on_disk.strip():
        note_versions.keep(md, on_disk, note_versions.LOCAL, by)


def _write(
    task_id: str, md: Path, before: dict[str, Any], note: str, *, by: str, client_id: str | None,
    fields: dict[str, Any] | None = None, reason: str | None = None, stale: str | None = None,
) -> dict[str, Any]:
    """Make ``note`` the task's note, the way an agent's deliberate change of
    it goes: what it replaces kept first (``by`` names the writer), the same
    fields the page's save writes, written only while the note is still the
    one ``before`` holds, then the folder and Feishu brought in step now.
    Returns the saved job; a note that moved on meanwhile raises stale."""
    from backend.core.result_artifacts import _attach_result_artifacts

    _keep_current(task_id, md, before, by)
    current = str(before.get("summary_markdown") or "")
    after = dict(before)
    if not after.get("summary_edited") and not after.get("summary_original_markdown"):
        after["summary_original_markdown"] = current
    after.update({
        "summary_markdown": note,
        "summary_skipped": False,
        "summary_status": "completed",
        "summary_error": None,
        "summary_edited": True,
        "summary_edited_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        **(fields or {}),
    })
    note_versions.declare(after, by, reason=reason)
    after = _attach_result_artifacts(task_id, after, parts=("summary",))
    # Written only while the note is still the one checked by the caller: a
    # page save or an Obsidian edit taken in between would otherwise be
    # replaced without being kept.
    saved = save_result_changes(task_id, before, after, client_id=client_id, unless_moved=("summary_markdown",))
    if not saved:
        job = get_job(task_id, client_id=client_id)
        if job:
            # The note file the download reads was written above: put back
            # the note that stayed.
            _attach_result_artifacts(task_id, _result(job), parts=("summary",))
            raise NoteHistoryError(stale or STALE, code="stale")
        raise NoteHistoryError("任务不存在", status=404, code="not_found")
    _follow_now(task_id, saved.get("result"))
    return saved


def restore_version(
    task_id: str, version_id: str, *, base_version: str | None, client_id: str | None = None,
) -> dict[str, Any]:
    job = _job(task_id, client_id)
    before = _result(job)
    if not isinstance(base_version, str) or not base_version.strip():
        raise NoteHistoryError("恢复要带上 base_version：列出历史版本时 current.note_version 的值。",
                               status=422, code="base_version_required")
    if base_version.strip() != content_versions(before).get("note_version"):
        raise NoteHistoryError(STALE, code="stale")
    version = _find(task_id, before, version_id)
    if version.side == note_versions.FEISHU:
        raise NoteHistoryError(
            "这一版是飞书文档被覆盖前的样子，存的是飞书导出的格式，截图和章节链接不能原样回到笔记里，"
            "不能直接恢复。它通常和同一时间前后的「本地」或「FluentFlow」版本内容相同，恢复那一版；"
            "或者读取这一版，把需要的段落改进笔记。",
            code="feishu_side")
    md = note_versions.md_for(task_id, before)
    note = _stored(task_id, md, _read(version.path)).strip()
    if not note:
        raise NoteHistoryError("这一版是空的，不能恢复。", code="empty")
    current = str(before.get("summary_markdown") or "")
    if note == current.strip():
        return {"ok": True, "task_id": task_id, "restored": False, "message": "笔记现在就是这一版，没有改动。",
                "note_version": content_versions(before).get("note_version")}

    saved = _write(task_id, md, before, note, by=note_versions.RESTORE, client_id=client_id,
                   fields={"summary_restored_from": version.id})
    restored = saved.get("result") if isinstance(saved.get("result"), dict) else {}
    return {
        "ok": True,
        "task_id": task_id,
        "restored": True,
        "version_id": version.id,
        "chars": note_versions.chars(note),
        "note_version": content_versions(restored).get("note_version"),
        "follows": follows(restored),
    }


REPLACE_STALE = ("笔记在你读到之后又被改过（网页、Obsidian、飞书或别的 agent），这次替换没有执行，笔记没有改动。"
                 "用 get_task 重新读 note_version 和笔记，确认原文还在，再带新的 base_version 替换。")


def replace_text(
    task_id: str, old_text: Any = None, new_text: Any = None, *, base_version: Any,
    replacements: Any = None, reason: Any = None, client_id: str | None = None,
) -> dict[str, Any]:
    """Change passages of the task's note: each ``old_text``, which must occur
    in the note exactly once, becomes its ``new_text`` (one pair, or several in
    ``replacements``; ``note_replace``). Any pair that does not fit changes
    nothing at all.

    Requirement (owner, 2026-11-06): an agent fixing a sentence handed back
    the whole 50,000-character note, or went round the tools to the page's
    save and was recorded as an edit on the page. This is the agent's own
    small edit: named version, kept history, recorded as ``agent_edit``, and
    the same follow-through as a restore (folder, Feishu)."""
    from backend.core import note_replace

    if not isinstance(base_version, str) or not base_version.strip():
        raise NoteHistoryError("替换要带上 base_version：get_task 的 note_version。",
                               status=422, code="base_version_required")
    try:
        wanted = note_replace.pairs(old_text, new_text, replacements)
    except note_replace.ReplaceError as exc:
        raise NoteHistoryError(str(exc), status=exc.status, code=exc.code) from exc
    job = _job(task_id, client_id)
    before = _result(job)
    if base_version.strip() != content_versions(before).get("note_version"):
        raise NoteHistoryError(REPLACE_STALE, code="stale")
    from backend.core import output_folder

    if output_folder.md_edit_pending(before):
        # An edit made in Obsidian reaches the task's note only once the md
        # has been left alone for a minute; replacing in the task's note now
        # would write over it in the md. Take it in first: the note then has
        # a new version, and the agent reads it again.
        output_folder.sync(task_id)
        raise NoteHistoryError(REPLACE_STALE, code="stale")
    current = str(before.get("summary_markdown") or "")
    try:
        note = note_replace.apply(current, wanted)
    except note_replace.ReplaceError as exc:
        raise NoteHistoryError(str(exc), status=exc.status, code=exc.code) from exc
    if note != current:
        # A screenshot the replace names by file, or gives a new ``#crop=``
        # box, is cut and served the way save_agent_note does it (2026-12-11:
        # an agent fixing eight wrong boxes this way got the bare text and no
        # new pictures). Only pictures the replace made or changed: the rest
        # of the note may show a file name on purpose, as in a code block.
        from backend.core import visual_note_job

        try:
            note = visual_note_job.place_named_frames(task_id, note, before=current)
        except visual_note_job.FrameNotCutError as exc:
            raise NoteHistoryError(
                f"截图 {exc.name} 裁不出来：本任务没有这张，或文件打不开。笔记没有改动；文件名照材料 frames 里的写。",
                status=422, code="frame_not_cut") from exc
    if note == current:
        return {"ok": True, "task_id": task_id, "replaced": False, "message": "new_text 和 old_text 相同，笔记没有改动。",
                "note_version": content_versions(before).get("note_version")}
    if not note.strip():
        raise NoteHistoryError("替换后笔记成了空的，没有执行。要重写整篇用 save_agent_note。", code="empty")
    md = note_versions.md_for(task_id, before)
    why = str(reason).strip() if isinstance(reason, str) and reason.strip() else None
    saved = _write(task_id, md, before, note, by=note_versions.AGENT_EDIT, client_id=client_id, reason=why,
                   stale=REPLACE_STALE)
    after = saved.get("result") if isinstance(saved.get("result"), dict) else {}
    return {
        "ok": True,
        "task_id": task_id,
        "replaced": True,
        "replacements": len(wanted),
        "chars": note_versions.chars(note),
        "note_version": content_versions(after).get("note_version"),
        "follows": follows(after),
    }


def _follow_now(task_id: str, result: Any) -> None:
    """A restore or an agent's edit is one deliberate act, not typing: the folder and Feishu are
    brought in step now rather than after the minute an editor's saves wait."""
    from backend.core import feishu_sync, output_folder

    if not isinstance(result, dict):
        return
    output_folder.refresh_now(task_id, result)
    if feishu_sync.recorded_sync(result) is not None:
        feishu_sync.schedule_push_when_quiet(task_id, delay=0)


def follows(result: dict[str, Any]) -> list[str]:
    from backend.core import feishu_sync, output_folder

    # The folder and Feishu are updated in the background: what is written
    # here is that they were queued, and where a failure shows up.
    places = ["FluentFlow 任务里的笔记：已写入"]
    folder = result.get(output_folder.RESULT_KEY) if isinstance(result.get(output_folder.RESULT_KEY), dict) else {}
    # A folder holding no note yet (the agent's first note) gets one now too.
    where = folder.get("md_path") or folder.get("path")
    if where:
        places.append(f"产出文件夹的 md 和 PDF（{where}）：已排队，通常几秒内更新；"
                      "没更新时 get_task 的 output_folder.error 写原因")
    if feishu_sync.recorded_sync(result) is not None:
        places.append("飞书文档：已排队，只重写变了的章节，通常一分钟内；没更新时 get_task 的 lark_sync_error 写原因")
    return places
