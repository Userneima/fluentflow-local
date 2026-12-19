"""A note's 学完了 says the same on the phone's page and on this machine.

Requirement (owner, 2026-12-03): he checks a note's doubtful bits on his phone,
and marking the note 学完了 there must take the mark back to FluentFlow — and
the other way round, a click in FluentFlow or an agent's ``mark_studied`` must
show on the phone. The site cannot reach this machine, so this side pulls and
pushes: every ``CHECK_SECONDS`` it asks the page for the notes whose 学完了
changed since the previous answer (one ``GET /api/studied`` with the publish
token), and on each note

- this machine's change is later → ``POST /api/studied`` sends it; a
  ``stale: true`` answer means the page's is, and its value is taken here;
- otherwise (the page's change is later, or at the same moment) →
  ``study_record.mark`` applies the page's value here, with the page's own time
  kept as this mark's time so it is not pushed back;
- same value → nothing.

A local mark or unmark is also sent at once, off the marking thread; a failure
there queues that page for the next look. Nothing here may break
marking a note studied: every failure is a line in the log, and the task keeps
its mark.

``CHECK_SECONDS`` is four hours (owner, 2026-12-11: "本机别半小时问一次"). A
mark made on the phone matters to this machine when he next opens the note
here, and a mark made here is pushed at once anyway, so a slow pull costs
little. The faster rhythm was set while the page lived on Vercel Blob, whose
Hobby allowance (2,000 list operations a month, shared by every project on the
account) ran out on 2026-12-07 and suspended the page; it now lives in an OSS
bucket that bills per request, and a look stays a single list plus one read per
changed note. The first look after a restart has no `since` and reads every
note once.

Only the page's id, kept on the task as ``result.review_page``, ties the two.
With no page token set, or on a test copy, this does nothing at all.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from backend.core import job_store, review_page, study_record, test_copy

logger = logging.getLogger(__name__)

CHECK_SECONDS = 4 * 3600.0

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="study-page")
# The `now` of the previous answer: only what the page wrote after it is read
# again. In memory only; a restart reads everything once.
_since: str | None = None
# An unsuccessful POST leaves no change in the site's next delta. Keep just
# the page identities, never an old mark. A restart already reads every note.
_retry_lock = threading.Lock()
_retries: dict[tuple[str, str], object] = {}


def _retry(task_id: str, page_id: str) -> None:
    with _retry_lock:
        _retries[task_id, page_id] = object()


# Warnings about one note's page, once per process run instead of every look.
_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key in _warned:
        return
    _warned.add(key)
    logger.warning(message, *args)


def enabled() -> bool:
    """Only when the page is set up, and never on a copy of the task database:
    its tasks still point at the owner's real page."""
    return review_page.enabled() and not test_copy.enabled()


