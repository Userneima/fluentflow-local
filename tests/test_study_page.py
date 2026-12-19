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
import re
import urllib.error
import uuid
from datetime import datetime, timezone

import pytest

import backend.core.note_feedback as nf
import backend.core.study_page as sp
from backend.core import study_record
from backend.core.job_store import get_job, upsert_job
from backend.core.local_request_scope import LOCAL_OWNER_ID

EARLY = "2026-12-03T07:00:00.000+00:00"
SITE = "2026-12-03T08:00:00.000Z"
LOCAL = "2026-12-03T09:00:00.000+00:00"
NOW = "2026-12-03T10:00:00.000Z"


@pytest.fixture(autouse=True)
def skill_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FLUENTFLOW_NOTE_SKILL_DIR", str(tmp_path / "mine"))
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(sp.test_copy, "enabled", lambda: False)
    monkeypatch.setattr(sp, "_since", None)
    monkeypatch.setattr(sp, "_retries", {})
    monkeypatch.setattr(sp, "_warned", set())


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


def _site(notes: dict[str, dict], sent: list[dict] | None = None, skipped: int = 0, now: str = NOW):
    """A stand-in for the page: answers GET /api/studied, records POSTs."""
    sent = sent if sent is not None else []

    def fake_open(request, timeout=30):
        if request.get_method() == "GET":
            return Answer({"notes": list(notes.values()), "skipped": skipped, "now": now})
        body = json.loads(request.data)
        sent.append(body)
        return Answer({"ok": True, "stale": False, "studied": body["studied"], "studiedAt": SITE})

    return fake_open, sent


def _storing_site(notes: dict[str, dict], failures: int = 0, now: str = NOW):
    """A page that keeps what was pushed, like the real one, and refuses the
    first ``failures`` pushes."""
    state = {"fail": failures}
    sent: list[dict] = []

    def moment(at: int) -> str:
        return datetime.fromtimestamp(at / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def fake_open(request, timeout=30):
        if request.get_method() == "GET":
            # No writes since the previous check means an empty delta.
            rows = [] if "since=" in request.full_url else list(notes.values())
            return Answer({"notes": rows, "skipped": 0, "now": now})
        body = json.loads(request.data)
        sent.append(dict(body))
        if state["fail"]:
            state["fail"] -= 1
            raise urllib.error.URLError("down")
        note = notes.setdefault(body["id"], {"id": body["id"], "studied": False, "studiedAt": None})
        stored = note.get("studiedAt")
        if stored is None or body["at"] > datetime.fromisoformat(stored.replace("Z", "+00:00")).timestamp() * 1000:
            note["studied"] = body["studied"]
            note["studiedAt"] = moment(body["at"])
        return Answer({"ok": True, "stale": False, "studied": note["studied"], "studiedAt": note["studiedAt"]})

    return fake_open, notes, sent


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


def test_a_change_made_here_wins_over_a_page_change_already_read(monkeypatch):
    task_id, page = _task(changed=LOCAL)
    # What check() does with a snapshot taken before the local change landed.
    study_record.mark(task_id, studied=True, changed_at=SITE, page_id=page)

    assert study_record.studied_of(get_job(task_id)) is None
    assert get_job(task_id)["metadata"]["studied_changed_at"] == LOCAL


def test_a_snapshot_taken_before_a_change_here_does_not_win(monkeypatch):
    # check() looked, then he unstudied it here: the look must not undo that.
    task_id, page = _task(changed=LOCAL)
    opened, sent = _site({page: {"id": page, "studied": True, "studiedAt": SITE}})
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)
    monkeypatch.setattr(sp.job_store, "list_review_pages", lambda: [(task_id, page, "", EARLY)])

    assert sp.check() == []
    assert study_record.studied_of(get_job(task_id)) is None
    assert get_job(task_id)["metadata"]["studied_changed_at"] == LOCAL
    assert sent == []


def test_a_change_from_another_page_is_not_taken(monkeypatch):
    task_id, _page = _task(changed=EARLY)
    study_record.mark(task_id, studied=True, changed_at=SITE, page_id="anotherpage")

    assert study_record.studied_of(get_job(task_id)) is None
    assert get_job(task_id)["metadata"]["studied_changed_at"] == EARLY


