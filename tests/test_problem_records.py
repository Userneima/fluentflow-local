"""有问题 counts a record only while it still needs the user.

Requirements (owner, 2026-12-03): the 有问题 filter held 87 records, mostly
dead ends, burying the few that need action. Two rules shrink it, answered
once in ``problem_records`` for the page (``GET /jobs``'s ``problem``) and an
agent (``list_tasks``'s ``problem`` filter and ``problem_reason``):

- a problem whose same recording was processed again later and came out done
  (or only waiting on cut places) no longer counts;
- a problem the user said 不管了 about (``POST /jobs/{id}/problem-dismissed``)
  no longer counts, and stays in 全部.

The recording is the identity, not the title: a link by its address, a local
file by its path.
"""

from __future__ import annotations

import sqlite3
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

import pytest

from backend.core import job_store, problem_records
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers.local_agent import router as agent_router
from backend.routers.local_job_mutation import router as mutation_router
from backend.routers.local_jobs import router as jobs_router

_HEADERS = {"x-fluentflow-client-id": "desktop-a"}
_TOKEN = "local-secret-token"
_AGENT_HEADERS = {**_HEADERS, "x-fluentflow-access-token": _TOKEN}

NOTE = {"summary_status": "completed", "summary_markdown": "# 笔记\n\n正文", "summary_chars": 8}


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(mutation_router)
    app.include_router(jobs_router)
    return TestClient(app)


@pytest.fixture(autouse=True)
def remove_the_rows_this_file_seeds():
    """The rows are written into the session's job database; later tests that
    start the whole app must not find them."""
    before = {job["task_id"] for job in job_store.list_jobs(limit=None, include_result=False)}
    yield
    after = {job["task_id"] for job in job_store.list_jobs(limit=None, include_result=False)}
    job_store.delete_jobs(sorted(after - before))


def _task(*, status: str = "failed", title: str = "录像", created: str = "", result=None, metadata=None,
          error_reason=None, source_type=None) -> str:
    task_id = f"prob-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status=status, client_id=LOCAL_OWNER_ID,
        error_reason=error_reason, source_type=source_type,
        source_filename=f"{title}.mp4", result=result or {"summary_error": "broke"},
        metadata={"display_title": title, **(metadata or {})},
    )
    if created:
        with sqlite3.connect(job_store.DEFAULT_DB_PATH) as conn:
            conn.execute("UPDATE jobs SET created_at = ? WHERE task_id = ?", (created, task_id))
    return task_id


def _link(url: str) -> dict:
    return {"video_source_url": url}


def _path(path: str) -> dict:
    return {"folder_intake": {"original_path": path}}


def _report(jobs) -> dict:
    return problem_records.report(jobs)


def _entry(report: dict, task_id: str) -> dict:
    return report[task_id]


def test_a_later_success_of_the_same_link_solves_the_problem():
    url = "https://v.douyin.com/AbCdEf123/?share_source=copy_link&previous_page=app_code_link"
    old = _task(created="2026-11-01T10:00:00+08:00", metadata=_link(url), result={"summary_error": "下载失败"})
    retried = _task(status="completed", created="2026-11-02T10:00:00+08:00",
                    metadata=_link("https://v.douyin.com/AbCdEf123/"), result=dict(NOTE))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, old)["open"] is False
    # Still a problem by its own outcome; only the later run takes it out.
    assert _entry(report, old)["base"] is True
    assert _entry(report, old)["resolved_by"] == retried
    assert _entry(report, retried)["base"] is False
    assert _entry(report, retried)["open"] is False


def test_two_douyin_videos_behind_modal_id_are_not_one_source():
    """The share shape Douyin uses on feed pages: the video is only in
    ``modal_id``, so dropping query parameters merged different videos (review
    of a24361d6, B2)."""
    first = _task(created="2026-11-01T10:00:00+08:00",
                  metadata=_link("https://www.douyin.com/discover?modal_id=7411111111111111111"))
    _task(status="completed", created="2026-11-02T10:00:00+08:00",
          metadata=_link("https://www.douyin.com/discover?modal_id=7422222222222222222"), result=dict(NOTE))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, first)["open"] is True
    assert _entry(report, first)["resolved_by"] == ""


