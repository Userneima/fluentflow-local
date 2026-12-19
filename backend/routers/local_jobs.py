"""Local job-query routes: list jobs, read one job, read one job's processing
detail, and the restart-interruption notice (list + acknowledge). Mutation,
cancellation, retry, artifacts, and SSE live elsewhere.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request

from backend.core import topic_agent, topic_notes
from backend.core.local_request_scope import request_is_localhost
from backend.core import cut_trust, note_progress, problem_records, study_record, study_topics, task_activity, task_steps
from backend.core.error_diagnosis_fields import with_error_diagnoses
from backend.core.local_error_diagnostics import playback_audio_diagnosis
from backend.core.job_store import (
    acknowledge_restart_interruptions,
    get_job,
    list_job_states,
    list_job_summaries,
    list_jobs,
)
from backend.core.local_task_detail import (
    build_task_detail,
    build_task_snapshot,
    interrupted_tasks,
)
from backend.core.request_scope import local_client_scope


router = APIRouter()


@router.get("/study-topics")
def study_topic_states(request: Request) -> dict[str, Any]:
    return {"topics": topic_notes.states(local_client_scope(request))}


@router.get("/study-topics/threads")
def topic_threads(request: Request) -> dict[str, Any]:
    return {"threads": topic_agent.threads() if request_is_localhost(request) else []}


@router.post("/study-topics")
def generate_topic_note(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    owner = local_client_scope(request)
    title = str(payload.get("title") or "")
    try:
        if payload.get("cancel"):
            return topic_notes.cancel(owner, title, payload["cancel"])
        target = payload.get("thread")
        writer = payload.get("writer", "agent")
        if target and (writer != "agent" or not request_is_localhost(request)):
            raise topic_notes.TopicError("请从本机选择对话。")
        state = topic_notes.start(owner, title, str(payload.get("revision") or ""), writer)
        if target and state.get("run"):
            topic_agent.send(target, state["run"])
        return state
    except topic_notes.TopicError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/jobs")
def get_jobs(
    request: Request,
    limit: Optional[int] = None,
    include_result: bool = False,
    updated_since: Optional[str] = None,
    view: Optional[str] = None,
) -> dict[str, Any]:
    """Every job by default; ``limit`` caps it, ``updated_since`` narrows a poll
    to the rows written since the newest ``updated_at`` the caller already has.

    ``view=activity`` answers only whether each task is still working (its
    status and ``activity``), for the restart guard: tenths of a second where
    the full list can take seconds. A service from before this view ignores the
    parameter and sends the full list, whose rows carry the same ``activity``,
    so a guard that asks for it works against either."""
    client_id = local_client_scope(request)
    if view == "activity":
        states = list_job_states(client_id=client_id)
        steps = task_steps.steps_of(str(job["task_id"]) for job in states)
        return {"jobs": [
            {
                "task_id": job["task_id"],
                "status": job["status"],
                "activity": task_activity.activity(job, steps.get(str(job["task_id"]), [])).as_dict(),
            }
            for job in states
        ]}
    limit_value = limit if limit and limit > 0 else None
    # A note being written changes its row's progress without writing the row.
    writing = note_progress.live_task_ids()
    jobs = (
        list_jobs(limit=limit_value, client_id=client_id, updated_since=updated_since, also_task_ids=writing)
        if include_result
        else list_job_summaries(limit=limit_value, client_id=client_id, updated_since=updated_since,
                                also_task_ids=writing)
    )
    if not jobs:
        return {"jobs": []}
    # 有问题 is judged over every record, not only the ones this answer
    # carries: whether a problem was solved by a later run needs the later run,
    # which an incremental poll or a capped list does not include
    # (``problem_records``).
    all_jobs = jobs if limit_value is None and not updated_since else list_job_summaries(limit=None, client_id=client_id)
    steps = task_steps.steps_of(str(job.get("task_id") or "") for job in all_jobs)
    problems = problem_records.report(all_jobs, steps)
    if updated_since and limit_value is None and not include_result:
        # A later success resolves old failures without touching their stamps.
        # Send those summaries in the same poll, preserving the list order.
        changed = {job["task_id"] for job in jobs}
        resolved = {key for key, item in problems.items() if item["resolved_by"] in changed}
        if resolved - changed:
            jobs = [job for job in all_jobs if job["task_id"] in changed or job["task_id"] in resolved]
    topics = study_topics.topics_for(jobs)
    no_problem = {"kind": "", "base": False, "open": False, "reason": "", "dismissed_at": "", "resolved_by": ""}
    return {"jobs": [
        {
            **with_error_diagnoses(job if include_result else _list_row(job)),
            **({"study_topic": topics[job["task_id"]]} if job.get("task_id") in topics else {}),
            "study_course": study_record.course_of(job),
            "task_snapshot": build_task_snapshot(job) if include_result else _list_snapshot(build_task_snapshot(job)),
            "activity": task_activity.activity(job, steps.get(str(job.get("task_id") or ""), [])).as_dict(),
            "problem": problems.get(str(job.get("task_id") or ""), no_problem),
        }
        for job in jobs
    ]}


# What a list row leaves to the task's own read (``GET /jobs/{id}``, or its
# ``/detail`` for the processing page), because no list reader uses it: the
# files a task made other than the two the editor plays from the row while it
# reads the task (the cut copy, which the card offers too, and the playback
# audio, which retranscribing also reads), the previews' second copies, and the
# snapshot's files, actions and data checks. They were about a third of the
# list's 3.2 MB on 300 tasks (2026-11-26).
_LIST_ARTIFACTS = ("debreath_media", "playback_audio")
_LIST_DROPPED_RESULT_KEYS = ("summary_preview", "transcript_text_preview")
_LIST_DROPPED_SNAPSHOT_KEYS = ("artifacts", "actions", "step_statuses", "data_quality")


def _list_row(job: dict[str, Any]) -> dict[str, Any]:
    result = job.get("result")
    if not isinstance(result, dict):
        return job
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    trimmed = {key: value for key, value in result.items() if key not in _LIST_DROPPED_RESULT_KEYS}
    trimmed["artifacts"] = {key: artifacts[key] for key in _LIST_ARTIFACTS if key in artifacts}
    return {**job, "result": trimmed}


def _list_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in snapshot.items() if key not in _LIST_DROPPED_SNAPSHOT_KEYS}


@router.get("/jobs/interrupted")
def get_interrupted_jobs(request: Request) -> dict[str, Any]:
    """Tasks the last service restart cut off that have not been acknowledged."""
    return {"tasks": interrupted_tasks(local_client_scope(request))}


@router.post("/jobs/interrupted/acknowledge")
def acknowledge_interrupted_jobs(
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """Record that the user has seen these interruptions, so no window shows them again."""
    raw_ids = payload.get("task_ids") if isinstance(payload, dict) else None
    if not isinstance(raw_ids, list):
        raise HTTPException(status_code=422, detail="task_ids must be a list")
    acknowledged = acknowledge_restart_interruptions(
        [str(task_id) for task_id in raw_ids],
        client_id=local_client_scope(request),
    )
    return {"ok": True, "acknowledged": acknowledged}


def _with_cut_waiting(result: Any) -> Any:
    """The result with how many places of its cut report still wait for the
    user (``cut_trust.waiting``, none once they closed that judge's reminders),
    written as ``survey.to_judge``, the field a records-list row carries.

    The editor's header shows that number; computed from the report alone on
    the page it kept counting places the user had stopped being asked about
    (owner, 2026-12-01: 关了存疑提醒，顶上还写「剪辑有 8 处需要你判断」).
    """
    if not isinstance(result, dict):
        return result
    debreath = result.get("debreath")
    survey = debreath.get("survey") if isinstance(debreath, dict) else None
    if not isinstance(survey, dict) or not isinstance(survey.get("report"), dict):
        return result
    return {**result, "debreath": {**debreath, "survey": {**survey, "to_judge": cut_trust.waiting(survey)}}}


@router.get("/jobs/{task_id}")
def get_job_detail(request: Request, task_id: str) -> dict[str, Any]:
    job = get_job(task_id, client_id=local_client_scope(request))
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    result = job.get("result") if isinstance(job.get("result"), dict) else None
    if isinstance(result, dict):
        result = _with_cut_waiting(result)
        # Why the player has nothing of FluentFlow's own to play, in the user's
        # words; only this read carries it, the list does not.
        problem = playback_audio_diagnosis(result)
        if problem:
            result = {**result, "playback_audio_problem": problem}
        job = {**job, "result": result}
    return {
        **with_error_diagnoses(job), "task_snapshot": build_task_snapshot(job), "activity": task_activity.activity(job).as_dict(),
        # Whether the cut report still asks the user about its judge's places.
        "cut_standing": cut_trust.of_job(job),
    }


@router.get("/jobs/{task_id}/note-progress")
def get_note_progress(request: Request, task_id: str) -> dict[str, Any]:
    """How far FluentFlow's own writer has got on the note, and the text written
    so far; both empty when no writer is on it. Polled by the editor every few
    seconds while the note is written, so it reads nothing it does not show."""
    job = get_job(task_id, client_id=local_client_scope(request))
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    progress = task_activity.activity(job).note_progress
    return {"progress": progress, "draft": note_progress.draft(task_id) if progress else ""}


@router.get("/jobs/{task_id}/detail")
def get_job_processing_detail(request: Request, task_id: str) -> dict[str, Any]:
    job = get_job(task_id, client_id=local_client_scope(request))
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    steps = task_steps.steps_of([task_id]).get(task_id, [])
    # The timeline is read from the steps (``build_task_detail``); the steps
    # are given too, with what they mean for the task as a whole.
    return {
        **build_task_detail(job),
        "steps": steps,
        "activity": task_activity.activity(job, steps).as_dict(),
        "step_timings": task_steps.timings(job, steps),
    }