def test_a_failed_push_is_sent_again_on_the_next_look(monkeypatch):
    _task_id, page = _task(studied=LOCAL, changed=LOCAL)
    opened, notes, sent = _storing_site({page: {"id": page, "studied": False, "studiedAt": SITE}}, failures=1)
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    assert sp.check() == []
    assert notes[page]["studied"] is False
    assert sp.check() == []
    assert notes[page]["studied"] is True
    assert len(sent) == 2
    assert sp.check() == []
    assert len(sent) == 2


@pytest.mark.parametrize("during_check", [False, True])
def test_a_failed_local_push_reaches_a_quiet_page_even_after_a_delta_read(monkeypatch, during_check):
    task_id, page = _task(studied=LOCAL, changed=LOCAL)
    opened, notes, sent = _storing_site({page: {"id": page, "studied": False, "studiedAt": SITE}}, failures=1)
    reads = []
    sp._since = NOW

    def request_site(request, timeout=30):
        if request.get_method() == "GET":
            reads.append(request.full_url)
            if during_check and len(reads) == 1:
                assert not sp.push(task_id)
        return opened(request, timeout)

    monkeypatch.setattr(sp.urllib.request, "urlopen", request_site)
    if during_check:
        sp.check()
    else:
        assert not sp.push(task_id)
    assert not notes[page]["studied"]
    sp.check()
    assert notes[page]["studied"]
    sp.check()
    assert all("since=" in url for url in reads)
    assert len(sent) == 2


def test_retries_use_the_current_mark_and_stop_when_the_page_is_gone(monkeypatch):
    task_id, page = _task(studied=LOCAL, changed=LOCAL)
    sp._since = NOW
    sent = []

    def request_site(request, timeout=30):
        if request.get_method() == "GET":
            return Answer({"notes": [], "skipped": 0, "now": NOW})
        sent.append(json.loads(request.data))
        if len(sent) == 1:
            return Answer({"ok": False})
        raise urllib.error.HTTPError(request.full_url, 404, "gone", {}, None)

    monkeypatch.setattr(sp.urllib.request, "urlopen", request_site)
    monkeypatch.setattr(sp, "schedule_push", lambda task_id: None)
    assert not sp.push(task_id)
    study_record.mark(task_id, studied=False)
    sp.check()
    sp.check()
    assert [(body["id"], body["studied"]) for body in sent] == [(page, True), (page, False)]


def test_a_note_the_page_could_not_read_is_left_alone(monkeypatch, caplog):
    _task_id, page = _task(studied=LOCAL, changed=LOCAL)
    opened, sent = _site({}, skipped=1)
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    sp.check()
    assert sent == []
    assert "could not read 1 notes" in caplog.text


def test_a_failing_page_send_never_breaks_the_mark(monkeypatch):
    task_id, _page = _task()

    def broken(task_id: str) -> None:
        raise RuntimeError("executor closed")

    monkeypatch.setattr(sp, "schedule_push", broken)

    study_record.mark(task_id, studied=True)
    assert study_record.studied_of(get_job(task_id))["at"]


def test_a_push_sends_what_is_stored_when_it_runs(monkeypatch):
    task_id, page = _task()
    opened, notes, sent = _storing_site({page: {"id": page, "studied": False, "studiedAt": None}})
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)
    # Marking here would send at once; that is not what this test is about.
    monkeypatch.setattr(sp, "schedule_push", lambda task_id: None)
    study_record.mark(task_id, studied=True)
    study_record.mark(task_id, studied=False)

    assert sp.push(task_id) is True
    assert [(one["id"], one["studied"]) for one in sent] == [(page, False)]


def test_a_quiet_site_is_asked_only_for_what_changed_since_last_time(monkeypatch):
    assert sp.CHECK_SECONDS == 4 * 3600.0
    opened, _sent = _site({})
    urls: list[str] = []

    def fake_open(request, timeout=30):
        urls.append(request.full_url)
        return opened(request, timeout)

    monkeypatch.setattr(sp.urllib.request, "urlopen", fake_open)

    sp.check()
    assert "since=" not in urls[0]
    assert sp._since == NOW

    sp.check()
    assert "since=2026-12-03T10%3A00%3A00.000Z" in urls[1]


