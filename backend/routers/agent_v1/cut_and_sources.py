"""Agent routes for the cut's reminders, handing its judgement back, the
video-link sources, the update check and stopping the service.

Every judgement is made in ``backend/core`` beside the one the page uses: the
places still asking the user and the judge's standing in ``task_actions`` and
``cut_trust``, whether the cut still waits in ``agent_cut``, the browser
whitelist in ``local_config.normalize_cookie_browser``, the link list filter in
``link_submission.list_link_jobs``, the release read in ``release_check``, and
whether anything may stop in ``service_stop`` (which asks ``task_activity``).
These routes only turn a request into a call.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request

from backend.core import (
    agent_cut,
    link_submission,
    local_config,
    release_check,
    service_stop,
    task_actions,
    video_source,
)
from backend.core.local_request_scope import require_local_agent_access
from backend.routers.agent_v1 import common
from backend.routers.agent_v1.common import _job_for_request

router = APIRouter(prefix="/agent/v1", dependencies=[Depends(require_local_agent_access)])

# What the task records when the judgement is handed back from a conversation:
# the page says the user chose it, with the same words.
GIVE_UP_REASON = "你在对话里选了让 FluentFlow 自己判断"

# One link job is a few hundred characters; 100 of them stay under what a host
# shows inline (the same cap list_tasks uses), and has_more says there are
# older ones to ask for.
LINK_JOBS_MAX = 100


def _action(call):
    try:
        return call()
    except task_actions.Refused as exc:
        raise exc.as_http(agent=True) from exc


@router.get("/tasks/{task_id}/cut-reminders")
def get_cut_reminders(request: Request, task_id: str) -> dict[str, Any]:
    """The places of this task's cut report still asking the user, and where
    its judge stands (``task_actions.cut_reminders``)."""
    return _action(lambda: task_actions.cut_reminders(task_id, common._local_client_scope(request)))


@router.post("/tasks/{task_id}/cut-reminders")
def choose_cut_reminders(
    request: Request, task_id: str, payload: Optional[dict[str, Any]] = Body(None),
) -> dict[str, Any]:
    """The user's answer about this task's judge's reminders: ``close`` them,
    keep asking, or ``reopen`` them (``task_actions.choose_cut_reminders``).
    Closing is refused unless the judge earned it. The answer is the places
    left and the judge's standing after the choice."""
    choice = str((payload or {}).get("choice") or "")
    scope = common._local_client_scope(request)
    _action(lambda: task_actions.choose_cut_reminders(task_id, choice, scope))
    return _action(lambda: task_actions.cut_reminders(task_id, scope))


@router.post("/tasks/{task_id}/agent-cut/give-up")
def give_up_agent_cut(request: Request, task_id: str) -> dict[str, Any]:
    """Stop waiting for the calling agent's judgement: FluentFlow judges the
    cut itself (``agent_cut.give_up``). The waiting task picks this up within
    seconds; refused with 409 when it is no longer waiting."""
    _job_for_request(request, task_id)
    if not agent_cut.give_up(task_id, common._local_client_scope(request), GIVE_UP_REASON):
        raise HTTPException(status_code=409, detail={
            "code": "not_waiting",
            "message": "这个任务已经不在等 agent 判断了：要么剪辑已经判断过，要么已经改由 FluentFlow 判断。",
        })
    return {"ok": True, "task_id": task_id}


@router.post("/video-sources/cookie-check")
async def check_video_cookies(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    """Whether a browser's saved login can be used to download a link
    (``video_source.check_browser_cookies``; read on a worker thread, as the
    page's route does). Nothing is sent anywhere."""
    browser = local_config.normalize_cookie_browser(payload.get("browser"))
    if not browser:
        options = "、".join(sorted(local_config.ALLOWED_COOKIE_BROWSERS))
        raise HTTPException(status_code=400, detail={
            "code": "unknown_browser",
            "message": f"浏览器只能是这些之一：{options}。",
        })
    result = await asyncio.to_thread(video_source.check_browser_cookies, browser)
    return {
        "ok": True,
        "browser": browser,
        "usable": bool(result.get("ok")),
        "sentence": video_source.cookie_check_answer(result),
        **{key: value for key, value in result.items() if key != "ok"},
    }


@router.get("/video-sources/jobs")
def list_link_jobs(request: Request, limit: int = 50) -> dict[str, Any]:
    """The tasks submitted as video links, newest first
    (``link_submission.list_link_jobs``)."""
    cap = max(1, min(int(limit or 50), LINK_JOBS_MAX))
    jobs = link_submission.list_link_jobs(limit=cap + 1, client_id=common._local_client_scope(request),
                                          include_agent=True)
    return {
        "ok": True,
        "jobs": [link_submission.link_job_brief(job) for job in jobs[:cap]],
        "has_more": len(jobs) > cap,
    }


@router.get("/release-check")
def check_release(request: Request) -> dict[str, Any]:
    """Whether a newer FluentFlow is out, and the command that updates this
    copy (``release_check.status``; it never waits on the network)."""
    return {"ok": True, **release_check.status(port=common._port(request))}


@router.post("/service/stop")
def stop_service(background_tasks: BackgroundTasks) -> dict[str, Any]:
    """Stop this service after the answer is sent, refusing while a task runs
    (``service_stop``)."""
    try:
        service_stop.check()
    except service_stop.TasksRunning as exc:
        raise HTTPException(status_code=409, detail={
            "code": "tasks_running",
            "message": str(exc),
            "running": exc.running,
        }) from exc
    background_tasks.add_task(service_stop.request_stop)
    return {"ok": True, "stopping": True}
