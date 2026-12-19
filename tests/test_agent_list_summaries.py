"""An agent's task list is read from each record's summary, not its whole result.

Requirements (to-do 2026-11-30, 效率):

- Listing tasks read every task's whole result — segments and all, several MB a
  task — only to sort and filter it; 300 tasks took noticeably long. The list
  reads the part each result keeps for lists instead (``summary_markdown``'s
  first 240 characters, ``summary_chars``, the title fields), as the page's
  ``GET /jobs`` already does.
- What an agent gets back does not change: the same fields in the same order,
  the same filters, and the page's order (live, then pinned, then by time).
- A query still finds a record by its note's title, which is the note's first
  heading even when that heading sits past the 240 characters the list keeps
  of the note (the title is read from the whole stored note, not the preview).
"""

from __future__ import annotations

import sqlite3
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import job_store
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers.agent_v1 import tasks
from backend.routers.local_agent import router as agent_router

_TOKEN = "local-secret-token"
_HEADERS = {"x-fluentflow-client-id": "desktop-a", "x-fluentflow-access-token": _TOKEN}

# The row ``list_tasks`` answers with, in the order it builds it.
_FIELDS = ["task_id", "title", "note_title", "created_at", "status", "has_note", "note_chars",
           "studied", "pinned", "problem", "problem_reason", "problem_auto_solved_by", "problem_dismissed"]


@pytest.fixture(autouse=True)
def remove_the_tasks_this_file_seeds():
    """This file writes real rows into the session's job database; later tests
    that create the whole app (whose startup recovery marks running tasks as
    cut off by a restart) must not see them."""
    before = {job["task_id"] for job in job_store.list_jobs(limit=None, include_result=False)}
    yield
    after = {job["task_id"] for job in job_store.list_jobs(limit=None, include_result=False)}
    job_store.delete_jobs(sorted(after - before))


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    app = FastAPI()
    app.include_router(agent_router)
    return TestClient(app)


def _task(*, title: str, status: str = "completed", result: dict | None = None,
          metadata: dict | None = None) -> str:
    task_id = f"sum-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status=status, client_id=LOCAL_OWNER_ID,
        source_filename=f"{title}.mp4", result=result,
        metadata={"display_title": title, **(metadata or {})},
    )
    return task_id


def _note(markdown: str = "# 笔记\n\n正文") -> dict:
    return {"summary_status": "completed", "summary_markdown": markdown}


def _written_at(task_id: str, when: str) -> None:
    """Set when the record was last written: the order the list sorts by."""
    with sqlite3.connect(job_store.DEFAULT_DB_PATH) as conn:
        conn.execute("UPDATE jobs SET updated_at = ? WHERE task_id = ?", (when, task_id))


# ── what the list is read from ──────────────────────────────────────────────

def test_listing_tasks_reads_summaries_not_whole_results(client, monkeypatch):
    """A result's segments can be several MB; the answer must not decode them."""
    marker = uuid.uuid4().hex[:6]
    segments = [{"start": float(index), "end": float(index + 1), "text": "这一句是转录稿里的一句话，用来撑起结果的大小。" * 20}
                for index in range(1500)]
    seeded = [
        _task(title=f"列摘要{marker} {index}",
              result={"summary_status": "completed", "summary_markdown": "# 笔记\n正文",
                      "raw_segments": segments, "display_segments": segments})
        for index in range(3)
    ]

    reads: list[dict] = []

    def spy(**kwargs):
        reads.append(kwargs)
        return job_store.list_jobs(**kwargs)

    monkeypatch.setattr(tasks, "list_jobs", spy)

    body = client.get("/agent/v1/tasks", headers=_HEADERS,
                      params={"query": marker, "has_note": True}).json()

    assert sorted(row["task_id"] for row in body["tasks"]) == sorted(seeded)
    # Every read of the list asks for the summary; no task's whole result
    # (its segments included) is decoded to sort or filter it.
    assert reads, "the list was not read through job_store.list_jobs at all"
    assert [read.get("include_result") for read in reads] == [False] * len(reads), reads