def _site_notes(since: str | None) -> tuple[dict[str, dict[str, Any]], int, str]:
    """The notes whose 学完了 changed since ``since``, by page id, how many the
    page could not read this time (left alone until a later look), and the
    moment to ask from next time."""
    url = f"{review_page._base()}/api/studied"
    if since:
        url += "?since=" + urllib.parse.quote(since, safe="")
    request = urllib.request.Request(
        url,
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
    return found, skipped, str(body.get("now") or "")


def _send(page_id: str, studied: bool, at: int) -> dict[str, Any]:
    """One note's 学完了 to the page, and what the page stored for it."""
    payload = json.dumps({"id": page_id, "studied": studied, "at": at}).encode()
    request = urllib.request.Request(
        f"{review_page._base()}/api/studied",
        data=payload,
        headers={"content-type": "application/json", "authorization": f"Bearer {review_page._token()}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as answer:
        body = json.loads(answer.read())
    if not isinstance(body, dict) or body.get("ok") is not True:
        raise ValueError("study change not confirmed")
    if body.get("stale") and (not isinstance(body.get("studied"), bool) or not _moment(body.get("studiedAt"))):
        raise ValueError("missing study state in conflict response")
    return body


def _send_or_retry(task_id: str, page_id: str, studied: bool, at: int) -> dict[str, Any]:
    try:
        return _send(page_id, studied, at)
    except Exception as exc:  # noqa: BLE001 - a failed send never undoes a local mark
        # A deleted page cannot accept a change. A new publish will appear in the delta.
        if not isinstance(exc, urllib.error.HTTPError) or exc.code != 404:
            _retry(task_id, page_id)
        _warn_once(f"{task_id}:push", "could not send 学完了 of %s to the review page: %s", task_id, exc)
        return {}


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
    global _since

    if not enabled():
        return []
    with _retry_lock:
        pending = _retries.copy()
    try:
        notes, skipped, now = _site_notes(_since)
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("could not read 学完了 from the review page: %s", exc)
        return []
    if skipped:
        # Read them again next time rather than step past them.
        logger.warning("the review page could not read %s notes this time; they are checked again later", skipped)
    complete = not skipped

    changed: list[str] = []
    for task_id, page_id, stored, changed_at in job_store.list_review_pages():
        try:
            note = notes.get(page_id)
            if note is None and (not _since or skipped or (task_id, page_id) not in pending):
                continue
            mark = _mark_of(stored)
            local_value = mark is not None
            # A mark made before this kept its own time; that is when it changed.
            local_at = changed_at or str((mark or {}).get("at") or "")
            site_at = str((note or {}).get("studiedAt") or "")
            if note is not None and bool(note.get("studied")) == local_value:
                continue
            # On a quiet page the POST itself checks for a newer phone mark.
            if local_at and (note is None or study_record.later(local_at, site_at)):
                body = _send_or_retry(task_id, page_id, local_value, _at_millis(local_at))
                if body.get("stale") and _adopt(task_id, page_id, body):
                    changed.append(task_id)
            elif site_at:
                # The page is later, or the two are at the same moment and the
                # page's value is the one that stands. mark re-reads the task
                # under its own lock, so a change made here after this look was
                # taken still wins if it is later.
                applied = study_record.mark(task_id, studied=bool(note.get("studied")), verdict=None,
                                            changed_at=site_at, page_id=page_id)
                if not applied.get("unchanged"):
                    changed.append(task_id)
        except Exception as exc:  # noqa: BLE001 - one note must not stop the rest
            complete = False
            _warn_once(f"{task_id}:check", "could not sync 学完了 of %s with the review page: %s", task_id, exc)
    if complete:
        if now:
            _since = now
        with _retry_lock:
            for key, attempt in pending.items():
                # A push that failed during this check still needs its turn.
                if _retries.get(key) is attempt:
                    del _retries[key]
    return changed


def _adopt(task_id: str, page_id: str, body: dict[str, Any]) -> bool:
    """The page refused a push because its own change is later: take that one
    here, so the two agree on the page's value. True when this machine changed."""
    studied_at = str(body.get("studiedAt") or "")
    if not studied_at:
        return False
    try:
        applied = study_record.mark(task_id, studied=bool(body.get("studied")), verdict=None,
                                    changed_at=studied_at, page_id=page_id)
        return not applied.get("unchanged")
    except Exception as exc:  # noqa: BLE001 - the next look tries again
        _retry(task_id, page_id)
        _warn_once(f"{task_id}:adopt", "could not take the page's 学完了 of %s: %s", task_id, exc)
        return False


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
    body = _send_or_retry(task_id, page_id, studied, _at_millis(changed_at))
    if body.get("stale"):
        _adopt(task_id, page_id, body)
        return False
    return bool(body.get("ok"))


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
            # Same rhythm: old clips a publish had to leave behind (C8).
            review_page.schedule_sweep()
            time.sleep(CHECK_SECONDS)

    threading.Thread(target=loop, name="study-page", daemon=True).start()
