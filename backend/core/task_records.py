"""The records list's questions, answered from the stored fields for an agent.

The page answers these for itself in JavaScript: how long a task's note is
(``frontend/src/lib/taskState.js``, ``noteCharsOf``), whether it is studied
(``metadata.studied``, ``study_record``), whether it is pinned
(``metadata.pinned_at``, ``job_store``, ``jobMappers.js``), the 有笔记 / 学完的
filters and the order pinned records come in (``jobMappers.js``'s
``sortJobsForHistoryView``). An agent has no page, so the same rules are
answered here, from the same stored fields: a record the page calls 有笔记 is
one an agent's ``list_tasks`` filter ``has_note`` keeps, and the task the page
puts on top after a pin is the one this order puts on top too.

Only the reading lives here; the marks are written where they always were
(``POST /jobs/{id}/pin`` and ``POST /jobs/{id}/studied``, through
``job_store`` and ``study_record``).
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from backend.core import job_store, study_record

# Live records first, as the page's list shows them; everything that reached an
# end ranks the same and is ordered by time (``normalizeTaskState``'s
# priorities in ``frontend/src/lib/jobMappers.js``).
_PRIORITY = {"uploading": 0, "running": 1, "queued": 2}
_ENDED_PRIORITY = 3


def note_chars(job: dict[str, Any]) -> int:
    """The note's length in characters, as the page's ``noteCharsOf`` reads it.

    The list carries only the note's first characters, so the length comes
    separately (``summary_chars``), written when the result is saved.
    """
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    stored = result.get("summary_chars")
    if isinstance(stored, (int, float)) and not isinstance(stored, bool):
        return int(stored)
    return len(str(result.get("summary_markdown") or "").strip())


def has_note(job: dict[str, Any]) -> bool:
    """Whether FluentFlow holds a note for this task (the page's 有笔记)."""
    return note_chars(job) > 0


def pinned_at(job: dict[str, Any]) -> str:
    """When the user pinned this record, or "" (``job_store.pinned_at_of``)."""
    return job_store.pinned_at_of(job)


def is_pinned(job: dict[str, Any]) -> bool:
    return bool(pinned_at(job))


def studied_of(job: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The user's 学完了 mark, or None (``study_record.studied_of``)."""
    return study_record.studied_of(job)


def is_studied(job: dict[str, Any]) -> bool:
    return studied_of(job) is not None


def matches(job: dict[str, Any], filters: dict[str, Any]) -> bool:
    """Whether the record passes the filters the caller asked for: a filter
    left out (None) keeps both, ``true`` keeps the records with the mark,
    ``false`` keeps the ones without it."""
    if filters.get("has_note") is not None and bool(filters["has_note"]) != has_note(job):
        return False
    if filters.get("studied") is not None and bool(filters["studied"]) != is_studied(job):
        return False
    if filters.get("pinned") is not None and bool(filters["pinned"]) != is_pinned(job):
        return False
    return True


def sort_records(jobs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The page's order: live tasks first, then the pinned ones (the latest
    pinned first), everything else by time, newest first.

    Pinned ones sit under live tasks, not above them: a task just submitted has
    to show up where the user looks for it, and it leaves the top as soon as it
    finishes (``sortJobsForHistoryView``).
    """
    return sorted(
        jobs,
        key=lambda job: (
            -_PRIORITY.get(str(job.get("status") or "").strip(), _ENDED_PRIORITY),
            pinned_at(job),
            str(job.get("updated_at") or job.get("created_at") or ""),
        ),
        reverse=True,
    )


__all__ = [
    "has_note", "is_pinned", "is_studied", "matches", "note_chars", "pinned_at",
    "sort_records", "studied_of",
]