# ── the answer the agent gets ───────────────────────────────────────────────

def test_the_answer_keeps_the_fields_the_order_and_the_filters(client):
    marker = uuid.uuid4().hex[:6]
    # The note's first heading past the 240 characters the list keeps of a note.
    heading = f"藏在后面的标题{marker}"
    long_note = "前言。" * 100 + "\n# " + heading + "\n\n正文"
    assert 240 < long_note.index("#")

    running = _task(title=f"列{marker} 正在转", status="running", result={"summary_status": "pending"})
    plain = _task(title=f"列{marker} 没笔记", result={"summary_status": "skipped"})
    studied = _task(title=f"列{marker} 学完的", result=_note(),
                    metadata={"studied": {"at": "2026-11-29T20:00:00+08:00", "course": "课程"}})
    hidden = _task(title=f"列{marker} 长笔记", result={"summary_markdown": long_note})
    pinned = _task(title=f"列{marker} 置顶的", result=_note())

    _written_at(running, "2026-11-29T10:00:00+08:00")
    _written_at(plain, "2026-11-29T09:00:00+08:00")
    _written_at(studied, "2026-11-29T08:00:00+08:00")
    _written_at(hidden, "2026-11-29T07:00:00+08:00")
    _written_at(pinned, "2026-11-29T06:00:00+08:00")
    pinned_response = client.post(f"/agent/v1/tasks/{pinned}/pin", headers=_HEADERS, json={"pinned": True})
    assert pinned_response.status_code == 200

    def listed(**params) -> list[dict]:
        body = client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": marker, **params}).json()
        return body["tasks"]

    # Live first, then the pinned one, then by time, newest first.
    rows = listed()
    assert [row["task_id"] for row in rows] == [running, pinned, plain, studied, hidden]
    # One row, the same fields, in the same order as before the change.
    assert all(list(row) == _FIELDS for row in rows)
    by_id = {row["task_id"]: row for row in rows}
    assert by_id[running]["status"] == "running" and by_id[running]["has_note"] is False
    assert by_id[plain]["note_title"] == "" and by_id[plain]["has_note"] is False
    assert by_id[plain]["note_chars"] == 0
    assert by_id[studied]["studied"] is True and by_id[studied]["has_note"] is True
    assert by_id[pinned]["pinned"] is True
    assert by_id[hidden]["note_title"] == heading
    assert by_id[hidden]["note_chars"] == len(long_note.strip())

    # A query still finds the record by the note's heading.
    found = client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": heading}).json()["tasks"]
    assert [row["task_id"] for row in found] == [hidden]

    # The filters keep what the page's list keeps.
    assert [row["task_id"] for row in listed(has_note=True)] == [pinned, studied, hidden]
    assert [row["task_id"] for row in listed(has_note=False)] == [running, plain]
    assert [row["task_id"] for row in listed(studied=True)] == [studied]
    assert [row["task_id"] for row in listed(pinned=True)] == [pinned]

    # The cap and has_more are the page's list's too.
    body = client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": marker, "limit": 2}).json()
    assert len(body["tasks"]) == 2 and body["has_more"] is True


@pytest.mark.parametrize("suffix", ["short", "long" * 150])
def test_find_a_short_source_without_reading_the_transcript(client, suffix):
    link = "https://example.org/" + suffix
    task = _task(title="duration-example", metadata={"video_source_url": link},
                 result={"audio_duration_seconds": 90})
    rows = client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": "duration-example"}).json()["tasks"]
    row = next(r for r in rows if r["task_id"] == task)
    assert row["minutes"] == 1.5
    if suffix == "short":
        assert row["link"] == link
    else:
        assert row["link_omitted"] and "link" not in row
    detail = client.get(f"/agent/v1/tasks/{task}", headers=_HEADERS).json()["task"]
    assert detail["link"] == link and detail["minutes"] == row["minutes"]
