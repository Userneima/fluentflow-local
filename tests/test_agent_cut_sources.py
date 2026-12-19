"""The cut's reminders and handing its judgement back, the video links'
sources, the update check and stopping the service (plan 2026-11-29, phase 3).

Requirements:
- ``cut_reminders`` reads the places of a task's cut report still asking the
  user, and whether closing that judge's reminders is offered; closing works
  only when the page would offer it, and the page then reads the same standing;
- ``hand_cut_to_fluentflow`` stops a task from waiting for the agent, and is
  refused once it is no longer waiting;
- ``check_video_cookies`` answers whether a browser's login can be used, in a
  sentence, and refuses a browser the settings do not allow;
- ``list_link_jobs`` includes page and agent links, excluding local media;
- ``check_release`` answers with the version, the newest known one and the
  update command;
- ``stop_service`` is refused while a task runs (a note being written; not one
  waiting for the agent's cut), and otherwise asks for a graceful stop after
  the answer is sent, by the launcher's signal on each platform;
- calling it when nothing is running does not start a service just to stop it;
- the MCP tools call the routes their names say.
"""

from __future__ import annotations

import threading
import urllib.error
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import agent_cut, cut_trust, job_store, link_submission, local_config, release_check, service_stop
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers.local_agent import router as agent_router
from backend.routers.local_jobs import router as jobs_router
from backend.routers.local_video_sources import router as link_router
from scripts import fluentflow_mcp_server as mcp
from scripts.fluentflow_mcp import core

_TOKEN = "cut-sources-token"
_HEADERS = {"x-fluentflow-access-token": _TOKEN}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    app = FastAPI()
    app.include_router(agent_router)
    app.include_router(jobs_router)
    app.include_router(link_router)
    return TestClient(app)


def _place(key: str, index: int) -> dict:
    return {
        "key": key, "kind": "removed_talk", "action": "removed",
        "text": "去掉一句重复的话", "start": 10.0 + index, "end": 12.5 + index,
        "doubt": "拿不准这样处理对不对。",
    }


def _task(*, judge: str, answered: int = 0, asked: int = 1, task_id: str | None = None) -> str:
    """A completed task whose cut report asks about ``asked`` places, with the
    first ``answered`` of them agreed with by the user."""
    task_id = task_id or f"cut-{uuid.uuid4().hex[:10]}"
    keys = [f"removed_talk@{10 + index}.00-{12 + index}.50" for index in range(max(asked, answered))]
    verdicts = {
        key: {"verdict": "agree", "at": f"2026-11-2{index % 9}T10:00:00+00:00"}
        for index, key in enumerate(keys[:answered])
    }
    survey = {
        "judged_by": judge,
        "report": {"summary": "", "sections": [{
            "title": "需要你判断的", "judge": True, "folded": False,
            "items": [_place(key, index) for index, key in enumerate(keys)],
        }]},
        "verdicts": verdicts,
    }
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID,
        source_filename="一节课.mp4", result={"debreath": {"survey": survey}},
        metadata={"display_title": "一节课"},
    )
    return task_id


@pytest.fixture(autouse=True)
def fresh_tally():
    """The judge tally is cached; a task written by this test must be read."""
    cut_trust.forget()
    yield
    cut_trust.forget()


