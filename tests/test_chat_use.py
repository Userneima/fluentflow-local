"""A task kept out of 处理记录 because the user only wanted it read in the
conversation: marking it moves it to the page's own group, taking the mark back
returns it, and neither changes when the task itself was last updated.

Requirement (owner, 2026-12-01): some clips are a quick look while talking to
an agent — never revisited, cut never checked — and they should not crowd the
records page or ask about their cut.
"""

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core.job_store import chat_use_at_of, get_job, upsert_job
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.core import task_actions
from backend.routers.local_job_mutation import router

_HEADERS = {"x-fluentflow-client-id": "desktop-a"}


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _task() -> str:
    task_id = f"chat-{uuid.uuid4().hex}"
    upsert_job(task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, metadata={"display_title": "短片段"})
    return task_id


def test_marking_it_moves_the_record_and_leaves_updated_at_alone():
    task_id = _task()
    before = get_job(task_id)["updated_at"]

    marked = _client().post(f"/jobs/{task_id}/chat-use", json={"chat_use": True}, headers=_HEADERS)
    assert marked.status_code == 200
    body = marked.json()
    assert body["metadata"]["chat_use_at"]
    assert body["metadata"]["display_title"] == "短片段"
    assert body["updated_at"] == before
    assert "task_snapshot" in body and "activity" in body
    assert chat_use_at_of(get_job(task_id))

    back = _client().post(f"/jobs/{task_id}/chat-use", json={"chat_use": False}, headers=_HEADERS)
    assert back.status_code == 200
    assert not back.json()["metadata"].get("chat_use_at")
    assert get_job(task_id)["updated_at"] == before


def test_marking_twice_keeps_the_first_time():
    task_id = _task()
    first = _client().post(f"/jobs/{task_id}/chat-use", json={"chat_use": True}, headers=_HEADERS).json()
    again = _client().post(f"/jobs/{task_id}/chat-use", json={"chat_use": True}, headers=_HEADERS).json()
    assert again["metadata"]["chat_use_at"] == first["metadata"]["chat_use_at"]


def test_missing_task_is_404():
    assert _client().post("/jobs/nope/chat-use", json={"chat_use": True}, headers=_HEADERS).status_code == 404


def test_rejects_a_non_boolean():
    task_id = _task()
    response = _client().post(f"/jobs/{task_id}/chat-use", json={"chat_use": "yes"}, headers=_HEADERS)
    assert response.status_code == 422
    assert not get_job(task_id)["metadata"].get("chat_use_at")


def test_an_agent_submission_marks_it():
    """``chat_use`` on POST /agent/v1/tasks (the user said they only wanted a
    quick look): the mark is set once the task exists, on every submission
    path (``agent_v1.tasks._mark_chat_use``)."""
    from backend.routers.agent_v1.tasks import _mark_chat_use

    task_id = _task()
    _mark_chat_use(task_id, True, LOCAL_OWNER_ID)
    assert chat_use_at_of(get_job(task_id))

    other = _task()
    _mark_chat_use(other, False, LOCAL_OWNER_ID)
    assert not chat_use_at_of(get_job(other))

    # A task deleted between creation and the mark is not an error.
    _mark_chat_use("gone", True, LOCAL_OWNER_ID)


def test_the_action_refuses_a_non_boolean():
    task_id = _task()
    try:
        task_actions.mark_chat_use(task_id, "yes", client_id=LOCAL_OWNER_ID)
    except task_actions.Refused as exc:
        assert exc.code == "bad_chat_use"
    else:
        raise AssertionError("a non-boolean mark must be refused")
