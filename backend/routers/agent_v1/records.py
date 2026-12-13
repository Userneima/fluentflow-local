"""Agent routes that manage the records and read a task's own material: delete
one (only with ``confirm``), pin it, the restart-interrupted list and its
acknowledgement, the transcript in pages, the processing events, the note
writer's progress, and submitting a folder of recordings in one call.

Every operation that the page can also do is reached through ``backend/core``
(``task_actions``, ``task_records``, ``task_submission``, ``local_task_detail``),
never through the page's route, so the page and an agent cannot end up judging
the same thing differently.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from backend.core import (
    agent_cut,
    claude_vision,
    event_logger,
    job_store,
    local_folder_intake,
    local_task_detail,
    note_prompt,
    note_progress,
    task_actions,
    task_activity,
    task_submission,
)
from backend.core.local_request_scope import request_is_localhost, require_local_agent_access
from backend.core.task_detail_core import job_title
from backend.routers.agent_v1 import common
from backend.routers.agent_v1.common import _job_for_request

router = APIRouter(prefix="/agent/v1", dependencies=[Depends(require_local_agent_access)])

_ROUTE = "/agent/v1/tasks/local-folder"

# One page of a transcript a read_transcript call hands over. Long enough that a
# 3.5-hour interview is a handful of calls, small enough that the page arrives
# whole in one tool result (the note material's parts are smaller still).
TRANSCRIPT_PAGE_CHARS = 20_000
# One page of the note text a writer has produced so far, and of its events: a
# long note's draft and a task's whole event log do not fit one tool result.
NOTE_DRAFT_PAGE_CHARS = 20_000
EVENTS_PAGE_SIZE = 200
EVENTS_MAX_PAGE_SIZE = 500


@router.post("/tasks/local-folder")
async def submit_local_folder(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Queue every recording in a folder on this machine, one task per file.

    Localhost only, for the reason every by-path entry is: a server that
    accepts a filesystem path reads its own disk on someone else's request.
    Each file runs with the same options as a single by-path submission
    (``task_submission.agent_path_plan``) and answers with its task id or the
    reason it was refused; a recording already queued or running from this
    path is answered with that task (``duplicate_of_active``) instead of being
    started a second time.
    """
    if not request_is_localhost(request):
        raise HTTPException(status_code=403, detail="只有本机能按路径处理文件。")
    raw_options = payload.get("options") if isinstance(payload.get("options"), dict) else {}
    try:
        folder = local_folder_intake.resolve_folder(payload.get("path"))
        queued = await task_submission.queue_local_folder(
            folder,
            client_id=common._local_client_scope(request),
            raw_options=raw_options,
            route=_ROUTE,
        )
    except local_folder_intake.FolderIntakeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except agent_cut.AgentCutError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, **queued}


def _confirmed(payload: dict[str, Any]) -> bool:
    return payload.get("confirm") is True


def _job_title(job: dict[str, Any]) -> str:
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    return job_title(job, result, metadata)


@router.post("/tasks/{task_id}/delete")
def delete_agent_task(request: Request, task_id: str, payload: Optional[dict[str, Any]] = Body(None)) -> dict[str, Any]:
    """Delete one task and the files FluentFlow made for it, for good.

    ``confirm: true`` is required: deleting takes the note, the transcript and
    the output files away, and no answer from FluentFlow can bring them back.
    The refusal without it names the task, so the caller can read the title to
    the user and call again without a second read.
    """
    if not _confirmed(payload if isinstance(payload, dict) else {}):
        title = _job_title(_job_for_request(request, task_id))
        raise HTTPException(status_code=400, detail={
            "code": "confirm_required",
            "task_id": task_id,
            "title": title,
            "message": f"要删的是《{title}》。先把这条念给用户、得到明确同意，再带 confirm=true 调一次；删除不可撤销。",
        })
    try:
        return task_actions.delete_task(task_id, common._local_client_scope(request))
    except task_actions.Refused as exc:
        raise exc.as_http(agent=True) from exc