def _get(client, task_id: str) -> dict:
    response = client.get(f"/agent/v1/tasks/{task_id}/cut-reminders", headers=_HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def _choose(client, task_id: str, choice: str):
    return client.post(
        f"/agent/v1/tasks/{task_id}/cut-reminders", headers=_HEADERS, json={"choice": choice},
    )


def _offered_judge(prefix: str) -> str:
    """A judge the user agreed with 30 times over 5 recordings: closing its
    reminders is offered (``cut_trust.RELEASE_*``)."""
    judge = f"vision:claude-opus-{prefix}"
    for _ in range(cut_trust.RELEASE_TASKS):
        _task(judge=judge, asked=6, answered=6)
    cut_trust.forget()
    return judge


# ── cut_reminders ───────────────────────────────────────────────────────────

def test_the_places_still_asking_the_user_are_read_with_the_judge_standing(client):
    task_id = _task(judge="vision:claude-opus-read", asked=2, answered=1)

    answer = _get(client, task_id)

    assert answer["waiting"] == 1
    assert [place["key"] for place in answer["places"]] == ["removed_talk@11.00-13.50"]
    assert answer["places"][0]["text"] == "去掉一句重复的话"
    assert answer["places"][0]["start"] == 11.0 and answer["places"][0]["end"] == 13.5
    assert answer["judged_by"] == "vision:claude-opus-read"
    assert answer["released"] is False and answer["offer"] is False
    assert answer["agreed"] == 1 and answer["tasks"] == 1


def test_a_place_two_judge_sections_both_ask_about_is_listed_once(client):
    """The report may carry one place in two judge sections; the page counts
    it once, and so must the agent's list."""
    task_id = f"cut-{uuid.uuid4().hex[:10]}"
    twice = "removed_talk@10.00-12.50"
    once = "removed_talk@20.00-22.50"
    survey = {
        "judged_by": "vision:claude-opus-twice",
        "report": {"summary": "", "sections": [
            {"title": "需要你判断的", "judge": True, "folded": False, "items": [_place(twice, 0)]},
            {"title": "还有这两处", "judge": True, "folded": False,
             "items": [_place(twice, 0), _place(once, 10)]},
        ]},
        "verdicts": {},
    }
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID,
        source_filename="一节课.mp4", result={"debreath": {"survey": survey}},
    )

    answer = _get(client, task_id)

    keys = [place["key"] for place in answer["places"]]
    assert keys == [twice, once]
    assert keys.count(twice) == 1
    assert answer["waiting"] == len(answer["places"]) == 2


def test_closing_reminders_is_refused_until_the_judge_earned_it(client):
    task_id = _task(judge="vision:claude-opus-new", asked=1)

    response = _choose(client, task_id, "close")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "cut_reminders" and "关闭提醒" in detail["message"]
    assert _get(client, task_id)["released"] is False


def test_closing_offered_reminders_takes_the_places_away_and_the_page_agrees(client):
    judge = _offered_judge("offered")
    task_id = _task(judge=judge, asked=1)
    before = _get(client, task_id)
    assert before["offer"] is True and before["waiting"] == 1
    assert "关闭它的存疑提醒" in (before["sentence"] or "")

    response = _choose(client, task_id, "close")

    assert response.status_code == 200, response.text
    after = response.json()
    assert after["released"] is True and after["waiting"] == 0 and after["places"] == []
    assert after["sentence"] == cut_trust.closed_sentence(after["agreed"])
    # The page reads the same standing from its own job read.
    page = client.get(f"/jobs/{task_id}").json()
    assert page["cut_standing"]["released"] is True


def test_keeping_and_reopening_reminders_is_recorded(client):
    judge = _offered_judge("kept")
    task_id = _task(judge=judge, asked=1)
    assert _choose(client, task_id, "keep").status_code == 200
    kept = _get(client, task_id)
    # 继续问我 is not offered again until the user agrees with 30 more places.
    assert kept["offer"] is False and kept["waiting"] == 1

    assert _choose(client, task_id, "close").status_code == 409

    assert _choose(client, task_id, "reopen").status_code == 200
    assert _get(client, task_id)["released"] is False


def test_an_agent_cannot_stop_the_asking_everywhere(client):
    """关闭所有提醒 is the page's own click (decision 2.21): an agent relaying
    the user closes one judge's reminders, not every judge's."""
    judge = _offered_judge("all")
    task_id = _task(judge=judge, asked=2)

    refused = _choose(client, task_id, "close_all")

    assert refused.status_code == 409
    assert _get(client, task_id)["waiting"] == 2
    assert _get(client, task_id)["released"] is False


def test_a_task_without_a_processing_report_says_so(client):
    task_id = f"plain-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, result={"summary_markdown": "# 笔记"},
    )

    response = client.get(f"/agent/v1/tasks/{task_id}/cut-reminders", headers=_HEADERS)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "no_report"


def test_a_task_that_is_not_there_is_404(client):
    response = client.get(f"/agent/v1/tasks/{'missing-' + uuid.uuid4().hex}/cut-reminders", headers=_HEADERS)

    assert response.status_code == 404


