"""The link list reads every link task, not only the ones among the newest tasks.

Requirements (2026-11-29 delivery review, `docs/01-待办.md` 「可靠」): the list
kept the newest 200 tasks and filtered them by ``metadata.route`` in Python, so
a link task older than that never appeared, and ``has_more`` was worked out on
an unfiltered window. The rule is applied by the database, before the limit:

- a link task below 249 newer tasks is still in the list, and no local task
  appears beside it;
- ``has_more`` counts the link tasks left, not the tasks of every kind.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import job_store, link_submission
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers.local_agent import router as agent_router
from backend.routers.local_video_sources import router as link_router

_TOKEN = "link-paging-token"
_HEADERS = {"x-fluentflow-access-token": _TOKEN}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    app = FastAPI()
    app.include_router(agent_router)
    app.include_router(link_router)
    return TestClient(app)


def _link_ids() -> list[str]:
    return [
        job["task_id"]
        for job in job_store.list_jobs(limit=None, client_id=LOCAL_OWNER_ID, include_result=False)
        if (job.get("metadata") or {}).get("route") == link_submission._ROUTE
        or (job.get("metadata") or {}).get("agent_input_type") == "video_link"
    ]


@pytest.fixture(autouse=True)
def only_this_file_link_tasks():
    """Link tasks other tests left behind would break the exact counts here;
    the list is read from the database, so they are cleared and left clear."""

    def clear() -> None:
        job_store.delete_jobs(_link_ids(), client_id=LOCAL_OWNER_ID)

    clear()
    yield
    clear()


def _link(*, age_days: float = 0) -> str:
    task_id = f"link-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, stage="done",
        source_type="video_link", source_filename="一门课",
        metadata={"route": link_submission._ROUTE, "video_source_url": "https://example.com/v/1"},
    )
    if age_days:
        _age(task_id, age_days)
    return task_id


def _local() -> str:
    task_id = f"local-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, stage="done",
        source_filename="本机录像.mp4",
    )
    return task_id


def _age(task_id: str, days: float) -> None:
    """Move a task back in time, so the newest-first order is certain (rows
    written in the same second tie)."""
    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with sqlite3.connect(job_store.DEFAULT_DB_PATH) as conn:
        conn.execute("UPDATE jobs SET updated_at = ?, created_at = ? WHERE task_id = ?", (stamp, stamp, task_id))


def test_a_link_task_below_two_hundred_newer_tasks_is_still_listed():
    oldest = _link(age_days=2)
    for _ in range(249):
        _local()

    jobs = link_submission.list_link_jobs(limit=50, client_id=LOCAL_OWNER_ID)

    assert [job["task_id"] for job in jobs] == [oldest], "本机任务不进链接列表，两百条之后的老链接也还在"


def test_has_more_counts_the_link_tasks_left(client):
    # Every link is older than the 200 local tasks above it: a window of the
    # newest tasks holds none of them, so ``has_more`` has to count the links.
    links = {_link(age_days=2) for _ in range(60)}
    for _ in range(200):
        _local()

    first = client.get("/agent/v1/video-sources/jobs?limit=50", headers=_HEADERS).json()
    every = client.get("/agent/v1/video-sources/jobs?limit=100", headers=_HEADERS).json()

    assert len(first["jobs"]) == 50 and first["has_more"] is True
    assert {job["task_id"] for job in first["jobs"]} <= links, "本机任务不混进链接列表"
    assert len(every["jobs"]) == 60 and every["has_more"] is False


def test_agent_link_list_counts_both_sources_before_paging_and_keeps_the_page_scope(client):
    page_id = _link(age_days=2)
    agent_id = f"agent-link-{uuid.uuid4().hex[:10]}"
    metadata = {"route": "/agent/v1/tasks", "agent_input_type": "video_link",
                "video_source_url": "https://example.com/agent"}
    job_store.upsert_job(task_id=agent_id, status="completed", client_id=LOCAL_OWNER_ID, metadata=metadata)
    _age(agent_id, 1)
    other_id = agent_id + "-other"
    job_store.upsert_job(task_id=other_id, status="completed", client_id="another-user", metadata=metadata)
    local_id = agent_id + "-local"
    job_store.upsert_job(task_id=local_id, status="completed", client_id=LOCAL_OWNER_ID,
                         metadata={"route": "/agent/v1/tasks", "agent_input_type": "local_file"})
    try:
        first = client.get("/agent/v1/video-sources/jobs?limit=1", headers=_HEADERS).json()
        assert first["jobs"][0]["task_id"] == agent_id and first["has_more"]
        assert first["jobs"][0]["link"] == metadata["video_source_url"]
        both = client.get("/agent/v1/video-sources/jobs?limit=2", headers=_HEADERS).json()
        assert [job["task_id"] for job in both["jobs"]] == [agent_id, page_id]
        assert not both["has_more"]
        page = client.get("/video-sources/jobs").json()
        assert [job["task_id"] for job in page["jobs"]] == [page_id]
    finally:
        job_store.delete_jobs([agent_id, local_id], client_id=LOCAL_OWNER_ID)
        job_store.delete_jobs([other_id], client_id="another-user")
