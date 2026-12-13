"""Record management for agents (docs/方案/2026-11-29-agent-操控一切-缺口和计划.md,
第二个期「记录管理」).

Requirements:
- deleting a task needs ``confirm=true``; without it nothing is deleted;
- a pinned record comes first among the records an agent lists, as on the page;
- the restart-interrupted list says which tasks a restart cut off, and
  acknowledging them takes them off it;
- a long transcript is read a page at a time, every page exactly once, in order;
- a folder is submitted one task per file, and a file that cannot be read is
  answered with its reason instead of stopping the rest;
- ``list_tasks``' filters (has_note / studied / pinned) keep what the page's
  list keeps, read from the same stored fields as the page (summary_chars,
  metadata.studied, metadata.pinned_at).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import event_logger, job_store, task_actions, task_records, task_submission
from backend.core import note_progress as note_progress_core
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.core.media_preflight import MediaPreflightError, MediaPreflightResult
from backend.routers.agent_v1 import records
from backend.routers.local_agent import router as agent_router
from scripts import fluentflow_mcp_server as mcp
from scripts.fluentflow_mcp import core

_TOKEN = "local-secret-token"
_HEADERS = {"x-fluentflow-client-id": "desktop-a", "x-fluentflow-access-token": _TOKEN}


@pytest.fixture(autouse=True)
def remove_the_tasks_this_file_seeds():
    """This file writes real rows into the session's job database. Later tests
    create the whole app, whose startup recovery marks whatever is still
    running as cut off by a restart; the leftovers then show up in
    /jobs/interrupted and test_local_folder_intake (which expects an empty
    notice) fails on CI's single process, where it never did under -n."""
    before = {job["task_id"] for job in job_store.list_jobs(limit=None)}
    yield
    after = {job["task_id"] for job in job_store.list_jobs(limit=None)}
    job_store.delete_jobs(sorted(after - before))


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    # Deleting a task would otherwise walk the output folders of an id that
    # has none; the test is about what is written and refused, not the disk.
    monkeypatch.setattr(task_actions, "cleanup_task_all_files", lambda *args, **kwargs: None)
    app = FastAPI()
    app.include_router(agent_router)
    return TestClient(app)


def _task(*, title: str, status: str = "completed", result: dict | None = None,
          metadata: dict | None = None) -> str:
    task_id = f"rec-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status=status, client_id=LOCAL_OWNER_ID,
        source_filename=f"{title}.mp4", result=result, metadata={"display_title": title, **(metadata or {})},
    )
    return task_id


def _note(markdown: str = "# 笔记\n\n正文") -> dict:
    return {"summary_status": "completed", "summary_markdown": markdown}


# ── deleting ────────────────────────────────────────────────────────────────

def test_deleting_without_confirm_is_refused_and_names_the_task(client):
    task_id = _task(title="要删的这节课")

    response = client.post(f"/agent/v1/tasks/{task_id}/delete", headers=_HEADERS, json={})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "confirm_required"
    # The title comes with the refusal, so the agent can read it to the user
    # and call again without a second read.
    assert detail["title"] == "要删的这节课"
    assert "要删的这节课" in detail["message"]
    assert job_store.get_job(task_id) is not None


def test_deleting_with_confirm_removes_the_task(client):
    task_id = _task(title="真的删掉", result=_note())

    response = client.post(f"/agent/v1/tasks/{task_id}/delete", headers=_HEADERS, json={"confirm": True})

    assert response.status_code == 200
    assert response.json()["deleted"] is True
    assert job_store.get_job(task_id) is None


def test_a_task_still_working_is_not_deleted_even_with_confirm(client):
    task_id = _task(title="还在转", status="running")

    response = client.post(f"/agent/v1/tasks/{task_id}/delete", headers=_HEADERS, json={"confirm": True})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "running"
    assert job_store.get_job(task_id) is not None


def test_deleting_a_task_that_is_gone_is_404(client):
    response = client.post("/agent/v1/tasks/does-not-exist/delete", headers=_HEADERS, json={"confirm": True})
    assert response.status_code == 404


# ── pinning and the list's order ────────────────────────────────────────────

