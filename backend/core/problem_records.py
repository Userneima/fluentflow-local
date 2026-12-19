"""Which records the records page's 有问题 filter counts.

The page badges a record from its outcome (``taskOutcome`` in
``frontend/src/lib/taskState.js``): failed, cancelled, stopped, a missing
note, a missing cut, a step that failed. The 有问题 filter used to keep
every one of those for good, so a recording processed again later — or a
dead end from months ago — stayed in the list beside the few that still
need the user (owner, 2026-12-03: 87 entries).

Two rules decide a problem here, for the page and for an agent alike
(``GET /jobs`` puts the answer on each row; an agent's ``list_tasks`` filters
and reads the same one):

- A problem whose same source was processed again later and came out done
  (or waiting for the user only on cut places) is not a problem any more.
- A problem the user said 不管了 about (``metadata.problem_dismissed_at``)
  is not a problem, until they put it back.
- A link that failed because it is an image post was skipped (``skipped``).

The source is the recording, not the title: a link by its address (the query
parameters that name a video, nothing else), a local file by its path, then
by its content fingerprint, and only when neither is stored by its file name
and size. This is the stored-field reading of the page's outcome, as
``task_records`` reads the page's other questions; the page's badges are
still ``taskOutcome``'s.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Iterable, Optional

from backend.core import job_store, local_error_diagnostics, task_activity, task_records, task_steps, video_source

# Kinds that count as 有问题 (the page's outcome kinds, read from the stored
# fields). ``live``, ``downloaded`` and ``done`` do not; neither does a record
# only waiting for the user's cut judgement, which ``taskOutcome`` calls judge
# (both done and judge are a source processed successfully).
PROBLEM_KINDS = frozenset({"failed", "cancelled", "stopped", "no_note", "transcript_only", "cut_failed", "step_failed"})
SUCCESS_KINDS = frozenset({"done", "judge"})

_LABELS = {
    "failed": "失败",
    "cancelled": "已取消",
    "stopped": "已停下",
    "no_note": "笔记没生成",
    "transcript_only": "只有转录稿",
    "cut_failed": "没去成气口",
}

_LOCAL_STATUSES = {"queued", "running", "processing", "uploading"}


def dismissed_at(job: Optional[dict[str, Any]]) -> str:
    """When the user said 不管了 about this record's problem, or ""."""
    return job_store.problem_dismissed_at_of(job)


def _state(job: dict[str, Any]) -> str:
    status = str(job.get("status") or "").strip()
    return {"processing": "running", "done": "completed", "canceled": "cancelled"}.get(status, status)


def kind(job: dict[str, Any], activity: task_activity.Activity) -> str:
    """The page's outcome kind, read from the stored fields."""
    state = _state(job)
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    if state == "failed":
        return "failed"
    if state == "cancelled":
        return "cancelled"
    if state in _LOCAL_STATUSES or activity.busy:
        return "live"
    if activity.stopped_steps:
        return "stopped"
    cut_status = str((result.get("debreath") or {}).get("status") or "").strip().lower()
    if cut_status == "running":
        return "live"
    if result.get("download_only"):
        return "downloaded"
    if not task_records.note_chars(job) and (
        str(result.get("summary_status") or "").strip().lower() == "failed" or result.get("summary_error")
    ):
        return "no_note"
    if not task_records.note_chars(job) and result.get("summary_skipped_reason") == "no_model_key":
        return "transcript_only"
    if cut_status == "failed":
        return "cut_failed"
    if activity.failed_steps and activity.resume_from:
        return "step_failed"
    return "done"


def skipped(job: dict[str, Any], outcome: str) -> bool:
    """A link that failed because it is an image post (图文) was skipped, not
    a problem: there is nothing in it to transcribe and nothing the user can
    do but pick another link (owner, 2026-12-11: "直接跳过不处理而不是报错").
    ``diagnose_error`` says which failures those are."""
    if outcome != "failed":
        return False
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    diagnosis = local_error_diagnostics.diagnose_error(
        job.get("error_reason"),
        source_type=str(job.get("source_type") or metadata.get("source_type") or ""),
    )
    return diagnosis.get("code") == "video_link_image_post"


def reason(job: dict[str, Any], activity: task_activity.Activity, outcome: str = "") -> str:
    """One line for an agent: why this record is a problem, in the words its
    card shows (the failure's own reason when there is one, else the badge)."""
    outcome = outcome or kind(job, activity)
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    detail = ""
    if outcome in {"failed", "no_note"}:
        detail = str(job.get("error_reason") or result.get("summary_error") or "").strip()
    if detail:
        return detail
    if outcome == "step_failed":
        step = str(activity.resume_from or "")
        return f"完成，但{task_steps.LABELS.get(step, step)}失败"
    return _LABELS.get(outcome, "")


def link_key(url: Any) -> str:
    """A link's source key: the address as the duplicate-submission check
    spells it (``video_source.normalize_source_link``: sharing parameters
    dropped, the ones that name a video kept — Douyin's ``modal_id``,
    Bilibili's ``p`` and ``bvid``, everything a site keeps). One rule for
    "the same link" in both places."""
    text = str(url or "").strip()
    if not text:
        return ""
    normalized = video_source.normalize_source_link(text)
    return f"url:{normalized or text.lower()}"


def _fingerprint(job: dict[str, Any]) -> str:
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    return str(metadata.get("original_fingerprint") or "").strip()


def _retry_parent(job: dict[str, Any]) -> str:
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    return str(metadata.get("retry_source_task_id") or "").strip()


