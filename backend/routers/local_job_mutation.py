"""Local job-mutation routes: cancelling, stopping a step, carrying on, deleting."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request

from backend.core import study_record, task_actions, task_activity
from backend.core.job_store import get_job
from backend.core.local_request_scope import request_client_id
from backend.core.local_task_detail import build_task_snapshot

router = APIRouter()


def _local_client_scope(request: Request) -> Optional[str]:
    return request_client_id(request) or "anonymous"


@router.post("/jobs/{task_id}/cancel")
async def cancel_job(request: Request, task_id: str) -> dict[str, Any]:
    try:
        return await task_actions.cancel_task(task_id, _local_client_scope(request))
    except task_actions.Refused as exc:
        raise exc.as_http() from exc


@router.post("/jobs/{task_id}/stop")
async def stop_job_step(request: Request, task_id: str) -> dict[str, Any]:
    """Stop the step the task is on (``task_actions.stop_step``)."""
    try:
        return await task_actions.stop_step(task_id, _local_client_scope(request))
    except task_actions.Refused as exc:
        raise exc.as_http() from exc


@router.post("/jobs/{task_id}/resume")
async def resume_job(request: Request, task_id: str) -> dict[str, Any]:
    """Carry the task on from the step that did not finish
    (``task_actions.resume_task``): 接着做, or 重做这一步 for a failed one."""
    try:
        return await task_actions.resume_task(task_id, _local_client_scope(request))
    except task_actions.Refused as exc:
        raise exc.as_http() from exc


@router.post("/jobs/{task_id}/pin")
def pin_job(
    request: Request,
    task_id: str,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """Pin a record to the top of the list, or unpin it (``{"pinned": false}``).

    Stored and judged by ``task_actions.pin_task``, which the agent API calls
    too, so the page and an agent pin the same way. The page applies the
    returned row itself; other windows see it on their next full read.
    """
    client_id = _local_client_scope(request)
    try:
        job = task_actions.pin_task(task_id, payload.get("pinned", True) if isinstance(payload, dict) else True,
                                    client_id=client_id)
    except task_actions.Refused as exc:
        raise exc.as_http() from exc
    # The same shape as GET /jobs/{id}, so the page can drop it into its list.
    return {**job, "task_snapshot": build_task_snapshot(job), "activity": task_activity.activity(job).as_dict()}


@router.post("/jobs/{task_id}/chat-use")
def mark_chat_use(
    request: Request,
    task_id: str,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """Only used in the conversation (``{"chat_use": true}``), or back among
    the ordinary records (``{"chat_use": false}``): ``task_actions.mark_chat_use``.
    The page keeps those tasks out of 处理记录 and stops counting their cut
    places as waiting; an agent sets it on submit when the user says so."""
    client_id = _local_client_scope(request)
    body = payload if isinstance(payload, dict) else {}
    try:
        job = task_actions.mark_chat_use(task_id, body.get("chat_use", True), client_id=client_id)
    except task_actions.Refused as exc:
        raise exc.as_http() from exc
    # The same shape as GET /jobs/{id}, so the page can drop it into its list.
    return {**job, "task_snapshot": build_task_snapshot(job), "activity": task_activity.activity(job).as_dict()}


@router.post("/jobs/{task_id}/studied")
def mark_studied(
    request: Request,
    task_id: str,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """学完了: mark the note studied with an optional verdict, or take it back
    (``{"studied": false}``); ``study_record.mark`` says what that keeps."""
    client_id = _local_client_scope(request)
    body = payload if isinstance(payload, dict) else {}
    studied = body.get("studied", True)
    if not isinstance(studied, bool):
        raise HTTPException(status_code=422, detail="studied must be true or false")
    try:
        study_record.mark(task_id, studied=studied, verdict=body.get("verdict") or None, client_id=client_id)
    except study_record.StudyError as exc:
        raise HTTPException(status_code=404 if "不存在" in str(exc) else 409, detail=str(exc)) from exc
    job = get_job(task_id, client_id=client_id) or {}
    return {**job, "task_snapshot": build_task_snapshot(job), "activity": task_activity.activity(job).as_dict()}


def _delete_job_for_request(request: Request, task_id: str) -> dict[str, Any]:
    try:
        return task_actions.delete_task(task_id, _local_client_scope(request))
    except task_actions.Refused as exc:
        raise exc.as_http() from exc


@router.delete("/jobs/{task_id}")
def delete_job(request: Request, task_id: str) -> dict[str, Any]:
    return _delete_job_for_request(request, task_id)


@router.post("/jobs/{task_id}/delete")
def delete_job_fallback(request: Request, task_id: str) -> dict[str, Any]:
    return _delete_job_for_request(request, task_id)
