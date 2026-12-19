"""Local Agent API surface: token gate, task lifecycle, local package."""

from __future__ import annotations

from backend.core import lark_export_target  # noqa: E402

import functools
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.core.local_entry_guards as guards
from backend.core import job_store
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers.agent_v1 import common, exports, regenerate, tasks
import backend.core.link_submission as local_video_sources
from backend.routers.local_agent import router as agent_router
from backend.routers.local_video_sources import router as video_router

_TOKEN = "local-secret-token"
_HEADERS = {
    "x-fluentflow-client-id": "desktop-a",
    "x-fluentflow-access-token": _TOKEN,
}


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(agent_router)
    app.include_router(video_router)
    return app


@pytest.fixture()
def agent_stack(monkeypatch, tmp_path):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    monkeypatch.setenv("FLUENTFLOW_DATA_DIR", str(tmp_path / "data"))
    jobs_db = tmp_path / "jobs.sqlite"
    for module in (common, local_video_sources, guards):
        monkeypatch.setattr(
            module, "upsert_job", functools.partial(job_store.upsert_job, db_path=jobs_db)
        )
        monkeypatch.setattr(
            module, "get_job", functools.partial(job_store.get_job, db_path=jobs_db),
            raising=False,
        )
    monkeypatch.setattr(
        exports,
        "append_job_result_list_item",
        functools.partial(job_store.append_job_result_list_item, db_path=jobs_db),
    )
    monkeypatch.setattr(
        regenerate,
        "finalize_note_if_unchanged",
        functools.partial(job_store.finalize_note_if_unchanged, db_path=jobs_db),
    )
    monkeypatch.setattr(
        guards, "create_job_if_absent",
        functools.partial(job_store.create_job_if_absent, db_path=jobs_db),
    )
    monkeypatch.setattr(
        local_video_sources, "list_jobs",
        functools.partial(job_store.list_jobs, db_path=jobs_db),
    )
    telemetry: list[dict] = []
    for module in (common, local_video_sources, guards):
        monkeypatch.setattr(module, "log_event", lambda **values: telemetry.append(values))
    monkeypatch.setattr(common, "_attach_result_artifacts", lambda task_id, result: result)
    return {"jobs_db": jobs_db, "telemetry": telemetry}


def _summary_result(markdown: str = "# Agent 笔记") -> SimpleNamespace:
    return SimpleNamespace(
        markdown=markdown, requested_mode="auto", resolved_mode="direct", chunk_count=1
    )


# ---- token gate ----------------------------------------------------------------

def test_agent_api_disabled_without_configured_token(monkeypatch):
    monkeypatch.delenv("FLUENTFLOW_ACCESS_TOKEN", raising=False)
    r = TestClient(_app()).get("/tasks/t-1", headers=_HEADERS)  # not under /agent
    r = TestClient(_app()).get("/agent/v1/tasks/t-1", headers=_HEADERS)
    assert r.status_code == 403
    assert "未启用" in r.json()["detail"]


