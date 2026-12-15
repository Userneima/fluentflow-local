"""Completed-job retention: what a quiet task gives back to the disk.

The rule, decided by the owner on 2026-12-15 (decision 6.135, replacing the
keep-forever default of 6.4): once a task has had no change for
``FLUENTFLOW_SOURCE_RETENTION_DAYS`` days (7 by default, 0 keeps everything)
and its verified cut is on disk, the recording before the cut goes:
FluentFlow's own copy of an upload or a link download, the copy of that
download in its output folder, and the whole uncut audio kept for playback of
a video. Screenshots the note does not use go with them. The note, transcript,
cut, used screenshots and the user's edits stay; recordings read in place
from the user's own folders are never touched (``space_cleanup``).

A task without a cut keeps everything: its recording is the only thing that
plays. So does a task the editor plays from the original (a transcript made
before a cut by hand is on the original's clock, ``space_cleanup.plays_cut``). Each task is looked at once per quiet spell: the pass records the
``updated_at`` it judged, and looks again only after the task changed.

Before 2026-10-07, a thirty-day window deleted whole tasks, notes included,
without notice: a hundred and forty-three tasks on the maintainer's machine.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.core.retention_time import parse_job_time
from backend.core.debreath_job import cut_file_on_disk
from backend.core.storage_cleanup import cleanup_task_source_files, remove_tree
from backend.core.storage_paths import _video_source_storage_dir, find_source_file

_FINISHED = {"completed", "failed", "cancelled"}


def enforce_history_retention(
    client_id: str | None,
    *,
    source_days: int,
    list_jobs: Callable[..., list[dict]],
    update_result: Callable[..., Any],
    load_job: Callable[..., dict[str, Any] | None],
    **_retired: Any,
) -> dict[str, Any]:
    """Give back what quiet tasks no longer need; never touch their results.

    ``update_result(task_id, fields, client_id=...)`` writes the fields onto
    the task as it is then. Keyword arguments from retired rules
    (``keep_count``, ``artifact_days``, ``delete_jobs``) are accepted and ignored.
    """
    if not client_id:
        return {"pruned_count": 0, "task_ids": [], "expired_source_count": 0, "freed_bytes": 0}
    now = datetime.now(timezone.utc)
    expired = 0
    freed = 0
    for job in list_jobs(client_id=client_id):
        task_id = str(job.get("task_id") or "")
        if not task_id or job.get("status") not in _FINISHED:
            continue
        # A second copy of the same download goes whatever the window: the
        # task's own copy, the one kept, is checked to be there first.
        _drop_link_download_kept_twice(task_id, job.get("metadata"))
        if source_days <= 0:
            continue
        changed = parse_job_time(job.get("updated_at"))
        if changed is None or (now - changed).total_seconds() < source_days * 86400:
            continue
        if job.get("space_checked") == job.get("updated_at"):
            continue
        owner = job.get("client_id")
        full = load_job(task_id, client_id=owner)
        # Judged again on the task as it is now: one changed or re-run while
        # the pass worked through the ones before it is no longer quiet.
        if (not full or not isinstance(full.get("result"), dict)
                or full.get("status") not in _FINISHED or full.get("updated_at") != job.get("updated_at")):
            continue
        fields = _clean_task(task_id, full)
        fields["space_cleanup"] = {**fields.get("space_cleanup", {}), "checked_updated_at": job.get("updated_at")}
        update_result(task_id, fields, client_id=owner)
        if fields.get("source_retention_status") == "expired":
            expired += 1
        freed += int(fields["space_cleanup"].get("freed_bytes") or 0)
    return {"pruned_count": 0, "task_ids": [], "expired_source_count": expired, "freed_bytes": freed}


def _clean_task(task_id: str, job: dict[str, Any]) -> dict[str, Any]:
    """Remove what this task no longer needs; the fields to record on it."""
    from backend.core import space_cleanup

    result = job["result"]
    cut = cut_file_on_disk(task_id, result)
    if cut is None or not space_cleanup.plays_cut(result):
        return {}
    removed: list[str] = []
    freed = 0
    fields: dict[str, Any] = {}

    folder_original = space_cleanup.link_folder_original(task_id, job)
    own = find_source_file(task_id)
    if own is not None:
        files, size = space_cleanup.remove_files([own])
        removed += files
        freed += size
        cleanup = cleanup_task_source_files(task_id, job.get("metadata"))
        removed += cleanup.get("source_retention_removed_paths") or []
        fields.update({
            "source_file_available": False,
            "source_file_storage": None,
            "source_retention_status": "expired",
            "source_retention_cleaned_at": cleanup.get("source_retention_cleaned_at"),
        })
    if folder_original is not None:
        size = folder_original.stat().st_size
        if space_cleanup.remove_link_folder_original(folder_original):
            removed.append(str(folder_original))
            freed += size

    audio = space_cleanup.playback_audio_files(task_id, result, cut)
    files, size = space_cleanup.remove_files(list(audio.values()))
    removed += files
    freed += size
    if audio:
        fields["drop_artifacts"] = list(audio)
        fields["playback_audio_available"] = False

    frames = space_cleanup.unused_frames(task_id, result)
    files, size = space_cleanup.remove_files(frames)
    removed += files
    freed += size
    if files:
        fields["drop_frame_files"] = [Path(f).name for f in files]

    fields["space_cleanup"] = {"removed": removed, "freed_bytes": freed} if removed else {}
    return fields


def _drop_link_download_kept_twice(task_id: str, metadata: Any) -> bool:
    """Remove a link download left in the video-link folder beside the task's
    own copy of it. Only when the task's copy is there at the same size: the
    one in the video-link folder may otherwise be the only copy."""
    video_source = metadata.get("video_source") if isinstance(metadata, dict) else None
    raw = str(video_source.get("file_path") or "").strip() if isinstance(video_source, dict) else ""
    if not raw:
        return False
    download = Path(raw).expanduser()
    own = find_source_file(task_id)
    if own is None or not download.is_file():
        return False
    try:
        if download.resolve().parent != _video_source_storage_dir().resolve():
            return False
        if download.resolve() == own.resolve() or download.stat().st_size != own.stat().st_size:
            return False
    except OSError:
        return False
    removed = remove_tree(download)
    meta_path = str(video_source.get("metadata_path") or "").strip()
    if removed and meta_path:
        remove_tree(Path(meta_path).expanduser())
    return removed