def test_two_tencent_videos_behind_vid_are_not_one_source():
    first = _task(created="2026-11-01T10:00:00+08:00",
                  metadata=_link("https://v.qq.com/x/cover/abc.html?vid=one"))
    second = _task(status="completed", created="2026-11-02T10:00:00+08:00",
                   metadata=_link("https://v.qq.com/x/cover/abc.html?vid=two"), result=dict(NOTE))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, first)["open"] is True
    assert _entry(report, second)["kind"] == "done"


def test_a_later_success_of_the_same_file_solves_the_problem():
    path = "/Users/me/Movies/课程/第三讲.mov"
    old = _task(created="2026-11-01T10:00:00+08:00", metadata=_path(path))
    retried = _task(status="completed", created="2026-11-01T12:00:00+08:00",
                    metadata=_path(path), result=dict(NOTE))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, old)["resolved_by"] == retried
    assert _entry(report, old)["open"] is False


def test_a_success_of_the_same_title_from_another_source_does_not_solve_it():
    old = _task(created="2026-11-01T10:00:00+08:00", title="周会", metadata=_path("/a/周会.mov"))
    other = _task(status="completed", created="2026-11-02T10:00:00+08:00", title="周会",
                  metadata=_path("/b/周会.mov"), result=dict(NOTE))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, old)["open"] is True
    assert _entry(report, old)["resolved_by"] == ""
    assert _entry(report, other)["open"] is False


def test_a_success_of_the_same_source_from_before_does_not_solve_it():
    """Only a later run counts: an earlier good take does not excuse the one
    that failed after it."""
    path = "/Users/me/Movies/课程/第四讲.mov"
    earlier = _task(status="completed", created="2026-11-01T08:00:00+08:00", metadata=_path(path), result=dict(NOTE))
    later = _task(created="2026-11-02T10:00:00+08:00", metadata=_path(path))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, earlier)["open"] is False
    assert _entry(report, later)["open"] is True


def test_a_different_fingerprint_at_the_same_path_is_not_the_same_recording():
    """The file at one path was replaced between the runs: the path is the
    same, the recording is not (review of a24361d6, M3)."""
    path = "/Users/me/Movies/课程/第五讲.mov"
    old = _task(created="2026-11-01T10:00:00+08:00",
                metadata={**_path(path), "original_fingerprint": "100:aaa"})
    replaced = _task(status="completed", created="2026-11-02T10:00:00+08:00",
                     metadata={**_path(path), "original_fingerprint": "100:bbb"}, result=dict(NOTE))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, old)["open"] is True
    assert _entry(report, old)["resolved_by"] == ""
    assert _entry(report, replaced)["open"] is False


def test_a_retry_says_which_task_it_came_from():
    """An old upload without a path or fingerprint still names its source."""
    old = _task(created="2026-11-01T10:00:00+08:00", title="老视频")
    retried = _task(status="completed", created="2026-11-02T10:00:00+08:00", title="老视频",
                    metadata={"retry_source_task_id": old}, result=dict(NOTE))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, old)["resolved_by"] == retried
    assert _entry(report, old)["open"] is False


def test_a_clip_kept_only_for_the_conversation_is_not_a_problem():
    """The page never counts those (they sit in their own group, 6.116), so
    the agent's count must not either (review of a24361d6, M5)."""
    clip = _task(metadata={"chat_use_at": "2026-12-01T06:00:00Z"})

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, clip)["kind"] == "failed"
    assert _entry(report, clip)["open"] is False


