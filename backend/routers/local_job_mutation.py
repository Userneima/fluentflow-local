"""Local job-mutation routes: cancelling, stopping a step, carrying on, deleting."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request

from backend.core import review_note, study_record, task_actions, task_activity
from backend.core.job_store import get_job, list_job_summaries, update_job_marks
from backend.core.local_request_scope import request_client_id
from backend.core.local_task_detail import build_task_snapshot
from backend.core import problem_records
from backend.core.error_diagnosis_fields import with_error_diagnoses

router = APIRouter()


def _local_client_scope(request: Request) -> Optional[str]:
    return request_client_id(request) or "anonymous"


def _task_row(job: dict[str, Any], client_id: Optional[str]) -> dict[str, Any]:
    """The task as ``GET /jobs`` answers it, so the page can drop it into its
    list: its snapshot, its activity and whether it still counts as 有问题.

    The problem answer needs the other records (a later run of the same
    recording solves it, ``problem_records``), so it is read from the list,
    not from this task alone."""
    problems = problem_records.report(list_job_summaries(limit=None, client_id=client_id))
    return {
        **with_error_diagnoses(job),
        "task_snapshot": build_task_snapshot(job),
        "activity": task_activity.activity(job).as_dict(),
        "problem": problems.get(str(job.get("task_id") or ""), {
            "kind": "", "base": False, "open": False, "reason": "", "dismissed_at": "", "resolved_by": "",
        }),
    }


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
    return _task_row(job, client_id)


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
    return _task_row(job, client_id)


@router.post("/jobs/{task_id}/problem-dismissed")
def mark_problem_dismissed(
    request: Request,
    task_id: str,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """不管了 (``{"dismissed": true}``), or back to 有问题 (``false``):
    ``task_actions.mark_problem_dismissed``. The record leaves the 有问题
    filter and its count but stays in 全部; what counts as a problem, and
    which ones a later run already solved, is ``problem_records``."""
    client_id = _local_client_scope(request)
    body = payload if isinstance(payload, dict) else {}
    try:
        job = task_actions.mark_problem_dismissed(task_id, body.get("dismissed", True), client_id=client_id)
    except task_actions.Refused as exc:
        raise exc.as_http() from exc
    # The same shape as GET /jobs/{id}, so the page can drop it into its list.
    return _task_row(job, client_id)


@router.post("/jobs/{task_id}/study-skip")
def skip_reading(request: Request, task_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    client = _local_client_scope(request)
    if not get_job(task_id, client_id=client):
        raise HTTPException(status_code=404, detail="任务不存在")
    skip = payload.get("skip")
    if not isinstance(skip, bool):
        raise HTTPException(status_code=422, detail="skip must be true or false")
    if not update_job_marks(task_id, {"study_skipped": skip}):
        raise HTTPException(status_code=409, detail="无法更新，刷新记录再试")
    return _task_row(get_job(task_id, client_id=client) or {}, client)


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
    # Yes on the page then starts it (``/review-note``; review_note.AUTO_KEY).
    return {**_task_row(job, client_id), "review_note_offer": studied and review_note.offer_after_studied(job)}


@router.post("/jobs/{task_id}/review-note")
def write_review_note_after_studied(request: Request, task_id: str) -> dict[str, Any]:
    """He said yes to writing the review note 学完了 offered."""
    client_id = _local_client_scope(request)
    if not get_job(task_id, client_id=client_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        review_note.write_after_studied(task_id)
    except review_note.ReviewNoteError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _task_row(get_job(task_id, client_id=client_id) or {}, client_id)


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