def test_a_note_the_page_could_not_read_is_read_again_next_time(monkeypatch):
    opened, _sent = _site({}, skipped=1)
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    sp.check()
    assert sp._since is None


def test_the_page_wins_a_tie_with_a_different_value(monkeypatch):
    task_id, page = _task(changed=SITE)
    opened, sent = _site({page: {"id": page, "studied": True, "studiedAt": SITE}})
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)

    assert sp.check() == [task_id]
    assert study_record.studied_of(get_job(task_id))["at"]
    assert sent == []


def test_an_immediate_push_refused_by_the_page_takes_its_value(monkeypatch):
    task_id, page = _task(studied=LOCAL, changed=LOCAL)
    later = "2026-12-03T09:30:00.000Z"

    def fake_open(request, timeout=30):
        return Answer({"ok": True, "stale": True, "studied": False, "studiedAt": later})

    monkeypatch.setattr(sp.urllib.request, "urlopen", fake_open)

    assert sp.push(task_id) is False
    assert study_record.studied_of(get_job(task_id)) is None
    assert get_job(task_id)["metadata"]["studied_changed_at"] == later


def test_a_cancel_from_the_page_keeps_the_record_and_its_verdict(monkeypatch):
    task_id, page = _task()
    monkeypatch.setattr(sp, "schedule_push", lambda task_id: None)
    study_record.mark(task_id, studied=True, verdict="good", changed_at=EARLY)
    record_id = get_job(task_id)["metadata"]["studied"]["record_id"]

    study_record.mark(task_id, studied=False, changed_at=SITE, page_id=page)
    assert study_record.studied_of(get_job(task_id)) is None
    assert any(one["id"] == record_id for one in nf.list_feedback())

    study_record.mark(task_id, studied=True, changed_at=LOCAL, page_id=page)
    assert study_record.studied_of(get_job(task_id))["verdict"] == "good"


def test_a_cancel_here_still_deletes_the_record(monkeypatch):
    task_id, _page = _task()
    monkeypatch.setattr(sp, "schedule_push", lambda task_id: None)
    study_record.mark(task_id, studied=True, verdict="good")
    record_id = get_job(task_id)["metadata"]["studied"]["record_id"]

    study_record.mark(task_id, studied=False)
    assert not any(one["id"] == record_id for one in nf.list_feedback())


def test_the_change_time_is_kept_at_milliseconds(monkeypatch):
    task_id, _page = _task()
    monkeypatch.setattr(sp, "schedule_push", lambda task_id: None)

    study_record.mark(task_id, studied=True)
    stamp = get_job(task_id)["metadata"]["studied_changed_at"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00", stamp), stamp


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


def test_a_local_click_is_newer_than_the_phone_change_it_replaces(monkeypatch):
    from datetime import timedelta

    task_id, page = _task()
    monkeypatch.setattr(sp, "schedule_push", lambda task_id: None)
    ahead = datetime.now(timezone.utc) + timedelta(minutes=2)
    seen = ahead.isoformat(timespec="milliseconds")
    study_record.mark(task_id, studied=True, changed_at=seen, page_id=page)
    study_record.mark(task_id, studied=False)
    cancelled = get_job(task_id)["metadata"]["studied_changed_at"]
    assert sp._at_millis(cancelled) == sp._at_millis(seen) + 1

    study_record.mark(task_id, studied=True)
    marked = get_job(task_id)["metadata"]["studied_changed_at"]
    assert sp._at_millis(marked) == sp._at_millis(cancelled) + 1
    opened, sent = _site({page: {"id": page, "studied": False, "studiedAt": cancelled}})
    monkeypatch.setattr(sp.urllib.request, "urlopen", opened)
    sp.check()
    assert sent == [{"id": page, "studied": True, "at": sp._at_millis(marked)}]