# ── handing the cut back ────────────────────────────────────────────────────

def _waiting_task() -> str:
    task_id = f"waiting-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, source_filename="一节课.mp4",
        result={"agent_cut": {"status": agent_cut.WAITING, "since": "2026-11-29T10:00:00+00:00"}},
    )
    return task_id


def test_handing_back_stops_the_wait_and_says_why(client):
    task_id = _waiting_task()

    response = client.post(f"/agent/v1/tasks/{task_id}/agent-cut/give-up", headers=_HEADERS)

    assert response.status_code == 200 and response.json()["ok"] is True
    state = agent_cut.state_of(job_store.get_job(task_id)["result"])
    assert state["status"] == agent_cut.FALLBACK
    assert state["fallback_reason"] == "你在对话里选了让 FluentFlow 自己判断"
    # The page shows it as the user's own choice.
    assert "自己判断" in state["fallback_reason"]


def test_handing_back_twice_is_refused(client):
    task_id = _waiting_task()
    assert client.post(f"/agent/v1/tasks/{task_id}/agent-cut/give-up", headers=_HEADERS).status_code == 200

    response = client.post(f"/agent/v1/tasks/{task_id}/agent-cut/give-up", headers=_HEADERS)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_waiting"


def test_handing_back_a_task_that_never_waited_is_409(client):
    task_id = f"decided-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID,
        result={"agent_cut": {"status": agent_cut.DECIDED}},
    )

    response = client.post(f"/agent/v1/tasks/{task_id}/agent-cut/give-up", headers=_HEADERS)

    assert response.status_code == 409 and "已经不在等" in response.json()["detail"]["message"]


def test_handing_back_a_task_that_is_not_there_is_404(client):
    response = client.post(
        f"/agent/v1/tasks/{'missing-' + uuid.uuid4().hex}/agent-cut/give-up", headers=_HEADERS,
    )

    assert response.status_code == 404


# ── video link sources ──────────────────────────────────────────────────────

def test_a_browser_the_settings_do_not_allow_is_refused_with_the_list(client):
    response = client.post("/agent/v1/video-sources/cookie-check", headers=_HEADERS, json={"browser": "netscape"})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "unknown_browser" and "chrome" in detail["message"]


def test_the_tool_offers_exactly_the_browsers_the_settings_allow():
    definition = next(tool for tool in mcp.TOOL_DEFINITIONS if tool["name"] == "check_video_cookies")
    offered = set(definition["inputSchema"]["properties"]["browser"]["enum"])

    assert offered == set(local_config.ALLOWED_COOKIE_BROWSERS)


def test_the_cookie_check_is_read_off_the_event_loop_and_answered_in_a_sentence(client, monkeypatch):
    import asyncio

    seen: dict = {}

    def probe(browser):
        try:
            asyncio.get_running_loop()
            seen["on_loop"] = True
        except RuntimeError:
            seen["on_loop"] = False
        return {"ok": True, "cookie_count": 42, "bilibili_logged_in": True}

    monkeypatch.setattr("backend.core.video_source.check_browser_cookies", probe)

    answer = client.post(
        "/agent/v1/video-sources/cookie-check", headers=_HEADERS, json={"browser": "Chrome"},
    ).json()

    assert seen["on_loop"] is False
    assert answer["browser"] == "chrome" and answer["usable"] is True
    assert answer["cookie_count"] == 42 and answer["bilibili_logged_in"] is True
    assert "B 站能下高清" in answer["sentence"]


def test_a_browser_whose_login_cannot_be_read_says_usable_false_with_its_reason(client, monkeypatch):
    monkeypatch.setattr(
        "backend.core.video_source.check_browser_cookies",
        lambda browser: {"ok": False, "code": "permission_denied", "message": "系统不允许读取 Chrome 的数据。"},
    )

    answer = client.post(
        "/agent/v1/video-sources/cookie-check", headers=_HEADERS, json={"browser": "chrome"},
    ).json()

    # The call worked; the browser could not be read.
    assert answer["ok"] is True and answer["usable"] is False
    assert answer["code"] == "permission_denied"
    assert answer["sentence"] == "系统不允许读取 Chrome 的数据。"