def test_agent_api_rejects_wrong_token(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    r = TestClient(_app()).get(
        "/agent/v1/tasks/t-1",
        headers={**_HEADERS, "x-fluentflow-access-token": "wrong"},
    )
    assert r.status_code == 401


def test_agent_api_accepts_bearer_token(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    r = TestClient(_app()).get(
        "/agent/v1/tasks/t-1",
        headers={
            "authorization": f"Bearer {_TOKEN}",
            "x-fluentflow-client-id": "desktop-a",
        },
    )
    assert r.status_code == 404


# ---- transcript task ------------------------------------------------------------

def test_transcript_task_completes_with_local_package(monkeypatch, agent_stack):
    monkeypatch.setattr(
        common, "summarize_transcript_with_metadata",
        lambda transcript, **kwargs: _summary_result(),
    )
    client = TestClient(_app())

    r = client.post(
        "/agent/v1/tasks",
        headers=_HEADERS,
        json={"transcript_text": "大家好，本地版。", "title": "演讲", "options": {"intelligence": "fluentflow"}},
    )

    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed"
    # The answer says where things stand; the note itself is in the package.
    assert body["task"]["note"]["status"] == "completed"
    assert "package" not in body
    package = client.get(f"/agent/v1/tasks/{body['task_id']}/package", headers=_HEADERS).json()
    assert package["note"]["markdown"] == "# Agent 笔记"
    # A later version replacing this note records it as generated (owner, 2026-10-22).
    from backend.core import note_versions

    stored = job_store.get_job(body["task_id"], db_path=agent_stack["jobs_db"])
    assert note_versions.changed_by(stored["result"]) == note_versions.GENERATED
    assert "usage" not in package and "execution" not in package  # local package

    # Follow-up reads work through the same surface.
    task_id = body["task_id"]
    got = client.get(f"/agent/v1/tasks/{task_id}", headers=_HEADERS)
    assert got.json()["task"]["status"] == "completed"
    pkg = client.get(f"/agent/v1/tasks/{task_id}/package", headers=_HEADERS)
    assert pkg.json()["note"]["status"] == "completed"
    diag = client.get(f"/agent/v1/tasks/{task_id}/diagnosis", headers=_HEADERS)
    assert diag.json()["note"]["code"] == "note_completed"
    waited = client.post(f"/agent/v1/tasks/{task_id}/wait", headers=_HEADERS, json={})
    assert waited.json()["done"] is True
    # Requirement (owner, 2026-11-19): an agent showing him a task opens the
    # address it is given, and that address lands on the task's own page.
    page = f"http://testserver/editor?task={task_id}"
    assert got.json()["page_url"] == page
    assert waited.json()["page_url"] == page


def test_transcript_task_uses_strict_local_keys(monkeypatch, agent_stack):
    monkeypatch.setattr(
        guards, "resolve_secret",
        lambda form_value, name: (form_value or "").strip()
        or ("ds-secret" if name == "deepseek_api_key" else None),
    )
    seen: dict = {}
    monkeypatch.setattr(
        common, "summarize_transcript_with_metadata",
        lambda transcript, **kwargs: seen.update(kwargs) or _summary_result(),
    )
    r = TestClient(_app()).post(
        "/agent/v1/tasks",
        headers=_HEADERS,
        json={"transcript_text": "文本", "ai_provider": "qwen", "options": {"intelligence": "fluentflow"}},
    )
    assert r.status_code == 200
    assert seen["provider"] == "qwen"
    assert "api_key" not in seen  # deepseek key must not leak to qwen


def test_transcript_task_rejects_duplicate_task_id(monkeypatch, agent_stack):
    job_store.upsert_job(
        task_id="taken-1", status="completed", client_id=LOCAL_OWNER_ID,
        db_path=agent_stack["jobs_db"],
    )
    r = TestClient(_app()).post(
        "/agent/v1/tasks",
        headers=_HEADERS,
        json={"transcript_text": "文本", "task_id": "taken-1"},
    )
    assert r.status_code == 409


def test_transcript_task_finalize_failure_reaches_failed_state(monkeypatch, agent_stack):
    monkeypatch.setattr(
        common, "summarize_transcript_with_metadata",
        lambda transcript, **kwargs: _summary_result(),
    )
    monkeypatch.setattr(
        common,
        "_attach_result_artifacts",
        lambda task_id, result: (_ for _ in ()).throw(OSError("disk full")),
    )
    client = TestClient(_app(), raise_server_exceptions=False)

    r = client.post(
        "/agent/v1/tasks",
        headers=_HEADERS,
        json={"transcript_text": "需要持久化的文字稿"},
    )

    assert r.status_code == 500
    jobs = job_store.list_jobs(db_path=agent_stack["jobs_db"])
    assert jobs[0]["status"] == "failed"
    assert jobs[0]["stage"] == "finalize"


# ---- video link task -------------------------------------------------------------

def test_video_link_task_starts_and_stays_out_of_video_sources_list(monkeypatch, agent_stack):
    submitted: dict = {}

    async def fake_submit(**kwargs):
        submitted.update(kwargs)
        job_store.upsert_job(
            task_id="agent-vid-1", status="queued", client_id=kwargs["client_id"],
            stage="queued", progress=0,
            metadata={"route": kwargs["route"], "agent_input_type": "video_link"},
            db_path=agent_stack["jobs_db"],
        )
        return {"task_id": "agent-vid-1", "status": "queued", "stage": "queued"}

    monkeypatch.setattr(tasks, "submit_video_source_job", fake_submit)
    client = TestClient(_app())

    r = client.post(
        "/agent/v1/tasks",
        headers=_HEADERS,
        json={"input": "https://example.com/v/1", "options": {"note_mode": "direct"}},
    )

    assert r.status_code == 200
    assert r.json()["task_id"] == "agent-vid-1"
    assert submitted["route"] == "/agent/v1/tasks"
    assert submitted["extra_metadata"] == {"agent_input_type": "video_link", "cut_judge": "agent"}

    # Agent-submitted jobs are not mixed into the manual video-sources list.
    listed = client.get("/video-sources/jobs", headers=_HEADERS)
    assert listed.json()["jobs"] == []


def test_video_link_worker_keeps_agent_route_identity(monkeypatch, agent_stack):
    seen: dict = {}

    async def fake_worker(**kwargs):
        seen.update(kwargs)
        job_store.upsert_job(
            task_id=kwargs["task_id"],
            status="completed",
            client_id=kwargs["client_id"],
            stage="done",
            progress=100,
            metadata={"route": kwargs["route"], "agent_input_type": "video_link"},
            db_path=agent_stack["jobs_db"],
        )

    async def run_now(task_id, runner):
        await runner()

    monkeypatch.setattr(local_video_sources, "_run_local_video_source_job", fake_worker)
    monkeypatch.setattr(local_video_sources.JOB_EVENTS, "start", run_now)

    r = TestClient(_app()).post(
        "/agent/v1/tasks",
        headers=_HEADERS,
        json={"input": "https://example.com/v/agent-route"},
    )

    assert r.status_code == 200
    assert seen["route"] == "/agent/v1/tasks"
    listed = TestClient(_app()).get("/video-sources/jobs", headers=_HEADERS)
    assert listed.json()["jobs"] == []


def test_task_filed_by_another_caller_is_visible_to_the_agent(agent_stack):
    # The page and the MCP server send different client ids; a task submitted
    # from one must show up in the other, because local has a single user.
    job_store.upsert_job(
        task_id="page-1", status="completed", client_id=LOCAL_OWNER_ID,
        db_path=agent_stack["jobs_db"],
    )
    for client_id in ("desktop-b", "mcp-server"):
        r = TestClient(_app()).get(
            "/agent/v1/tasks/page-1",
            headers={**_HEADERS, "x-fluentflow-client-id": client_id},
        )
        assert r.status_code == 200
    r = TestClient(_app()).get("/agent/v1/tasks/no-such-task", headers=_HEADERS)
    assert r.status_code == 404


# ---- regenerate + export ----------------------------------------------------------

def test_note_regenerate_updates_result(monkeypatch, agent_stack):
    job_store.upsert_job(
        task_id="t-r1", status="completed", client_id=LOCAL_OWNER_ID, stage="done",
        result={"task_id": "t-r1", "transcript_text": "旧的文字", "summary_markdown": "旧"},
        db_path=agent_stack["jobs_db"],
    )
    monkeypatch.setattr(
        common, "summarize_transcript_with_metadata",
        lambda transcript, **kwargs: _summary_result("# 新笔记"),
    )
    r = TestClient(_app()).post("/agent/v1/tasks/t-r1/note/regenerate", headers=_HEADERS, json={})
    assert r.status_code == 200
    assert r.json()["task"]["note"]["status"] == "completed" and "package" not in r.json()
    stored = job_store.get_job("t-r1", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID)
    assert stored["result"]["summary_markdown"] == "# 新笔记"


def test_note_regenerate_without_transcript_is_400(agent_stack):
    job_store.upsert_job(
        task_id="t-r2", status="completed", client_id=LOCAL_OWNER_ID,
        result={"task_id": "t-r2"}, db_path=agent_stack["jobs_db"],
    )
    r = TestClient(_app()).post("/agent/v1/tasks/t-r2/note/regenerate", headers=_HEADERS, json={})
    assert r.status_code == 400


def test_note_regenerate_rejects_concurrent_edit(monkeypatch, agent_stack):
    job_store.upsert_job(
        task_id="t-r3", status="completed", client_id=LOCAL_OWNER_ID, stage="done",
        result={"task_id": "t-r3", "transcript_text": "旧的文字", "summary_markdown": "旧"},
        db_path=agent_stack["jobs_db"],
    )

    def summarize(transcript, **kwargs):
        job = job_store.get_job(
            "t-r3", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID
        )
        edited = dict(job["result"])
        edited["summary_markdown"] = "用户生成期间的编辑"
        job_store.upsert_job(
            task_id="t-r3", status="completed", client_id=LOCAL_OWNER_ID,
            result=edited, db_path=agent_stack["jobs_db"],
        )
        return _summary_result("# AI 新稿")

    monkeypatch.setattr(common, "summarize_transcript_with_metadata", summarize)
    r = TestClient(_app()).post(
        "/agent/v1/tasks/t-r3/note/regenerate", headers=_HEADERS, json={}
    )

    assert r.status_code == 409
    stored = job_store.get_job(
        "t-r3", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID
    )
    assert stored["result"]["summary_markdown"] == "用户生成期间的编辑"


def test_note_regenerate_rejects_edit_saved_after_conflict_check(monkeypatch, agent_stack):
    job_store.upsert_job(
        task_id="t-r4", status="completed", client_id=LOCAL_OWNER_ID, stage="done",
        result={"task_id": "t-r4", "transcript_text": "旧的文字", "summary_markdown": "旧"},
        db_path=agent_stack["jobs_db"],
    )
    monkeypatch.setattr(
        common,
        "summarize_transcript_with_metadata",
        lambda transcript, **kwargs: _summary_result("# AI 新稿"),
    )

    def edit_after_check(task_id, result):
        job = job_store.get_job(
            task_id, db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID
        )
        edited = dict(job["result"])
        edited["summary_markdown"] = "用户在检查后保存的编辑"
        job_store.upsert_job(
            task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID,
            result=edited, db_path=agent_stack["jobs_db"],
        )
        return result

    monkeypatch.setattr(common, "_attach_result_artifacts", edit_after_check)
    r = TestClient(_app()).post(
        "/agent/v1/tasks/t-r4/note/regenerate", headers=_HEADERS, json={}
    )

    assert r.status_code == 409
    stored = job_store.get_job(
        "t-r4", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID
    )
    assert stored["result"]["summary_markdown"] == "用户在检查后保存的编辑"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timeout_seconds", "abc"),
        ("timeout_seconds", "nan"),
        ("poll_interval_seconds", "abc"),
        ("poll_interval_seconds", "inf"),
    ],
)
def test_wait_rejects_non_numeric_or_non_finite_timing(field, value, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    response = TestClient(_app(), raise_server_exceptions=False).post(
        "/agent/v1/tasks/any/wait",
        headers=_HEADERS,
        json={field: value},
    )

    assert response.status_code == 422
    assert field in response.json()["detail"]


def test_export_records_export_and_rejects_hosted_oauth(monkeypatch, agent_stack):
    job_store.upsert_job(
        task_id="t-e1", status="completed", client_id=LOCAL_OWNER_ID,
        result={"task_id": "t-e1", "summary_markdown": "# 笔记"},
        db_path=agent_stack["jobs_db"],
    )
    # The screenshots in the note travel only if the exporter knows the task.
    seen_export_kwargs: dict = {}
    monkeypatch.setattr(
        exports, "export_markdown_via_lark_cli",
        lambda title, markdown, **kw: (
            seen_export_kwargs.update(kw) or {"ok": True, "url": "https://example.feishu.cn/wiki/w1", "via": "lark_cli"}
        ),
    )
    client = TestClient(_app())

    r = client.post(
        "/agent/v1/tasks/t-e1/exports",
        headers=_HEADERS,
        json={"lark_via_cli": "1"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["export"]["route"] == "lark_cli"
    assert body["export"]["url"] == "https://example.feishu.cn/wiki/w1"
    assert seen_export_kwargs.get("task_id") == "t-e1", "the note's screenshots are found by task"
    assert seen_export_kwargs.get("artifact_root") is not None
    stored = job_store.get_job("t-e1", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID)
    assert stored["result"]["exports"][0]["url"] == "https://example.feishu.cn/wiki/w1"

    oauth = client.post(
        "/agent/v1/tasks/t-e1/exports",
        headers=_HEADERS,
        json={"lark_export_route": "feishu_user_oauth"},
    )
    assert oauth.status_code == 400


def test_export_preserves_edit_saved_during_remote_call(monkeypatch, agent_stack):
    job_store.upsert_job(
        task_id="t-e2", status="completed", client_id=LOCAL_OWNER_ID, stage="done",
        result={"task_id": "t-e2", "summary_markdown": "导出前旧稿"},
        db_path=agent_stack["jobs_db"],
    )

    def export(title, markdown, **_kw):
        job = job_store.get_job(
            "t-e2", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID
        )
        edited = dict(job["result"])
        edited["summary_markdown"] = "用户导出期间的编辑"
        job_store.upsert_job(
            task_id="t-e2", status="completed", client_id=LOCAL_OWNER_ID,
            result=edited, db_path=agent_stack["jobs_db"],
        )
        return {"ok": True, "url": "https://example.feishu.cn/wiki/w2"}

    monkeypatch.setattr(exports, "export_markdown_via_lark_cli", export)
    r = TestClient(_app()).post(
        "/agent/v1/tasks/t-e2/exports",
        headers=_HEADERS,
        json={"lark_via_cli": "1"},
    )

    assert r.status_code == 200
    stored = job_store.get_job(
        "t-e2", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID
    )
    assert stored["result"]["summary_markdown"] == "用户导出期间的编辑"
    assert stored["result"]["exports"][0]["url"] == "https://example.feishu.cn/wiki/w2"


# ---- export from an AI tool follows the user's export settings -----------------
#
# Requirements: an export started by an AI tool (MCP export_result) uses the
# route and folder the request names, else the ones the user chose in settings
# (preferences lark_export_route / lark_folder_token), else "auto". Deciding
# "auto" may ask lark-cli whether it is signed in, which can take seconds, so it
# must not run on the server's event loop. A successful export shows up in the
# editor exactly like one made from the page (lark_response, lark_doc_title).


def _export_stack(monkeypatch, agent_stack, task_id, preferences):

    job_store.upsert_job(
        task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID,
        result={"task_id": task_id, "summary_markdown": "# 周会\n\n内容"},
        db_path=agent_stack["jobs_db"],
    )
    for name in ("get_job", "update_job_result"):
        monkeypatch.setattr(
            lark_export_target, name,
            functools.partial(getattr(job_store, name), db_path=agent_stack["jobs_db"]),
        )
    monkeypatch.setattr(exports, "get_preference", lambda name: preferences.get(name))
    seen: dict = {}
    monkeypatch.setattr(
        exports, "export_markdown_via_lark_cli",
        lambda title, markdown, **kw: seen.update(route="lark_cli", **kw) or {
            "ok": True, "url": "https://example.feishu.cn/docx/cli", "via": "lark_cli",
        },
    )
    monkeypatch.setattr(
        exports, "export_markdown_to_lark",
        lambda title, markdown, **kw: seen.update(route="lark_openapi", **kw) or {
            "ok": True, "url": "https://example.feishu.cn/docx/app",
        },
    )
    return seen


def test_agent_export_uses_the_route_and_folder_from_settings(monkeypatch, agent_stack):
    seen = _export_stack(
        monkeypatch, agent_stack, "t-pref1",
        {"lark_export_route": "openapi", "lark_folder_token": "fldSettings"},
    )

    r = TestClient(_app()).post("/agent/v1/tasks/t-pref1/exports", headers=_HEADERS, json={})

    assert r.status_code == 200
    assert seen["route"] == "lark_openapi" and seen["folder_token"] == "fldSettings"


def test_agent_export_request_values_win_over_settings(monkeypatch, agent_stack):
    seen = _export_stack(
        monkeypatch, agent_stack, "t-pref2",
        {"lark_export_route": "local_cli", "lark_folder_token": "fldSettings"},
    )

    r = TestClient(_app()).post(
        "/agent/v1/tasks/t-pref2/exports", headers=_HEADERS,
        json={"lark_export_route": "openapi", "folder_token": "fldRequest"},
    )

    assert r.status_code == 200
    assert seen["route"] == "lark_openapi" and seen["folder_token"] == "fldRequest"


@pytest.mark.parametrize("cli_signed_in,expected", [(True, "lark_cli"), (False, "lark_openapi")])
def test_agent_export_without_any_choice_is_auto(monkeypatch, agent_stack, cli_signed_in, expected):

    seen = _export_stack(monkeypatch, agent_stack, f"t-auto-{expected}", {})
    monkeypatch.setattr(lark_export_target, "lark_cli_ready", lambda: cli_signed_in)

    r = TestClient(_app()).post(f"/agent/v1/tasks/t-auto-{expected}/exports", headers=_HEADERS, json={})

    assert r.status_code == 200
    assert seen["route"] == expected


def test_agent_export_decides_the_route_off_the_event_loop(monkeypatch, agent_stack):
    import asyncio

    _export_stack(monkeypatch, agent_stack, "t-loop", {})
    decided_on_loop: list[bool] = []

    def decide(route, via_cli):
        try:
            asyncio.get_running_loop()
            decided_on_loop.append(True)
        except RuntimeError:
            decided_on_loop.append(False)
        return "lark_cli"

    monkeypatch.setattr(exports, "_local_lark_export_target", decide)

    r = TestClient(_app()).post("/agent/v1/tasks/t-loop/exports", headers=_HEADERS, json={})

    assert r.status_code == 200
    assert decided_on_loop == [False]


def test_agent_export_shows_up_where_the_editor_reads_it(monkeypatch, agent_stack):
    _export_stack(monkeypatch, agent_stack, "t-shown", {"lark_export_route": "local_cli"})

    r = TestClient(_app()).post(
        "/agent/v1/tasks/t-shown/exports", headers=_HEADERS, json={"title": "周会纪要"},
    )

    assert r.status_code == 200
    stored = job_store.get_job("t-shown", db_path=agent_stack["jobs_db"], client_id=LOCAL_OWNER_ID)
    assert stored["result"]["lark_response"]["url"] == "https://example.feishu.cn/docx/cli"
    assert stored["result"]["lark_doc_title"] == r.json()["export"]["title"]
    assert stored["result"]["exports"][0]["url"] == "https://example.feishu.cn/docx/cli"


def test_export_preferences_round_trip_and_reject_unknown_routes(tmp_path):
    from backend.core.local_config import save_preferences

    path = tmp_path / "config.json"
    saved = save_preferences({"lark_export_route": "Local_CLI", "lark_folder_token": " fld1 "}, path)
    assert saved == {"lark_export_route": "local_cli", "lark_folder_token": "fld1"}
    with pytest.raises(ValueError):
        save_preferences({"lark_export_route": "feishu_user_oauth"}, path)
    cleared = save_preferences({"lark_export_route": "", "lark_folder_token": ""}, path)
    assert cleared == {}


def test_the_mcp_export_tool_leaves_the_route_to_the_server(monkeypatch):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "fluentflow_mcp_server.py"
    spec = importlib.util.spec_from_file_location("fluentflow_mcp_server_export", path)
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    from scripts.fluentflow_mcp import core
    calls: list[dict] = []
    monkeypatch.setattr(core, "_agent_request", lambda method, route, **kw: calls.append(kw) or {"ok": True})

    mcp.export_result("t1", "lark")
    mcp.export_result("t1", "lark", lark_export_route="local_cli", folder_token="fld")

    assert "lark_export_route" not in calls[0]["payload"] and "folder_token" not in calls[0]["payload"]
    assert calls[1]["payload"]["lark_export_route"] == "local_cli"
    assert calls[1]["payload"]["folder_token"] == "fld"


# ---- a recording that stays where it is ----------------------------------------

def test_a_path_is_refused_when_the_request_is_not_from_this_machine(agent_stack, monkeypatch):
    """A server that accepts a filesystem path reads its own disk for whoever asks.

    The page entry has always been localhost-only and this entry cannot be looser.
    TestClient reads as localhost, so the non-local case has to be asked for.
    """
    monkeypatch.setattr(tasks, "request_is_localhost", lambda _request: False)

    r = TestClient(_app()).post(
        "/agent/v1/tasks", headers=_HEADERS,
        json={"path": "/etc/passwd", "input_type": "local_path"},
    )

    assert r.status_code == 403
    assert "只有本机" in r.json()["detail"]


def test_a_path_that_is_not_a_readable_recording_is_refused_before_a_task_exists(
    agent_stack, monkeypatch, tmp_path
):
    """Refused up front, so an unusable path leaves no queued task that can never run."""
    monkeypatch.setattr(tasks, "request_is_localhost", lambda _request: True)

    r = TestClient(_app()).post(
        "/agent/v1/tasks", headers=_HEADERS,
        json={"path": str(tmp_path / "not-here.m4a"), "input_type": "local_path"},
    )

    assert r.status_code == 400


def test_a_local_path_is_queued_through_the_page_entry_helper(agent_stack, monkeypatch, tmp_path):
    """The same helper the file dialog uses, not a parallel copy of it.

    Preflight, the task row, ownership and the terminal-state guarantee live in that
    helper; a second implementation is how one entry ends up missing a guard the
    other one has.
    """
    media = tmp_path / "talk.m4a"
    media.write_bytes(b"x")
    seen: dict = {}

    async def _queued(source, **kwargs):
        seen.update(source=source, **kwargs)
        return {"task_id": "t-local-1", "status": "queued"}

    monkeypatch.setattr(tasks, "request_is_localhost", lambda _request: True)
    monkeypatch.setattr(tasks.local_folder_intake, "resolve_media_file", lambda raw: media)
    monkeypatch.setattr(tasks, "queue_local_media_file", _queued)

    r = TestClient(_app()).post(
        "/agent/v1/tasks", headers=_HEADERS,
        json={"path": str(media), "input_type": "local_path", "title": "Talk"},
    )

    assert r.status_code == 200
    body = r.json()
    assert body["task_id"] == "t-local-1"
    assert body["package_url"] == "/agent/v1/tasks/t-local-1/package"
    assert seen["source"] == media
    assert seen["origin"]["chosen_with"] == "agent_api"
    # Requirement (2026-10-14): the title the agent passed names the task.
    assert seen["options"]["title"] == "Talk"


def test_empty_submission_names_this_edition(agent_stack) -> None:
    # An input list alone reads like a missing capability rather than a malformed
    # call, and both editions used to answer with the same sentence (2026-09-15).
    client = TestClient(_app())

    response = client.post("/agent/v1/tasks", json={}, headers=_HEADERS)

    assert response.status_code == 400
    assert "FluentFlow Local" in response.json()["detail"]


def test_transcript_task_can_be_submitted_without_holding_the_request(monkeypatch, agent_stack):
    """Requirement: an MCP caller gets a task id at once and waits with
    wait_task, like every other submission; the note settings it passed reach
    the model and are recorded on the note."""
    seen: dict = {}
    monkeypatch.setattr(
        common, "summarize_transcript_with_metadata",
        lambda transcript, **kwargs: seen.update(kwargs) or _summary_result(),
    )
    client = TestClient(_app())

    r = client.post(
        "/agent/v1/tasks",
        headers=_HEADERS,
        json={
            "transcript_text": "大家好。", "title": "演讲", "wait": False,
            "options": {
                "intelligence": "fluentflow", "note_mode": "high_fidelity", "system_prompt": "只列行动项",
                "prompt_preset": "meeting", "prompt_preset_label": "会议",
            },
        },
    )

    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "running" and body["task_id"] and "package" not in body
    assert seen["note_mode"] == "high_fidelity"
    assert seen["system_prompt"] == "只列行动项"
    waited = client.post(f"/agent/v1/tasks/{body['task_id']}/wait", headers=_HEADERS, json={})
    assert waited.json()["done"] is True
    note = waited.json()["task"]["note"]
    assert note["status"] == "completed"
    stored = job_store.get_job(body["task_id"], db_path=agent_stack["jobs_db"])["result"]
    assert stored["prompt_preset"] == "meeting" and stored["prompt_preset_label"] == "会议"


def test_a_failed_background_transcript_note_is_reported_by_wait(monkeypatch, agent_stack):
    def fail(transcript, **kwargs):
        raise RuntimeError("model down")

    monkeypatch.setattr(common, "summarize_transcript_with_metadata", fail)
    client = TestClient(_app())

    r = client.post(
        "/agent/v1/tasks", headers=_HEADERS, json={"transcript_text": "文本", "wait": False, "options": {"intelligence": "fluentflow"}},
    )

    task_id = r.json()["task_id"]
    waited = client.post(f"/agent/v1/tasks/{task_id}/wait", headers=_HEADERS, json={}).json()
    assert waited["done"] is True
    assert job_store.get_job(task_id, db_path=agent_stack["jobs_db"])["status"] == "failed"


def test_the_diagnosis_says_why_there_is_no_playback_audio(agent_stack):
    # Requirement (to-do 2026-11-26): when the playback MP3 failed after the
    # transcription started, the task finishes without it, and an agent asking
    # diagnose_task learns why; a task whose audio was made says nothing.
    for task_id, result in (
        ("no-audio", {"task_id": "no-audio", "playback_audio_error": "write error: No space left on device"}),
        ("has-audio", {"task_id": "has-audio", "playback_audio_available": True}),
    ):
        job_store.upsert_job(task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID,
                             result=result, db_path=agent_stack["jobs_db"])
    client = TestClient(_app())

    missing = client.get("/agent/v1/tasks/no-audio/diagnosis", headers=_HEADERS).json()["playback_audio"]
    assert missing["code"] == "playback_audio_failed"
    assert "磁盘满了" in missing["detail"]
    assert missing["error"] == "write error: No space left on device"
    assert client.get("/agent/v1/tasks/has-audio/diagnosis", headers=_HEADERS).json()["playback_audio"] is None


def test_diagnosis_classifies_only_the_current_failure_without_exposing_event_text(agent_stack, tmp_path, monkeypatch):
    from backend.core import event_logger

    db = tmp_path / "events.sqlite"
    monkeypatch.setattr(event_logger, "DEFAULT_DB_PATH", db)
    client = TestClient(_app())
    task = dict(task_id="fetch", client_id=LOCAL_OWNER_ID, stage="fetch", error_reason="下载失败")
    job_store.upsert_job(**task, status="failed", db_path=agent_stack["jobs_db"])

    def diagnose():
        response = client.get("/agent/v1/tasks/fetch/diagnosis", headers=_HEADERS)
        assert response.status_code == 200
        assert "private-value" not in response.text
        return response.json()["failure_event"]

    def fail(raw, **overrides):
        fields = dict(task_id="fetch", stage="fetch", error_reason="下载失败")
        fields.update(overrides)
        assert event_logger.log_event(**fields, event_name="task_failed", success=False,
                                      metadata={"raw_error": raw}, db_path=db)

    assert diagnose() is None
    fail("视频链接只允许使用公网 HTTP/HTTPS 端口 private-value")
    fail("没有足够的空间", task_id="other")
    assert diagnose() == {"code": "video_source_address_refused", "title": "视频地址不在允许范围", "retryable": False}
    fail("private-value")
    assert diagnose()["code"] == "unknown_error"
    fail("private-value", stage="other")
    assert diagnose() is None
    assert event_logger.log_event(task_id="fetch", stage="fetch", error_reason="下载失败", event_name="task_failed",
                                  success=False, metadata="invalid-json", db_path=db)
    assert diagnose() is None
    fail("视频链接只允许使用公网 HTTP/HTTPS 端口")
    job_store.upsert_job(**task, status="completed", db_path=agent_stack["jobs_db"])
    assert diagnose() is None