@router.post("/tasks/{task_id}/problem-dismissed")
def dismiss_problem(request: Request, task_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        job = task_actions.mark_problem_dismissed(
            task_id, payload.get("dismissed"), common._local_client_scope(request),
        )
    except task_actions.Refused as exc:
        raise exc.as_http(agent=True) from exc
    return {"ok": True, "task_id": task_id, "dismissed": bool(job_store.problem_dismissed_at_of(job))}


@router.post("/tasks/{task_id}/pin")
def pin_agent_task(request: Request, task_id: str, payload: Optional[dict[str, Any]] = Body(None)) -> dict[str, Any]:
    """Pin the task to the top of the records list, or unpin it
    (``{"pinned": false}``); ``task_actions.pin_task`` stores the mark."""
    body = payload if isinstance(payload, dict) else {}
    try:
        job = task_actions.pin_task(task_id, body.get("pinned", True), common._local_client_scope(request))
    except task_actions.Refused as exc:
        raise exc.as_http(agent=True) from exc
    pinned_at = job_store.pinned_at_of(job)
    return {
        "ok": True,
        "task_id": task_id,
        "pinned": bool(pinned_at),
        "pinned_at": pinned_at or None,
        "task": common._task_brief(job),
    }


@router.get("/interrupted")
def list_interrupted_tasks(request: Request) -> dict[str, Any]:
    """Tasks the last service restart cut off that the user has not been told
    about yet (``local_task_detail.interrupted_tasks``): what each was, whether
    it was running, whether it can be retried, and where to find the recording
    or the link when it cannot."""
    tasks = local_task_detail.interrupted_tasks(common._local_client_scope(request))
    return {"ok": True, "tasks": tasks}


@router.post("/interrupted/ack")
def acknowledge_interrupted_tasks(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Record that the user has seen these interruptions, so neither the page
    nor an agent asks again. Only the ids given are touched."""
    task_ids = payload.get("task_ids") if isinstance(payload, dict) else None
    if not isinstance(task_ids, list):
        raise HTTPException(status_code=422, detail="task_ids 要是一个任务 id 的列表。")
    acknowledged = job_store.acknowledge_restart_interruptions(
        [str(task_id) for task_id in task_ids],
        client_id=common._local_client_scope(request),
    )
    return {"ok": True, "acknowledged": acknowledged}


@router.get("/tasks/{task_id}/transcript")
def read_agent_transcript(request: Request, task_id: str, part: int = 1) -> dict[str, Any]:
    """One page of a task's transcript, the one its note is written from.

    Long recordings do not fit one tool result, so the transcript comes in
    pages split the way the note material is split
    (``claude_vision.transcript_parts``, on line boundaries): ``part`` is
    1-based, ``total_parts`` and ``next_part`` say where this is, and joining
    the pages with a newline in order gives the whole transcript. A transcript
    with speaker labels carries the same short rule for reading them at the
    top of each page.
    """
    job = _job_for_request(request, task_id)
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    text, speaker_labels = note_prompt.transcript_for_note(result)
    parts = claude_vision.transcript_parts(text, max_chars=TRANSCRIPT_PAGE_CHARS)
    if not parts:
        raise HTTPException(status_code=409, detail={
            "code": "no_transcript",
            "message": "这个任务还没有转录稿。",
        })
    if not 1 <= int(part) <= len(parts):
        raise HTTPException(status_code=400, detail={
            "code": "bad_part",
            "message": f"part 从 1 到 {len(parts)}；这次一共 {len(parts)} 页。",
        })
    chosen = parts[int(part) - 1]
    return {
        "ok": True,
        "task_id": task_id,
        "chars": len(text),
        "speaker_labels": speaker_labels,
        "part": chosen.index,
        "total_parts": chosen.total,
        "next_part": chosen.index + 1 if chosen.index < chosen.total else None,
        "starts_at": chosen.starts_at,
        "ends_at": chosen.ends_at,
        "text": chosen.text,
    }


@router.get("/tasks/{task_id}/events")
def read_agent_task_events(request: Request, task_id: str, offset: int = 0, limit: int = EVENTS_PAGE_SIZE) -> dict[str, Any]:
    """The task's processing events, oldest first: what happened, when, on
    which stage, how long it took and why it failed, which answers
    「卡在哪、什么时候断的」 on a task whose steps are gone or unclear. The
    stage stays the pipeline's own name, as ``get_task``'s ``stage`` does; the
    steps in Chinese are in ``get_task``'s ``activity``.

    One page at a time: ``offset`` and ``limit`` page through the log,
    ``next_offset`` is where the next page starts (null on the last), and
    ``count`` is how many events the task has.
    """
    _job_for_request(request, task_id)
    events = event_logger.list_task_events(task_id)
    page_size = max(1, min(int(limit or EVENTS_PAGE_SIZE), EVENTS_MAX_PAGE_SIZE))
    start = max(0, int(offset or 0))
    page = events[start:start + page_size]
    end = start + len(page)
    return {
        "ok": True,
        "task_id": task_id,
        "count": len(events),
        "offset": start,
        "next_offset": end if end < len(events) else None,
        "events": [
            {
                "at": event.get("created_at"),
                "name": event.get("event_name"),
                "stage": event.get("stage"),
                "seconds": event.get("duration_seconds"),
                "ok": None if event.get("success") is None else bool(event.get("success")),
                "error": event.get("error_reason"),
            }
            for event in page
        ],
    }


@router.get("/tasks/{task_id}/note-progress")
def read_agent_note_progress(request: Request, task_id: str, part: int = 1) -> dict[str, Any]:
    """How far FluentFlow's own note writer has got: the stage, the chapters
    and which are written, how many characters so far, and the text written so
    far. ``progress`` is null when no writer is on this task now — the note is
    done, failed, or being written by the calling agent itself.

    The text written so far comes one page at a time (``part``, 1-based,
    ``draft_chars`` is its whole length); ``next_part`` says where to go on.
    """
    job = _job_for_request(request, task_id)
    progress = task_activity.activity(job).note_progress
    draft = note_progress.draft(task_id) if progress else ""
    pages = max(1, -(-len(draft) // NOTE_DRAFT_PAGE_CHARS))
    if not 1 <= int(part) <= pages:
        raise HTTPException(status_code=400, detail={
            "code": "bad_part",
            "message": f"part 从 1 到 {pages}；这次一共 {pages} 页。",
        })
    start = (int(part) - 1) * NOTE_DRAFT_PAGE_CHARS
    return {
        "ok": True,
        "task_id": task_id,
        "progress": progress,
        "draft": draft[start:start + NOTE_DRAFT_PAGE_CHARS],
        "draft_chars": len(draft),
        "part": int(part),
        "total_parts": pages,
        "next_part": int(part) + 1 if int(part) < pages else None,
    }