def test_a_pinned_record_comes_first_in_the_list(client):
    marker = uuid.uuid4().hex[:6]
    older = _task(title=f"记录{marker} 第一节", result=_note())
    newer = _task(title=f"记录{marker} 第二节", result=_note())

    pinned = client.post(f"/agent/v1/tasks/{older}/pin", headers=_HEADERS, json={"pinned": True})

    assert pinned.status_code == 200
    assert pinned.json()["pinned"] is True and pinned.json()["pinned_at"]
    listed = client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": marker}).json()["tasks"]
    assert listed[0]["task_id"] == older
    assert set(row["task_id"] for row in listed) == {older, newer}
    assert listed[0]["pinned"] is True and listed[1]["pinned"] is False


def test_unpinning_puts_the_record_back(client):
    marker = uuid.uuid4().hex[:6]
    first = _task(title=f"取消{marker} 第一节", result=_note())
    second = _task(title=f"取消{marker} 第二节", result=_note())
    listed_before = [row["task_id"] for row in
                     client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": marker}).json()["tasks"]]

    client.post(f"/agent/v1/tasks/{first}/pin", headers=_HEADERS, json={"pinned": True})
    unpinned = client.post(f"/agent/v1/tasks/{first}/pin", headers=_HEADERS, json={"pinned": False})

    assert unpinned.json()["pinned"] is False and unpinned.json()["pinned_at"] is None
    listed = [row["task_id"] for row in
              client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": marker}).json()["tasks"]]
    # Back where it was, not bumped to the top by the unpin.
    assert listed == listed_before
    assert set(listed) == {first, second}


def test_pinning_writes_the_pages_own_mark(client):
    task_id = _task(title="同一处判断", result=_note())
    before = job_store.get_job(task_id)["updated_at"]

    client.post(f"/agent/v1/tasks/{task_id}/pin", headers=_HEADERS, json={"pinned": True})

    job = job_store.get_job(task_id)
    assert job["metadata"]["pinned_at"]
    # Pinning is not a change to the task: unpinning must put it back where it was.
    assert job["updated_at"] == before


# ── restart interruptions ───────────────────────────────────────────────────

def _interrupted(*, acknowledged: bool = False) -> str:
    interruption = {"interrupted_at": "2026-11-29T09:00:00+08:00", "started": True, "stage": "stt"}
    if acknowledged:
        interruption["acknowledged_at"] = "2026-11-29T09:05:00+08:00"
    return _task(title=f"被打断 {uuid.uuid4().hex[:6]}", status="failed",
                 metadata={job_store.RESTART_INTERRUPTION_KEY: interruption})


def test_the_restart_interrupted_list_lists_and_acknowledges(client):
    task_id = _interrupted()

    listed = client.get("/agent/v1/interrupted", headers=_HEADERS).json()["tasks"]
    assert task_id in [row["task_id"] for row in listed]
    row = next(row for row in listed if row["task_id"] == task_id)
    assert row["started"] is True
    # A failed task with a source behind it can be retried; the answer says so.
    assert row["retryable"] in (True, False)

    acked = client.post("/agent/v1/interrupted/ack", headers=_HEADERS, json={"task_ids": [task_id]})

    assert acked.status_code == 200 and task_id in acked.json()["acknowledged"]
    still = client.get("/agent/v1/interrupted", headers=_HEADERS).json()["tasks"]
    assert task_id not in [row["task_id"] for row in still]


def test_an_acknowledged_interruption_is_not_listed(client):
    task_id = _interrupted(acknowledged=True)
    listed = client.get("/agent/v1/interrupted", headers=_HEADERS).json()["tasks"]
    assert task_id not in [row["task_id"] for row in listed]


# ── reading a transcript in pages ───────────────────────────────────────────

def test_a_long_transcript_is_read_in_pages_that_join_into_the_whole(client):
    lines = [f"{index:04d} " + "话" * 200 for index in range(150)]  # ~30,000 characters
    transcript = "\n".join(lines)
    task_id = _task(title="长课", result={"summary_status": "completed", "transcript_text": transcript})

    first = client.get(f"/agent/v1/tasks/{task_id}/transcript", headers=_HEADERS).json()
    assert first["part"] == 1 and first["total_parts"] > 1
    assert first["next_part"] == 2
    assert len(first["text"]) <= records.TRANSCRIPT_PAGE_CHARS

    pages = [first]
    part = first["next_part"]
    while part is not None:
        page = client.get(f"/agent/v1/tasks/{task_id}/transcript?part={part}", headers=_HEADERS).json()
        pages.append(page)
        part = page["next_part"]

    # The split is on line boundaries: joining the pages with a newline is the
    # whole transcript, and every line lands exactly once.
    assert "\n".join(page["text"] for page in pages) == transcript
    assert pages[-1]["part"] == first["total_parts"]
    assert [line for page in pages for line in page["text"].splitlines()] == lines


def test_the_corrected_transcript_is_the_one_read(client):
    task_id = _task(title="改过的", result={
        "transcript_text": "原话", "corrected_transcript_text": "改好的话\n第二句",
    })
    body = client.get(f"/agent/v1/tasks/{task_id}/transcript", headers=_HEADERS).json()
    assert body["text"] == "改好的话\n第二句"


def test_a_task_without_a_transcript_says_so(client):
    task_id = _task(title="没转录", result={"summary_status": "pending"})
    response = client.get(f"/agent/v1/tasks/{task_id}/transcript", headers=_HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "no_transcript"


def test_a_part_out_of_range_is_refused_with_the_page_count(client):
    task_id = _task(title="一页", result={"transcript_text": "短"})
    response = client.get(f"/agent/v1/tasks/{task_id}/transcript?part=2", headers=_HEADERS)
    assert response.status_code == 400
    assert "1 到 1" in response.json()["detail"]["message"]


# ── events and note progress ────────────────────────────────────────────────

def test_the_events_of_a_task_come_oldest_first(client):
    task_id = _task(title="有事件", result=_note())
    event_logger.log_event(task_id=task_id, event_name="source_queued", stage="queued", success=True)
    event_logger.log_event(task_id=task_id, event_name="stt_completed", stage="stt", success=True)

    body = client.get(f"/agent/v1/tasks/{task_id}/events", headers=_HEADERS).json()

    names = [event["name"] for event in body["events"] if event["name"].startswith(("source_", "stt_"))]
    assert names == ["source_queued", "stt_completed"]
    assert body["events"][-1]["ok"] is True


def test_note_progress_is_null_when_no_writer_is_on_the_task(client):
    task_id = _task(title="没在写", result=_note())
    body = client.get(f"/agent/v1/tasks/{task_id}/note-progress", headers=_HEADERS).json()
    assert body["progress"] is None and body["draft"] == ""


def test_note_progress_says_which_chapter_and_how_much(client):
    task_id = _task(title="正在写", result=_note(), status="running")
    note_progress_core.start(task_id, writer="fluentflow")
    note_progress_core.chapters(task_id, ["第一讲", "第二讲"])
    note_progress_core.chapter_done(task_id, 0)
    note_progress_core.text(task_id, "chapter:0", "第一节的正文")
    try:
        body = client.get(f"/agent/v1/tasks/{task_id}/note-progress", headers=_HEADERS).json()
    finally:
        note_progress_core.finish(task_id)

    progress = body["progress"]
    assert progress["chapters"] == [{"title": "第一讲", "done": True}, {"title": "第二讲", "done": False}]
    assert progress["written_chars"] == len("第一节的正文")
    assert body["draft"] == "第一节的正文"


# ── submitting a folder ─────────────────────────────────────────────────────

def _preflight_ok(path):
    return MediaPreflightResult(format_name="mov", audio_stream_count=1, duration_seconds=60.0,
                                enabled_guards=())


def test_a_folder_is_submitted_one_task_per_file_and_a_bad_file_says_why(client, monkeypatch, tmp_path):
    folder = tmp_path / "录像"
    folder.mkdir()
    for name in ("第一节.mp4", "第二节.mp4", "第三节.mp4"):
        (folder / name).write_bytes(b"not really a video, but the preflight is faked below")
    (folder / "坏的.mp4").write_bytes(b"")

    def preflight(path):
        if path.name == "坏的.mp4":
            raise MediaPreflightError("empty_file", "这个文件是空的。")
        return _preflight_ok(path)

    async def no_pipeline(*args, **kwargs):
        return False

    monkeypatch.setattr(task_submission, "preflight_media_file", preflight)
    monkeypatch.setattr(task_submission, "start_media_job_behind_queue", no_pipeline)

    response = client.post("/agent/v1/tasks/local-folder", headers=_HEADERS, json={"path": str(folder)})

    assert response.status_code == 200
    body = response.json()
    rows = {row["filename"]: row for row in body["tasks"]}
    assert set(rows) == {"第一节.mp4", "第二节.mp4", "第三节.mp4", "坏的.mp4"}
    queued = [rows[name] for name in ("第一节.mp4", "第二节.mp4", "第三节.mp4")]
    assert all(row["status"] == "queued" and row["task_id"] for row in queued)
    assert len({row["task_id"] for row in queued}) == 3
    assert job_store.get_job(queued[0]["task_id"])["status"] == "queued"
    assert rows["坏的.mp4"]["status"] == "rejected"
    assert "空" in rows["坏的.mp4"]["reason"]


def test_a_file_already_running_is_not_started_twice(client, monkeypatch, tmp_path):
    folder = tmp_path / "重交"
    folder.mkdir()
    (folder / "第一节.mp4").write_bytes(b"x")
    monkeypatch.setattr(task_submission, "preflight_media_file", _preflight_ok)

    async def no_pipeline(*args, **kwargs):
        return False

    monkeypatch.setattr(task_submission, "start_media_job_behind_queue", no_pipeline)

    first = client.post("/agent/v1/tasks/local-folder", headers=_HEADERS, json={"path": str(folder)}).json()
    again = client.post("/agent/v1/tasks/local-folder", headers=_HEADERS, json={"path": str(folder)}).json()

    assert first["tasks"][0]["status"] == "queued"
    assert again["tasks"][0]["status"] == "duplicate_of_active"
    assert again["tasks"][0]["task_id"] == first["tasks"][0]["task_id"]


# ── the list's filters answer what the page answers ─────────────────────────

def test_the_filters_keep_what_the_pages_list_keeps(client):
    marker = uuid.uuid4().hex[:6]
    # The page's 有笔记 reads result.summary_chars first, then the note's text.
    counted = _task(title=f"筛选{marker} 有笔记", result={"summary_chars": 42})
    written = _task(title=f"筛选{marker} 只有正文", result=_note("# 一节课"))
    none = _task(title=f"筛选{marker} 没笔记", result={"summary_status": "skipped"})
    studied = _task(title=f"筛选{marker} 学完了", result=_note(),
                    metadata={"studied": {"at": "2026-11-29T20:00:00+08:00", "course": "课程"}})
    pinned = _task(title=f"筛选{marker} 置顶", result=_note())
    client.post(f"/agent/v1/tasks/{pinned}/pin", headers=_HEADERS, json={"pinned": True})

    def ids(filters: dict) -> list[str]:
        return [row["task_id"] for row in
                client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": marker, **filters}).json()["tasks"]]

    assert set(ids({"has_note": True})) == {pinned, studied, written, counted}
    assert none not in ids({"has_note": True})
    assert ids({"has_note": False}) == [none]
    assert ids({"studied": True}) == [studied]
    assert ids({"pinned": True}) == [pinned]
    rows = {row["task_id"]: row for row in
            client.get("/agent/v1/tasks", headers=_HEADERS,
                       params={"query": marker, "has_note": True}).json()["tasks"]}
    assert rows[counted]["note_chars"] == 42 and rows[counted]["has_note"] is True
    assert rows[studied]["studied"] is True


# ── the MCP tools call these routes ─────────────────────────────────────────

def _install_mcp(monkeypatch, answers=None):
    calls = []

    def fake(method, api_base, path, **kwargs):
        calls.append((method, path, kwargs.get("payload")))
        return (answers or {}).get(path, {"ok": True})

    monkeypatch.setattr(core, "api_request", fake)
    return calls


def test_the_tools_call_the_record_routes(monkeypatch):
    calls = _install_mcp(monkeypatch)

    mcp.delete_task("t1", confirm=True)
    mcp.pin_task("t1", pinned=False)
    mcp.list_interrupted()
    mcp.ack_interruptions(["t1"])
    mcp.read_transcript("t1", part=2)
    mcp.task_events("t1")
    mcp.note_progress("t1")
    mcp.submit_local_folder("/Users/me/课")
    mcp.list_tasks(pinned=True)

    assert [(method, path) for method, path, _ in calls] == [
        ("POST", "/agent/v1/tasks/t1/delete"),
        ("POST", "/agent/v1/tasks/t1/pin"),
        ("GET", "/agent/v1/interrupted"),
        ("POST", "/agent/v1/interrupted/ack"),
        ("GET", "/agent/v1/tasks/t1/transcript?part=2"),
        ("GET", "/agent/v1/tasks/t1/events?offset=0"),
        ("GET", "/agent/v1/tasks/t1/note-progress?part=1"),
        ("POST", "/agent/v1/tasks/local-folder"),
        ("GET", "/agent/v1/tasks?query=&limit=20&pinned=true"),
    ]
    assert calls[0][2] == {"confirm": True}
    assert calls[1][2] == {"pinned": False}
    assert calls[3][2] == {"task_ids": ["t1"]}
    # A long answer is kept whole by the host, and both tools say how to read on.
    schema = {tool["name"]: tool for tool in mcp.TOOL_DEFINITIONS}
    for name in ("task_events", "note_progress", "read_transcript"):
        assert schema[name]["_meta"]["anthropic/maxResultSizeChars"] >= 200_000
    assert schema["task_events"]["inputSchema"]["properties"]["offset"]["default"] == 0
    assert schema["note_progress"]["inputSchema"]["properties"]["part"]["default"] == 1


def test_deleting_through_the_tool_without_confirm_sends_false(monkeypatch):
    calls = _install_mcp(monkeypatch)
    mcp.delete_task("t1")
    assert calls[0][2] == {"confirm": False}
    schema = {tool["name"]: tool for tool in mcp.TOOL_DEFINITIONS}
    assert schema["delete_task"]["inputSchema"]["required"] == ["confirm"]


def _mcp_through(client, monkeypatch):
    """The MCP tools talk to the real agent routes, through the test client."""
    from scripts.local_agent_client import FluentFlowApiError

    def send(method, api_base, path, **kwargs):
        response = client.request(method, path, json=kwargs.get("payload"), headers=_HEADERS)
        body = response.json()
        if response.status_code >= 400:
            detail = body.get("detail") if isinstance(body, dict) else None
            message = detail.get("message") if isinstance(detail, dict) else str(detail)
            raise FluentFlowApiError(message, status=response.status_code, payload=body)
        return body

    monkeypatch.setattr(core, "api_request", send)


# 2026-12-11: clearing 有问题 took 103 deletes, one call each. Several ids go in
# one call; without confirm it deletes nothing and names every title to read
# back; with confirm a refusal of one does not stop the others.
def test_several_tasks_are_named_first_then_deleted_in_one_call(client, monkeypatch):
    _mcp_through(client, monkeypatch)
    first, second = _task(title="失败的链接一"), _task(title="失败的链接二")
    running = _task(title="还在跑的", status="running")

    asked = mcp.delete_task(task_ids=[first, second, running])
    assert asked["code"] == "confirm_required" and asked["deleted"] == []
    assert [task["title"] for task in asked["tasks"]] == ["失败的链接一", "失败的链接二", "还在跑的"]
    assert job_store.get_job(first) is not None and job_store.get_job(second) is not None

    done = mcp.delete_task(task_ids=[first, second, running], confirm=True)
    assert done["deleted"] == [first, second]
    assert [(item["task_id"], item["code"], item["title"]) for item in done["failed"]] == [(running, "running", "还在跑的")]
    assert done["ok"] is False
    assert job_store.get_job(first) is None and job_store.get_job(second) is None
    assert job_store.get_job(running) is not None


def test_a_service_that_does_not_answer_is_tried_once_for_the_whole_list(monkeypatch):
    tried = []
    monkeypatch.setattr(core, "_agent_request", lambda *a, **k: tried.append(a) or {"ok": False, "error": "连不上"})
    answer = mcp.delete_task(task_ids=["a", "b", "c"], confirm=True)
    assert len(tried) == 1 and answer["error"] == "连不上" and answer["deleted"] == []


def test_a_refused_task_is_not_listed_as_deleted_when_the_service_stops_answering(monkeypatch):
    answers = iter([{"ok": True}, {"ok": False, "status": 409, "code": "running"}, {"ok": False, "error": "连不上"}])
    monkeypatch.setattr(core, "_agent_request", lambda *a, **k: next(answers))
    answer = mcp.delete_task(task_ids=["a", "b", "c"], confirm=True)
    assert answer["deleted"] == ["a"]


def test_delete_task_without_an_id_says_so(monkeypatch):
    calls = _install_mcp(monkeypatch)
    assert mcp.delete_task(confirm=True)["code"] == "no_task"
    assert calls == []


def test_events_come_in_pages_and_every_event_lands_once(client):
    task_id = _task(title="一串事件", result=_note())
    for index in range(5):
        event_logger.log_event(task_id=task_id, event_name=f"page_event_{index}", stage="stt", success=True)

    first = client.get(f"/agent/v1/tasks/{task_id}/events", headers=_HEADERS,
                       params={"offset": 0, "limit": 2}).json()
    assert [event["name"] for event in first["events"]] == ["page_event_0", "page_event_1"]
    assert first["next_offset"] == 2
    assert first["count"] >= 5

    rest = client.get(f"/agent/v1/tasks/{task_id}/events", headers=_HEADERS,
                      params={"offset": first["next_offset"], "limit": 100}).json()
    names = [event["name"] for event in first["events"] + rest["events"]]
    assert names == [f"page_event_{index}" for index in range(5)]
    assert rest["next_offset"] is None


def test_the_note_draft_comes_in_pages(client):
    task_id = _task(title="长笔记在写", result=_note(), status="running")
    paragraph = "字" * 9_000
    note_progress_core.start(task_id, writer="fluentflow")
    note_progress_core.chapters(task_id, ["第一讲", "第二讲"])
    for index in range(3):
        note_progress_core.text(task_id, f"chapter:{index}", f"{index}" + paragraph)
    full = "\n\n".join(f"{index}" + paragraph for index in range(3))
    try:
        first = client.get(f"/agent/v1/tasks/{task_id}/note-progress", headers=_HEADERS).json()
        assert first["total_parts"] > 1 and first["next_part"] == 2
        assert first["draft_chars"] == len(full)
        assert first["draft"] == full[:records.NOTE_DRAFT_PAGE_CHARS]
        second = client.get(f"/agent/v1/tasks/{task_id}/note-progress", headers=_HEADERS,
                            params={"part": 2}).json()
        assert second["draft"] == full[records.NOTE_DRAFT_PAGE_CHARS:records.NOTE_DRAFT_PAGE_CHARS * 2]
    finally:
        note_progress_core.finish(task_id)


def test_a_folder_title_does_not_name_every_file(client, monkeypatch, tmp_path):
    folder = tmp_path / "一批"
    folder.mkdir()
    for name in ("甲课.mp4", "乙课.mp4"):
        (folder / name).write_bytes(b"x")
    monkeypatch.setattr(task_submission, "preflight_media_file", _preflight_ok)

    async def no_pipeline(*args, **kwargs):
        return False

    monkeypatch.setattr(task_submission, "start_media_job_behind_queue", no_pipeline)

    body = client.post("/agent/v1/tasks/local-folder", headers=_HEADERS,
                       json={"path": str(folder), "options": {"title": "统一标题"}}).json()

    titles = [job_store.get_job(row["task_id"])["metadata"].get("display_title") for row in body["tasks"]]
    assert "统一标题" not in titles
    assert sorted(titles) == ["乙课", "甲课"]


# The page's rule, copied from frontend/src/lib/jobMappers.js
# (``sortJobsForHistoryView``) and the priorities its ``normalizeTaskState``
# feeds it: live tasks first, then the pinned ones (the latest pinned first),
# everything else by time, newest first. Copied, not imported: the page is
# JavaScript. Kept here so the agent's order and the page's cannot drift apart.
_PAGE_PRIORITY = {"uploading": 0, "running": 1, "queued": 2}


def _page_order(jobs):
    ordered = sorted(jobs, key=lambda job: str(job.get("updated_at") or ""), reverse=True)
    ordered = sorted(ordered, key=lambda job: str((job.get("metadata") or {}).get("pinned_at") or ""),
                     reverse=True)
    return sorted(
        ordered,
        key=lambda job: (_PAGE_PRIORITY.get(str(job.get("status") or ""), 3),
                         0 if (job.get("metadata") or {}).get("pinned_at") else 1),
    )


def test_the_agent_order_matches_the_pages_rule():
    jobs = [
        {"task_id": "running-new", "status": "running", "updated_at": "2026-11-29T09:00:00+08:00"},
        {"task_id": "queued-pinned", "status": "queued", "updated_at": "2026-11-29T08:00:00+08:00",
         "metadata": {"pinned_at": "2026-11-29T08:30:00+08:00"}},
        {"task_id": "uploading", "status": "uploading", "updated_at": "2026-11-29T07:00:00+08:00"},
        {"task_id": "done-pinned-old", "status": "completed", "updated_at": "2026-11-20T09:00:00+08:00",
         "metadata": {"pinned_at": "2026-11-21T09:00:00+08:00"}},
        {"task_id": "done-pinned-new", "status": "completed", "updated_at": "2026-11-22T09:00:00+08:00",
         "metadata": {"pinned_at": "2026-11-23T09:00:00+08:00"}},
        {"task_id": "done-newer", "status": "completed", "updated_at": "2026-11-25T09:00:00+08:00"},
        {"task_id": "done-older", "status": "failed", "updated_at": "2026-11-10T09:00:00+08:00"},
    ]
    assert [job["task_id"] for job in task_records.sort_records(jobs)] == \
           [job["task_id"] for job in _page_order(jobs)]
    # The rule itself, said plainly: still arriving or working (an upload is
    # not a record yet), then pinned newest first, then time.
    assert [job["task_id"] for job in task_records.sort_records(jobs)] == [
        "uploading", "running-new", "queued-pinned",
        "done-pinned-new", "done-pinned-old", "done-newer", "done-older",
    ]


def test_a_running_task_ranks_above_a_pinned_one(client):
    marker = uuid.uuid4().hex[:6]
    pinned = _task(title=f"排序{marker} 置顶的", result=_note())
    client.post(f"/agent/v1/tasks/{pinned}/pin", headers=_HEADERS, json={"pinned": True})
    running = _task(title=f"排序{marker} 在跑的", status="running")
    try:
        listed = [row["task_id"] for row in
                  client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": marker}).json()["tasks"]]
    finally:
        job_store.upsert_job(task_id=running, status="completed", client_id=LOCAL_OWNER_ID)
    assert listed == [running, pinned]


def test_agent_can_set_aside_and_restore_a_failed_record(client, monkeypatch):
    task_id = _task(title="Failed", status="failed")
    url = f"/agent/v1/tasks/{task_id}/problem-dismissed"
    assert client.post(url, headers=_HEADERS, json={"dismissed": "yes"}).status_code == 422
    for value in (True, False):
        reply = client.post(url, headers=_HEADERS, json={"dismissed": value})
        assert reply.json()["dismissed"] is value
        row = job_store.get_job(task_id)
        assert bool(job_store.problem_dismissed_at_of(row)) is value
        assert row["status"] == "failed"
    monkeypatch.setattr(core, "_agent_request", lambda method, path, **kw: (method, path, kw["payload"]))
    assert mcp.dismiss_problem(task_id) == ("POST", url, {"dismissed": True})


def test_renamed_record_is_found_under_both_titles(client):
    task = _task(title="original file", metadata={"record_name": "renamed lesson"}, result=_note())
    for query in ("original file", "renamed lesson"):
        rows = client.get("/agent/v1/tasks", headers=_HEADERS, params={"query": query}).json()["tasks"]
        assert next(row for row in rows if row["task_id"] == task)["title"] == "renamed lesson"