def source_keys(job: dict[str, Any]) -> tuple[str, ...]:
    """Every identity this record's recording can be recognised by; two
    records of the same recording share at least one (see ``compatible``)."""
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    keys: list[str] = []
    url_key = link_key(metadata.get("video_source_url"))
    if url_key:
        keys.append(url_key)
    paths = [
        (metadata.get("folder_intake") or {}).get("original_path") if isinstance(metadata.get("folder_intake"), dict) else None,
        metadata.get("kept_original_path"),
    ]
    for path in paths:
        text = str(path or "").strip()
        if text:
            keys.append("path:" + os.path.normpath(text))
    fingerprint = _fingerprint(job)
    if fingerprint:
        keys.append("fp:" + fingerprint)
    if not keys:
        # Neither the path nor the content is stored (old records): the file's
        # name and size, which is the best the record carries.
        name = str(job.get("source_filename") or result.get("filename") or "").strip()
        size = job.get("source_file_size_mb")
        if name and size is not None:
            keys.append(f"file:{name}:{size}")
    task_id = str(job.get("task_id") or "").strip()
    if task_id:
        keys.append("self:" + task_id)
    # A task the user retried says which task it came from: the strongest sign
    # of one recording, even when no path was kept.
    origin = _retry_parent(job)
    if origin:
        keys.append("self:" + origin)
    return tuple(dict.fromkeys(keys))


def _retry_keys(job: dict[str, Any], outcomes: dict[str, dict[str, Any]]) -> Iterable[str]:
    """Walk only explicit retry links within this user's records. Never
    cross a replacement recording or loop on a malformed history."""
    seen = {job["task_id"]}
    parent = _retry_parent(job)
    while parent in outcomes and parent not in seen:
        previous = outcomes[parent]["job"]
        if _fingerprints_conflict(job, previous):
            break
        seen.add(parent)
        yield "self:" + parent
        parent = _retry_parent(previous)


def _fingerprints_conflict(first: dict[str, Any], second: dict[str, Any]) -> bool:
    left, right = _fingerprint(first), _fingerprint(second)
    return bool(left and right and left != right)


def compatible(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Whether two records are of the same recording.

    When both carry a content fingerprint, only the fingerprint decides: the
    file at one path can be a different recording after it was overwritten
    (and two files of one recording can live at different paths). Without
    both, any shared identity counts."""
    return not _fingerprints_conflict(first, second) and bool(set(source_keys(first)) & set(source_keys(second)))


def _when(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def report(jobs: Iterable[dict[str, Any]], steps: Optional[dict[str, list[dict[str, Any]]]] = None) -> dict[str, dict[str, Any]]:
    """One entry per task id: whether it counts as 有问题 now, why, and what
    changed that (the later task of the same source, or the 不管了 mark)."""
    rows = [job for job in jobs if isinstance(job, dict) and job.get("task_id")]
    if steps is None:
        steps = task_steps.steps_of(str(job.get("task_id")) for job in rows)
    outcomes: dict[str, dict[str, Any]] = {}
    for job in rows:
        task_id = str(job.get("task_id"))
        activity = task_activity.activity(job, steps.get(task_id, []))
        outcome = kind(job, activity)
        outcomes[task_id] = {
            "task_id": task_id,
            "kind": outcome,
            "activity": activity,
            "job": job,
        }
    # Successful records by source key, so a problem can look for a later one
    # of its own recording. Even an explicit retry cannot override conflicting
    # fingerprints (a replacement file at the same path).
    successes: dict[str, list[tuple[datetime, str, dict[str, Any]]]] = {}
    for entry in outcomes.values():
        if entry["kind"] not in SUCCESS_KINDS:
            continue
        when = _when(entry["job"].get("created_at"))
        if when is None:
            continue
        keys = (*source_keys(entry["job"]), *_retry_keys(entry["job"], outcomes))
        for key in dict.fromkeys(keys):
            successes.setdefault(key, []).append((when, entry["task_id"], entry["job"]))
    report: dict[str, dict[str, Any]] = {}
    for task_id, entry in outcomes.items():
        job = entry["job"]
        outcome = entry["kind"]
        resolved_by = ""
        if outcome in PROBLEM_KINDS:
            submitted = _when(job.get("created_at"))
            found_when: Optional[datetime] = None
            for key in source_keys(job):
                for when, other_id, other in successes.get(key, []):
                    if other_id == task_id or _fingerprints_conflict(job, other):
                        continue
                    if submitted is not None and when <= submitted:
                        continue
                    if found_when is None or when > found_when:
                        found_when, resolved_by = when, other_id
        dismissed = dismissed_at(job)
        # A record only used in the conversation is never counted, as the page
        # never counts it (it sits in its own group, decision 6.116).
        chat_use = bool(job_store.chat_use_at_of(job))
        problem = outcome in PROBLEM_KINDS and not skipped(job, outcome)
        report[task_id] = {
            "kind": outcome,
            # A problem by its own outcome, before the dismissal, the later run
            # or the conversation-only mark: the page combines those itself, so
            # a poll sent before a click cannot undo it (see ``isOpenProblemRecord``).
            "base": problem,
            "open": problem and not resolved_by and not dismissed and not chat_use,
            "reason": reason(job, entry["activity"], outcome) if problem else "",
            "dismissed_at": dismissed,
            "resolved_by": resolved_by,
        }
    return report


__all__ = ["PROBLEM_KINDS", "SUCCESS_KINDS", "compatible", "dismissed_at", "kind", "link_key", "reason", "report", "skipped", "source_keys"]
