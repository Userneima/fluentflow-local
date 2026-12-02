"""学完了 on the phone's page and here say the same thing.

From the requirement (owner, 2026-12-03):

- The page's change is newer than this machine's → this machine takes it, with
  the page's time kept so it is not sent back.
- This machine's change is newer → it is sent to the page.
- Same time, or the same value → nothing happens.
- Taking the mark back works both ways.
- A network failure changes nothing here: the local mark still works, and the
  next look tries again.
- With no page token set, nothing is asked of anyone.
"""

from __future__ import annotations

import json
import urllib.error
import uuid

import pytest

import backend.core.study_page as sp
from backend.core import study_record
from backend.core.job_store import get_job, upsert_job
from backend.core.local_request_scope import LOCAL_OWNER_ID

EARLY = "2026-12-03T07:00:00.000000+00:00"
SITE = "2026-12-03T08:00:00.000Z"
LOCAL = "2026-12-03T09:00:00.000000+00:00"


@pytest.fixture(autouse=True)
def skill_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FLUENTFLOW_NOTE_SKILL_DIR", str(tmp_path / "mine"))
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(sp.test_copy, "enabled", lambda: False)


class Answer:
    def __init__(self, body: dict) -> None:
        self._body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "Answer":
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _task(*, studied: str | None = None, changed: str | None = None) -> tuple[str, str]:
    """A finished task with a note and its own page on the phone; ``studied``
    is the mark's own time (None for not studied). Returns task id and page."""
    task_id = f"page-{uuid.uuid4().hex}"
    page = f"pg{uuid.uuid4().hex[:8]}"
    metadata = {"display_title": "第四课"}
    if studied is not None:
        metadata["studied"] = {"at": studied, "verdict": None, "course": "课", "record_id": ""}
    if changed is not None:
        metadata["studied_changed_at"] = changed
    upsert_job(
        task_id=task_id,
        status="completed",
        client_id=LOCAL_OWNER_ID,
        result={
            "summary_markdown": "# 第四课\n\n讲者说先找三个对手。\n",
            "display_title": "第四课",
            "review_page": {"id": page, "url": f"https://example.test/n/{page}", "key": "k"},
        },
        metadata=metadata,
    )
    return task_id, page


def _site(notes: dict[str, dict], sent: list[dict] | None = None):
    """A stand-in for the page: answers GET /api/studied, records POSTs."""
    sent = sent if sent is not None else []

    def fake_open(request, timeout=30):
        if request.get_method() == "GET":
            return Answer({"notes": list(notes.values())})
        body = json.loads(request.data)
        sent.append(body)
        return Answer({"ok": True, "stale": False, "studied": body["studied"], "studiedAt": SITE})

    return fake_open, sent


def test_the_pages_newer_mark_is_taken_here(monkeypatch):
    task_id, page = _task()
    opened, sent = _site({page: {"id": page, "studied": True, "studiedAt": SITE}})
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    assert sp.check() == [task_id]
    assert study_record.studied_of(get_job(task_id))["at"]
    assert get_job(task_id)["metadata"]["studied_changed_at"] == SITE
    assert sent == []


def test_a_newer_mark_here_is_sent_to_the_page(monkeypatch):
    task_id, page = _task(studied=LOCAL, changed=LOCAL)
    opened, sent = _site({page: {"id": page, "studied": False, "studiedAt": SITE}})
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    assert sp.check() == []
    assert [(one["id"], one["studied"]) for one in sent] == [(page, True)]
    assert sent[0]["at"] > 0
    assert study_record.studied_of(get_job(task_id))["at"]


def test_the_same_time_and_the_same_value_change_nothing(monkeypatch):
    same_time, page_one = _task(studied=SITE, changed=SITE)
    agree, page_two = _task(studied=LOCAL, changed=LOCAL)
    opened, sent = _site({
        page_one: {"id": page_one, "studied": True, "studiedAt": SITE},
        page_two: {"id": page_two, "studied": True, "studiedAt": EARLY},
    })
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    assert sp.check() == []
    assert sent == []
    assert get_job(same_time)["metadata"]["studied_changed_at"] == SITE
    assert get_job(agree)["metadata"]["studied_changed_at"] == LOCAL


def test_taking_the_mark_back_works_both_ways(monkeypatch):
    # The page's unmark wins when it is newer.
    from_page, page_one = _task(studied=EARLY, changed=EARLY)
    # This machine's unmark wins when it is newer.
    from_here, page_two = _task(changed=LOCAL)
    opened, sent = _site({
        page_one: {"id": page_one, "studied": False, "studiedAt": SITE},
        page_two: {"id": page_two, "studied": True, "studiedAt": SITE},
    })
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    sp.check()
    assert study_record.studied_of(get_job(from_page)) is None
    assert get_job(from_page)["metadata"]["studied_changed_at"] == SITE
    assert [(one["id"], one["studied"]) for one in sent] == [(page_two, False)]
    assert study_record.studied_of(get_job(from_here)) is None


def test_a_network_failure_leaves_the_local_mark_alone(monkeypatch):
    task_id, _page = _task()
    # The page's answer after the failure is a separate concern.
    monkeypatch.setattr(sp, "schedule_push", lambda task_id: None)

    def broken(request, timeout=30):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(sp.urllib.request, "urlopen", broken)

    assert sp.check() == []
    study_record.mark(task_id, studied=True)
    assert study_record.studied_of(get_job(task_id))["at"]


def test_without_a_token_nothing_is_asked(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "")
    task_id, _page = _task()
    calls: list[object] = []

    def never(request, timeout=30):
        calls.append(request)
        raise AssertionError("asked the page without a token")

    monkeypatch.setattr(sp.urllib.request, "urlopen", never)

    assert sp.check() == []
    assert sp.push(task_id) is False
    assert calls == []


def test_a_mark_made_here_is_sent_at_once(monkeypatch):
    task_id, _page = _task()
    scheduled: list[str] = []
    monkeypatch.setattr(sp, "schedule_push", scheduled.append)

    study_record.mark(task_id, studied=True)
    assert scheduled == [task_id]


def test_a_mark_taken_from_the_page_is_not_sent_back(monkeypatch):
    task_id, _page = _task()
    scheduled: list[str] = []
    monkeypatch.setattr(sp, "schedule_push", scheduled.append)

    study_record.mark(task_id, studied=True, changed_at=SITE)
    assert scheduled == []
