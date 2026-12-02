"""A note's 学完了 says the same on the phone's page and on this machine.

Requirement (owner, 2026-12-03): he checks a note's doubtful bits on his phone,
and marking the note 学完了 there must take the mark back to FluentFlow — and
the other way round, a click in FluentFlow or an agent's ``mark_studied`` must
show on the phone. The site cannot reach this machine, so this side pulls and
pushes: every ``CHECK_SECONDS`` it asks the page for every note's 学完了 (one
``GET /api/studied``, the publish token), and on each note

- the page's change is newer → ``study_record.mark`` applies it here, with the
  page's own time kept as this mark's time so it is not pushed back;
- this machine's change is newer → ``POST /api/studied`` sends it, and the next
  look sees the page agreeing;
- same time or same value → nothing.

A local mark or unmark is also sent at once, off the marking thread; a failure
there is only logged, and the next look tries again. Nothing here may break
marking a note studied: every failure is a line in the log, and the task keeps
its mark.

Only the page's id, kept on the task as ``result.review_page``, ties the two.
With no page token set, or on a test copy, this does nothing at all.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from backend.core import job_store, review_page, study_record, test_copy

logger = logging.getLogger(__name__)

CHECK_SECONDS = 120.0

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="study-page")


def enabled() -> bool:
    """Only when the page is set up, and never on a copy of the task database:
    its tasks still point at the owner's real page."""
    return review_page.enabled() and not test_copy.enabled()


def _site_notes() -> tuple[dict[str, dict[str, Any]], int]:
    """Every note's 学完了 on the page, by page id, and how many notes the page
    could not read this time (those are left alone until a later look)."""
    request = urllib.request.Request(
        f"{review_page._base()}/api/studied",
        headers={"authorization": f"Bearer {review_page._token()}"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=30) as answer:
        body = json.loads(answer.read())
    found: dict[str, dict[str, Any]] = {}
    for note in body.get("notes") or []:
        if isinstance(note, dict) and note.get("id"):
            found[str(note["id"])] = note
    try:
        skipped = max(0, int(body.get("skipped") or 0))
    except (TypeError, ValueError):
        skipped = 0
    return found, skipped


def _send(page_id: str, studied: bool, at: int) -> bool:
    """One note's 学完了 to the page; True when it took it."""
    payload = json.dumps({"id": page_id, "studied": studied, "at": at}).encode()
    request = urllib.request.Request(
        f"{review_page._base()}/api/studied",
        data=payload,
        headers={"content-type": "application/json", "authorization": f"Bearer {review_page._token()}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as answer:
        return bool(json.loads(answer.read()).get("ok"))


def _mark_of(stored: str) -> dict[str, Any] | None:
    try:
        mark = json.loads(stored) if stored else None
    except (TypeError, json.JSONDecodeError):
        return None
    return mark if isinstance(mark, dict) and mark.get("at") else None


def _moment(text: str) -> datetime | None:
    value = str(text or "").strip()
    if not value:
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def _at_millis(text: str) -> int:
    found = _moment(text)
    return int(found.timestamp() * 1000) if found else 0


def check() -> list[str]:
    """Make the phone's page and this machine agree about 学完了; returns the
    tasks changed here. A network failure is logged and left for the next
    look, never raised."""
    if not enabled():
        return []
    try:
        notes, skipped = _site_notes()
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("could not read 学完了 from the review page: %s", exc)
        return []
    if skipped:
        logger.warning("the review page could not read %s notes this time; they are checked again later", skipped)

    changed: list[str] = []
    for task_id, page_id, stored, changed_at in job_store.list_review_pages():
        try:
            note = notes.get(page_id)
            if note is None:
                continue
            site_value = bool(note.get("studied"))
            site_at = str(note.get("studiedAt") or "")
            mark = _mark_of(stored)
            local_value = mark is not None
            # A mark made before this kept its own time; that is when it changed.
            local_at = changed_at or str((mark or {}).get("at") or "")
            if site_value == local_value:
                continue
            if study_record.later(site_at, local_at):
                # mark re-reads the task under its own lock, so a change made
                # here after this look was taken still wins.
                applied = study_record.mark(task_id, studied=site_value, verdict=None,
                                            changed_at=site_at, page_id=page_id)
                if not applied.get("unchanged"):
                    changed.append(task_id)
            elif study_record.later(local_at, site_at):
                _send(page_id, local_value, _at_millis(local_at))
        except Exception as exc:  # noqa: BLE001 - one note must not stop the rest
            logger.warning("could not sync 学完了 of %s with the review page: %s", task_id, exc)
    return changed


def push(task_id: str) -> bool:
    """Send this task's 学完了 to the page now; False when there is nothing to
    send or no page is set up. Never raises."""
    if not enabled():
        return False
    job = job_store.get_job(task_id)
    if not isinstance(job, dict):
        return False
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    page = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
    page_id = str(page.get("id") or "")
    if not page_id:
        return False
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    mark = metadata.get(study_record.STUDIED_KEY)
    studied = isinstance(mark, dict) and bool(mark.get("at"))
    changed_at = str(metadata.get(study_record.STUDIED_CHANGED_KEY) or (mark or {}).get("at") or "")
    if not changed_at:
        return False
    try:
        return _send(page_id, studied, _at_millis(changed_at))
    except Exception as exc:  # noqa: BLE001 - the mark stands; the next look retries
        logger.warning("could not send 学完了 of %s to the review page: %s", task_id, exc)
        return False


def schedule_push(task_id: str) -> None:
    """Send a mark made here without holding up the click; a failure is only
    logged, and the next look tries again."""
    if not enabled():
        return
    _WORKER.submit(push, task_id)


_watch_started = False


def start_watch() -> None:
    """Every ``CHECK_SECONDS``, make this machine and the phone's page agree
    about 学完了. Started once, at service start; the first look comes right
    away, so a mark made on the phone while FluentFlow was closed comes back."""
    global _watch_started
    if _watch_started:
        return
    _watch_started = True

    def loop() -> None:
        while True:
            try:
                check()
            except Exception as exc:  # noqa: BLE001 - the next look tries again
                logger.warning("looking for 学完了 on the review page failed: %s", exc)
            time.sleep(CHECK_SECONDS)

    threading.Thread(target=loop, name="study-page", daemon=True).start()