def test_a_link_that_turned_out_to_be_an_image_post_was_skipped_not_a_problem():
    """Owner, 2026-12-11: an image post is skipped, not reported. Other link
    failures, including a resolver that came back empty, still count."""
    from backend.core import video_source

    image = _task(error_reason=video_source.DOUYIN_IMAGE_POST_MESSAGE, source_type="video_link",
                  metadata=_link("https://www.douyin.com/video/7685602790785427109"))
    empty = _task(error_reason=video_source.DOUYIN_RESOLVER_EMPTY_MESSAGE, source_type="video_link",
                  metadata=_link("https://www.douyin.com/video/7690421521101718651"))
    gone = _task(error_reason=video_source.DOUYIN_NO_MEDIA_MESSAGE, source_type="video_link",
                 metadata=_link("https://www.douyin.com/video/7164398353051127040"))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, image)["kind"] == "failed"
    assert _entry(report, image)["base"] is False and _entry(report, image)["open"] is False
    assert _entry(report, empty)["open"] is True
    assert _entry(report, gone)["open"] is True


def test_the_report_says_why_in_the_words_the_card_shows():
    failed = _task(result={"summary_error": "这段录音里没检测到人声"})
    no_note = _task(status="completed", result={"summary_status": "failed", "summary_error": "模型没有回答"})
    cut_failed = _task(status="completed", result=dict(NOTE, debreath={"status": "failed"}))
    fine = _task(status="completed", result=dict(NOTE), metadata=_path("/ok/fine.mov"))

    report = _report(job_store.list_job_summaries(limit=None, client_id=LOCAL_OWNER_ID))
    assert _entry(report, failed)["reason"] == "这段录音里没检测到人声"
    assert _entry(report, no_note)["reason"] == "模型没有回答"
    assert _entry(report, cut_failed)["reason"] == "没去成气口"
    assert _entry(report, fine)["open"] is False and _entry(report, fine)["reason"] == ""


def test_saying_buguanle_takes_it_out_until_put_back():
    task_id = _task(metadata=_path("/d/一讲.mov"))
    before = job_store.get_job(task_id)["updated_at"]

    dismissed = _client().post(f"/jobs/{task_id}/problem-dismissed", json={"dismissed": True}, headers=_HEADERS)
    assert dismissed.status_code == 200
    body = dismissed.json()
    assert body["metadata"]["problem_dismissed_at"]
    assert body["updated_at"] == before
    assert "task_snapshot" in body and "activity" in body
    # The page drops this answer straight into its list: it must already say
    # the record no longer counts, not bring the count back.
    assert body["problem"]["open"] is False
    assert body["problem"]["dismissed_at"]

    listed = _client().get("/jobs", headers=_HEADERS).json()["jobs"]
    row = next(item for item in listed if item["task_id"] == task_id)
    assert row["problem"]["open"] is False
    assert row["problem"]["dismissed_at"]

    back = _client().post(f"/jobs/{task_id}/problem-dismissed", json={"dismissed": False}, headers=_HEADERS)
    assert back.status_code == 200
    assert not back.json()["metadata"].get("problem_dismissed_at")
    assert back.json()["problem"]["open"] is True
    listed = _client().get("/jobs", headers=_HEADERS).json()["jobs"]
    row = next(item for item in listed if item["task_id"] == task_id)
    assert row["problem"]["open"] is True


def test_carrying_on_takes_the_buguanle_mark_away():
    """He set it aside, then asked it to run again: what happens next is his
    to see again (review of a24361d6, M4)."""
    task_id = _task(status="failed", metadata={**_path("/h/三讲.mov"),
                                                "problem_dismissed_at": "2026-12-03T06:00:00Z"})
    assert job_store.problem_dismissed_at_of(job_store.get_job(task_id))

    assert job_store.reopen_job(task_id)

    assert job_store.problem_dismissed_at_of(job_store.get_job(task_id)) == ""


def test_the_mark_must_be_a_boolean():
    task_id = _task()
    refused = _client().post(f"/jobs/{task_id}/problem-dismissed", json={"dismissed": "yes"}, headers=_HEADERS)
    assert refused.status_code == 422