def _link_task(*, title: str = "一节课", result: dict | None = None, status: str = "running") -> str:
    task_id = f"link-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status=status, client_id=LOCAL_OWNER_ID, stage="fetch",
        progress=40, source_filename=title,
        metadata={
            "route": link_submission._ROUTE, "video_source_url": "https://example.com/v/1",
            "display_title": title,
        },
        # A link still downloading has no result yet: the naming falls back to
        # what it was submitted with (task_detail_core.job_title).
        result=result if result is not None else {"display_title": title},
    )
    return task_id


def _age(task_id: str, days: float) -> None:
    """Move a task's last change back in time, so the list's order is certain
    (two rows written in the same second would tie)."""
    import sqlite3
    from datetime import datetime, timedelta, timezone

    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with sqlite3.connect(job_store.DEFAULT_DB_PATH) as conn:
        conn.execute("UPDATE jobs SET updated_at = ?, created_at = ? WHERE task_id = ?", (stamp, stamp, task_id))


def test_the_agent_and_page_lists_both_include_page_links_but_not_local_media(client):
    link_id = _link_task()
    plain_id = f"plain-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=plain_id, status="completed", client_id=LOCAL_OWNER_ID, source_filename="本机录像.mp4",
    )

    answer = client.get("/agent/v1/video-sources/jobs", headers=_HEADERS).json()

    ids = [job["task_id"] for job in answer["jobs"]]
    assert link_id in ids and plain_id not in ids
    listed = next(job for job in answer["jobs"] if job["task_id"] == link_id)
    assert listed["link"] == "https://example.com/v/1" and listed["progress"] == 40
    assert listed["title"] == "一节课" and listed["status"] == "running"
    # The page still includes its own links.
    page = client.get("/video-sources/jobs").json()
    assert link_id in [job["task_id"] for job in page["jobs"]]


def test_a_link_still_downloading_is_named_from_what_it_was_submitted_with(client):
    task_id = _link_task(title="还没下完的一节课", result={})

    answer = client.get("/agent/v1/video-sources/jobs", headers=_HEADERS).json()

    listed = next(job for job in answer["jobs"] if job["task_id"] == task_id)
    assert listed["title"] == "还没下完的一节课"


def test_the_link_list_is_newest_first(client):
    older = _link_task(title="早的")
    newer = _link_task(title="晚的")
    _age(older, 2)
    _age(newer, 1)

    ids = [job["task_id"] for job in client.get("/agent/v1/video-sources/jobs", headers=_HEADERS).json()["jobs"]]

    assert ids.index(newer) < ids.index(older)


def test_the_link_list_caps_at_a_hundred_and_says_more_are_left(client, monkeypatch):
    monkeypatch.setattr(
        link_submission, "list_link_jobs",
        lambda limit, client_id=None, include_agent=False: [{"task_id": f"fake-{index}"} for index in range(limit)],
    )

    capped = client.get("/agent/v1/video-sources/jobs?limit=500", headers=_HEADERS).json()
    one = client.get("/agent/v1/video-sources/jobs?limit=1", headers=_HEADERS).json()

    assert len(capped["jobs"]) == 100 and capped["has_more"] is True
    assert len(one["jobs"]) == 1 and one["has_more"] is True


def test_the_last_page_does_not_say_there_is_more(client, monkeypatch):
    monkeypatch.setattr(link_submission, "list_link_jobs", lambda limit, client_id=None, include_agent=False: [{"task_id": "only"}])

    answer = client.get("/agent/v1/video-sources/jobs", headers=_HEADERS).json()

    assert len(answer["jobs"]) == 1 and answer["has_more"] is False


def test_no_link_tasks_is_an_empty_list(client):
    answer = client.get("/agent/v1/video-sources/jobs", headers=_HEADERS).json()

    assert answer["ok"] is True and isinstance(answer["jobs"], list)


# ── release check ───────────────────────────────────────────────────────────

