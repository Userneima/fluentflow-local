"""Pinning a record: it stays on top of the list until unpinned, and pinning
or unpinning never changes when the task itself was last updated (unpinning
must put the record back where it was)."""

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core.job_store import get_job, upsert_job
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers.local_job_mutation import router

_HEADERS = {"x-fluentflow-client-id": "desktop-a"}


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _task() -> str:
    task_id = f"pin-{uuid.uuid4().hex}"
    upsert_job(task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, metadata={"display_title": "长课"})
    return task_id


def test_pin_then_unpin_keeps_updated_at():
    task_id = _task()
    before = get_job(task_id)["updated_at"]

    pinned = _client().post(f"/jobs/{task_id}/pin", json={"pinned": True}, headers=_HEADERS)
    assert pinned.status_code == 200
    body = pinned.json()
    assert body["metadata"]["pinned_at"]
    assert body["metadata"]["display_title"] == "长课"
    assert body["updated_at"] == before
    assert "task_snapshot" in body and "activity" in body

    unpinned = _client().post(f"/jobs/{task_id}/pin", json={"pinned": False}, headers=_HEADERS)
    assert unpinned.status_code == 200
    assert not unpinned.json()["metadata"].get("pinned_at")
    assert get_job(task_id)["updated_at"] == before


def test_pinning_twice_keeps_the_first_pin_time():
    task_id = _task()
    first = _client().post(f"/jobs/{task_id}/pin", json={"pinned": True}, headers=_HEADERS).json()
    again = _client().post(f"/jobs/{task_id}/pin", json={"pinned": True}, headers=_HEADERS).json()
    assert again["metadata"]["pinned_at"] == first["metadata"]["pinned_at"]


def test_carrying_on_then_pinning_keeps_the_pin():
    """The reopen writes marks_changed_at too (to drop 不管了); a pin made
    after it must be the newer mark. It was written in local time while every
    other mark is UTC, so as text it won for hours and the pin looked like it
    did nothing (review of f5958d5b, N1)."""
    from datetime import datetime, timezone

    from backend.core import job_store

    task_id = _task()
    assert job_store.reopen_job(task_id)

    reopened = datetime.fromisoformat(job_store.get_job(task_id)["metadata"]["marks_changed_at"])
    # A time, not a local-time string: within a minute of now in UTC.
    assert abs((datetime.now(timezone.utc) - reopened).total_seconds()) < 60

    pinned = _client().post(f"/jobs/{task_id}/pin", json={"pinned": True}, headers=_HEADERS)
    assert pinned.status_code == 200
    metadata = pinned.json()["metadata"]
    assert metadata["pinned_at"]
    assert datetime.fromisoformat(metadata["marks_changed_at"]) > reopened


def test_pin_missing_task_is_404():
    assert _client().post("/jobs/nope/pin", json={"pinned": True}, headers=_HEADERS).status_code == 404


def test_pin_rejects_a_non_boolean():
    task_id = _task()
    response = _client().post(f"/jobs/{task_id}/pin", json={"pinned": "yes"}, headers=_HEADERS)
    assert response.status_code == 422
    assert not get_job(task_id)["metadata"].get("pinned_at")


def test_each_pin_and_unpin_says_when_the_marks_changed():
    """Pinning leaves updated_at alone, so the page tells a fresh pin from a
    reply read before it by metadata.marks_changed_at, which must move on
    every change, unpinning included."""
    task_id = _task()
    assert not get_job(task_id)["metadata"].get("marks_changed_at")
    pinned = _client().post(f"/jobs/{task_id}/pin", json={"pinned": True}, headers=_HEADERS).json()
    first = pinned["metadata"]["marks_changed_at"]
    assert first
    unpinned = _client().post(f"/jobs/{task_id}/pin", json={"pinned": False}, headers=_HEADERS).json()
    assert unpinned["metadata"]["marks_changed_at"] > first