def test_a_dismissed_problem_stays_in_the_whole_list():
    task_id = _task(metadata=_path("/e/二讲.mov"))
    assert _client().post(f"/jobs/{task_id}/problem-dismissed", json={"dismissed": True}, headers=_HEADERS).status_code == 200
    ids = [row["task_id"] for row in _client().get("/jobs", headers=_HEADERS).json()["jobs"]]
    assert task_id in ids


def test_an_agent_finds_the_open_problems_with_the_reason(monkeypatch):
    marker = uuid.uuid4().hex[:6]
    path = f"/f/{marker}.mov"
    old = _task(created="2026-11-01T10:00:00+08:00", title=f"问题{marker} 旧的", metadata=_path(path),
                result={"summary_error": "这段录音里没检测到人声"})
    retried = _task(status="completed", created="2026-11-02T10:00:00+08:00", title=f"问题{marker} 重做",
                    metadata=_path(path), result=dict(NOTE))
    lonely = _task(title=f"问题{marker} 没人重做", metadata=_path(f"/g/{marker}.mov"),
                   result={"summary_error": "这个视频的下载地址打不开"})

    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    app = FastAPI()
    app.include_router(agent_router)
    client = TestClient(app)

    body = client.get("/agent/v1/tasks", headers=_AGENT_HEADERS,
                      params={"query": marker, "problem": True}).json()
    rows = {row["task_id"]: row for row in body["tasks"]}
    assert set(rows) == {lonely}
    assert rows[lonely]["problem"] is True
    assert rows[lonely]["problem_reason"] == "这个视频的下载地址打不开"
    assert rows[lonely]["problem_auto_solved_by"] is None

    everything = client.get("/agent/v1/tasks", headers=_AGENT_HEADERS, params={"query": marker}).json()["tasks"]
    by_id = {row["task_id"]: row for row in everything}
    assert by_id[old]["problem"] is False
    assert by_id[old]["problem_auto_solved_by"] == retried
    assert by_id[retried]["problem"] is False


def test_incremental_poll_returns_earlier_failures_resolved_by_a_retry_of_a_retry():
    first = _task(created="2026-11-01T10:00:00+08:00")
    second = _task(created="2026-11-02T10:00:00+08:00", metadata={"retry_source_task_id": first})
    unrelated = _task(created="2026-11-02T11:00:00+08:00")
    third = _task(status="completed", created="2026-11-03T10:00:00+08:00",
                  metadata={"retry_source_task_id": second}, result=dict(NOTE))
    with sqlite3.connect(job_store.DEFAULT_DB_PATH) as conn:
        conn.execute("UPDATE jobs SET updated_at = created_at WHERE task_id IN (?, ?, ?, ?)",
                     (first, second, third, unrelated))
    params = {"updated_since": "2026-11-03T09:00:00+08:00"}
    rows = {row["task_id"]: row for row in _client().get("/jobs", params=params, headers=_HEADERS).json()["jobs"]}
    assert third in rows and unrelated not in rows
    for earlier in (first, second):
        assert rows[earlier]["problem"]["resolved_by"] == third
        assert not rows[earlier]["problem"]["open"]
    assert len(_client().get("/jobs", params={**params, "limit": 1}, headers=_HEADERS).json()["jobs"]) == 1


def test_retry_history_stops_at_a_conflicting_fingerprint_and_handles_a_cycle():
    def row(key, origin, fingerprint, status):
        return {"task_id": key, "status": status, "created_at": f"2026-11-0{key}T00:00:00+00:00",
                "metadata": {"retry_source_task_id": origin, "original_fingerprint": fingerprint},
                "result": dict(NOTE) if status == "completed" else {}}

    rows = [row("1", "2", "original", "failed"), row("2", "1", "", "failed"),
            row("3", "2", "replacement", "completed")]
    result = problem_records.report(rows, {})
    assert result["1"]["open"] and result["2"]["resolved_by"] == "3"