def test_the_release_check_answers_version_and_update_command(client, monkeypatch):
    monkeypatch.setattr(release_check, "status", lambda *, port: {
        "current": "0.1.12", "latest": "0.1.13", "update_available": True,
        "update_command": "cd '/tmp/app' && git pull", "checkout": "git",
    })

    answer = client.get("/agent/v1/release-check", headers=_HEADERS).json()

    assert answer["ok"] is True and answer["update_available"] is True
    assert answer["current"] == "0.1.12" and answer["latest"] == "0.1.13"
    assert answer["update_command"].endswith("git pull") and answer["checkout"] == "git"


def test_an_unknown_latest_says_why_and_is_not_an_error(client, monkeypatch):
    monkeypatch.setattr(release_check, "status", lambda *, port: {
        "current": "0.1.12", "latest": None, "update_available": False,
        "update_command": "install", "checkout": "release", "enabled": True, "reason": "unreachable",
    })

    answer = client.get("/agent/v1/release-check", headers=_HEADERS).json()

    assert answer["latest"] is None and answer["update_available"] is False
    assert answer["enabled"] is True and answer["reason"] == "unreachable"


# ── stopping the service ────────────────────────────────────────────────────

def _only_jobs(monkeypatch, *task_ids):
    """Narrow the running-task read to these tasks: real rows and the real
    ``task_activity`` judgement, so a task another test left in the shared
    database cannot decide this one."""
    rows = [job_store.get_job(task_id) for task_id in task_ids]
    monkeypatch.setattr(job_store, "list_job_states", lambda *args, **kwargs: [row for row in rows if row])


def test_stopping_is_refused_while_a_note_is_being_written(client, monkeypatch):
    task_id = f"noting-{uuid.uuid4().hex[:10]}"
    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, source_filename="一节课.mp4",
        result={"summary_status": "pending"},
    )
    _only_jobs(monkeypatch, task_id)
    stopped: list[int] = []
    monkeypatch.setattr(service_stop, "request_stop", lambda *args, **kwargs: stopped.append(1))

    response = client.post("/agent/v1/service/stop", headers=_HEADERS)

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "tasks_running"
    assert "1 个任务在跑" in detail["message"] and "正在写笔记" in detail["message"]
    assert [item["task_id"] for item in detail["running"]] == [task_id]
    assert stopped == []


def test_a_task_waiting_for_the_agents_cut_does_not_keep_the_service_up(client, monkeypatch):
    task_id = _waiting_task()
    _only_jobs(monkeypatch, task_id)
    stopped: list[int] = []
    monkeypatch.setattr(service_stop, "request_stop", lambda *args, **kwargs: stopped.append(1))

    response = client.post("/agent/v1/service/stop", headers=_HEADERS)

    assert response.status_code == 200 and response.json() == {"ok": True, "stopping": True}
    assert stopped == [1]


def test_stopping_with_nothing_running_asks_for_it_after_the_answer(client, monkeypatch):
    _only_jobs(monkeypatch)
    stopped: list[int] = []
    monkeypatch.setattr(service_stop, "request_stop", lambda *args, **kwargs: stopped.append(1))

    response = client.post("/agent/v1/service/stop", headers=_HEADERS)

    assert response.status_code == 200 and response.json() == {"ok": True, "stopping": True}
    assert stopped == [1]


def test_the_scheduled_stop_ends_the_process_only_after_the_wait(monkeypatch):
    ended = threading.Event()
    monkeypatch.setattr(service_stop, "_terminate", ended.set)

    service_stop.request_stop(delay=0.05)

    assert not ended.wait(0.01), "the stop ran before its delay"
    assert ended.wait(5), "the stop never ran"


def test_the_stop_signal_is_the_launchers_term(monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(service_stop, "WINDOWS", False)
    monkeypatch.setattr(service_stop.os, "kill", lambda pid, sig: sent.append(sig))

    service_stop._terminate()

    assert sent == [service_stop.signal.SIGTERM]


def test_on_windows_the_stop_raises_ctrl_c_which_uvicorn_handles(monkeypatch):
    raised: list[int] = []
    killed: list[int] = []
    monkeypatch.setattr(service_stop, "WINDOWS", True)
    monkeypatch.setattr(service_stop.signal, "raise_signal", lambda sig: raised.append(sig))
    monkeypatch.setattr(service_stop.os, "kill", lambda pid, sig: killed.append(sig))

    service_stop._terminate()

    assert raised == [service_stop.signal.SIGINT] and killed == []


def test_only_an_agent_with_access_can_stop(client, monkeypatch):
    _only_jobs(monkeypatch)
    monkeypatch.setattr(service_stop, "request_stop", lambda *args, **kwargs: None)

    response = client.post("/agent/v1/service/stop")

    assert response.status_code == 401


# ── the MCP tools ───────────────────────────────────────────────────────────

def test_the_mcp_tools_send_what_the_routes_and_the_skill_name(monkeypatch):
    sent = []

    def fake(method, api_base, path, **kwargs):
        sent.append((method, path, kwargs.get("payload")))
        return {"ok": True}

    monkeypatch.setattr(core, "api_request", fake)

    mcp.cut_reminders("t1")
    mcp.cut_reminders("t1", choice="close")
    mcp.hand_cut_to_fluentflow("t1")
    mcp.check_video_cookies("chrome")
    mcp.list_link_jobs(limit=10)
    mcp.check_release()
    mcp.stop_service()

    assert sent == [
        ("GET", "/agent/v1/tasks/t1/cut-reminders", None),
        ("POST", "/agent/v1/tasks/t1/cut-reminders", {"choice": "close"}),
        ("POST", "/agent/v1/tasks/t1/agent-cut/give-up", None),
        ("POST", "/agent/v1/video-sources/cookie-check", {"browser": "chrome"}),
        ("GET", "/agent/v1/video-sources/jobs?limit=10", None),
        ("GET", "/agent/v1/release-check", None),
        ("POST", "/agent/v1/service/stop", None),
    ]
    names = {tool["name"] for tool in mcp.TOOL_DEFINITIONS}
    assert {"cut_reminders", "hand_cut_to_fluentflow", "check_video_cookies", "list_link_jobs",
            "check_release", "stop_service"} <= names


def _nothing_answers(monkeypatch, reason: BaseException) -> list[str]:
    """Every call fails as if nothing were listening at the address, and the
    service starter is watched so a test can say it was not run."""
    started: list[str] = []

    def refuse(*args, **kwargs):
        try:
            raise reason
        except BaseException as exc:  # noqa: BLE001 - the cause is the point
            raise core.FluentFlowApiError(str(reason)) from urllib.error.URLError(exc)

    monkeypatch.setattr(core, "_send", refuse)
    monkeypatch.setattr(core, "_start_local_service", lambda base: started.append(base))
    return started


def test_stopping_a_service_that_is_not_running_does_not_start_it(monkeypatch):
    started = _nothing_answers(monkeypatch, ConnectionRefusedError("refused"))

    answer = mcp.stop_service()

    # It is already stopped, so there is nothing to do — and nothing was
    # started to be stopped.
    assert started == []
    assert answer["ok"] is True and answer["stopping"] is False and answer["already_stopped"] is True
    assert answer["sentence"] == "FluentFlow 现在没有在运行（这个地址上没有应答），不用停。"


def test_a_stop_whose_answer_was_lost_says_not_to_check_again(monkeypatch):
    _nothing_answers(monkeypatch, TimeoutError("timed out"))

    answer = mcp.stop_service()

    assert answer["ok"] is True and answer["stopping"] is True and answer["unknown"] is True
    assert "别调 FluentFlow 的工具" in answer["sentence"]


def test_another_tool_still_starts_the_service_when_nothing_answers(monkeypatch):
    """The switch is the stop tool's own: every other tool keeps the autostart
    that makes a first use work without a launcher."""
    started = _nothing_answers(monkeypatch, ConnectionRefusedError("refused"))

    mcp.check_release()

    assert started != []


def test_every_tool_says_when_to_ask_the_user(monkeypatch):
    """A tool that changes something the user owns says so in its description:
    closing reminders, handing the cut back and stopping the service."""
    for name in ("cut_reminders", "hand_cut_to_fluentflow", "stop_service"):
        description = next(tool["description"] for tool in mcp.TOOL_DEFINITIONS if tool["name"] == name)
        assert "user" in description.lower(), name
