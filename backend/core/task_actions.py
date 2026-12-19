"""What can be done to a task, one function per operation.

The page's routes and the Agent API both call these and do nothing else but
turn a request into a call and a ``Refused`` into an answer (409, or 404 for a
task that is not there). An operation only one of them could reach was how
agents were left unable to change a cut (to-do items 7 and 15, 2026-10-18).

Each operation checks what it needs (the task exists, whether it is busy is
asked of ``task_activity``, whether the queue is working is asked of
``task_queue``) and refuses in the user's words, with a code an agent can act
on. Here so far: the processing report's three answers (turn a decision
around, agree with it, undo a change), cancelling a task, stopping the step it
is on, carrying it on from the step that did not finish, pinning a record, and
deleting a finished one. Re-cutting, rewriting the note and retrying are in
``task_reruns`` and ``task_submission``.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from backend.core import (
    agent_cut,
    cut_trust,
    model_usage,
    debreath_job,
    local_intake_flow,
    original_locator,
    survey_cut,
    task_activity,
    task_flow,
    task_steps,
    task_stop,
    visual_note_job,
)
from backend.core.event_context import event_metadata
from backend.core.event_logger import log_event
from backend.core.job_store import (
    CHAT_USE_AT_KEY,
    PINNED_AT_KEY,
    PROBLEM_DISMISSED_AT_KEY,
    RESTART_INTERRUPTION_KEY,
    cancel_job_steps,
    delete_jobs,
    get_job,
    chat_use_at_of,
    pinned_at_of,
    problem_dismissed_at_of,
    reopen_job,
    update_job_marks,
    update_job_metadata,
    upsert_job,
)
from backend.core.local_job_runtime import JOB_EVENTS
from backend.core.storage_cleanup import cleanup_task_all_files
from backend.core.task_queue import _start_behind_queue, entering_queue, queue_is_busy

logger = logging.getLogger(__name__)

RunLater = Callable[..., Any]


class Refused(Exception):
    """An operation that cannot be done now: ``message`` in the user's words,
    ``code`` for an agent, ``status`` the HTTP answer (409 unless the task is
    not there)."""

    def __init__(self, message: str, code: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}

    def as_http(self, *, agent: bool = False) -> Any:
        """The answer a route gives: the page reads the sentence, an agent
        the code and the sentence."""
        from fastapi import HTTPException

        return HTTPException(status_code=self.status, detail=self.as_dict() if agent else self.message)


def _job(task_id: str, client_id: Optional[str], missing: str = "Job not found") -> dict[str, Any]:
    job = get_job(task_id, client_id=client_id)
    if not job:
        raise Refused(missing, "not_found", status=404)
    return job


def _in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=model_usage.carry(work), name="fluentflow-task-action", daemon=True).start()


# ── the processing report: turn around, agree, undo ─────────────────────────

# Re-renders taken for a task and not finished yet, report and note included.
_accepted: set[str] = set()
_accepted_lock = threading.Lock()


def _accept_rerender(task_id: str, client_id: Optional[str], run_later: RunLater,
                     work: Callable[[bool], Any]) -> dict[str, Any]:
    """Refuse a re-render now for the same reasons as any other render, else
    run ``work`` and then write the note again from the new cut."""
    job = _job(task_id, client_id)
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    if debreath_job.is_running(result):
        raise Refused("这个任务正在重新导出，等这次导完", "rerendering")
    current = task_activity.activity(job)
    if current.busy and task_steps.NOTE in current.open_steps:
        raise Refused("笔记正在写，等写完再改，免得两边的结果互相覆盖。", "note_running")
    if current.busy:
        raise Refused(f"这个任务{current.label or '还在处理'}，等它结束再改。", "busy")
    if queue_is_busy():
        raise Refused("有任务正在处理中，等队列空下来再改。", "queue_busy")
    with _accepted_lock:
        if task_id in _accepted:
            raise Refused("这个任务正在重新导出，等这次导完", "rerendering")
        try:
            original_locator.locate(task_id, client_id)
            debreath_job.claim(task_id)
        except (debreath_job.DebreathError, original_locator.OriginalMissing) as exc:
            raise Refused(str(exc), "cannot_render") from exc
        # Held until the work, the report and the note are done, not only the
        # render: a second click while the report is written would start from
        # decisions this one is about to replace.
        _accepted.add(task_id)

    def _run() -> None:
        try:
            try:
                work(True)
            except Exception:  # noqa: BLE001 - recorded on the survey
                logger.exception("re-render of %s failed", task_id)
                return
            latest = (get_job(task_id, client_id=client_id) or {}).get("result") or {}
            # The note was written from the earlier cut; it is written again from
            # this one so it matches.
            if not latest.get("note_declined") and (latest.get("summary_markdown") or local_intake_flow.note_is_wanted(task_id, client_id)):
                local_intake_flow.mark_note_running(task_id, client_id)
                local_intake_flow.write_note(task_id, client_id)
        finally:
            debreath_job.release(task_id)
            with _accepted_lock:
                _accepted.discard(task_id)

    run_later(_run)
    return {"ok": True, "task_id": task_id, "accepted": True}


def flip_cut_decision(task_id: str, ref: str, client_id: Optional[str] = None,
                      run_later: RunLater = _in_background) -> dict[str, Any]:
    """Turn one decision of the processing report around: what was cut is put
    back, what was kept is cut, and the cut is rendered again
    (``survey_cut.flip``). Answers once the work is accepted."""
    return _accept_rerender(task_id, client_id, run_later,
                            lambda claimed: survey_cut.flip(task_id, ref, client_id=client_id, claimed=claimed))


def undo_cut_change(task_id: str, index: int, client_id: Optional[str] = None,
                    run_later: RunLater = _in_background) -> dict[str, Any]:
    """Undo one of the user's earlier changes from the report's bin
    (``survey_cut.undo_change``); the cut is rendered again."""
    return _accept_rerender(task_id, client_id, run_later,
                            lambda claimed: survey_cut.undo_change(task_id, index, client_id=client_id, claimed=claimed))


def answer_cut_decisions(task_id: str, keys: list[str], verdict: str,
                         client_id: Optional[str] = None) -> dict[str, Any]:
    """Agree with items of the report as they are ("剪得对" / "确实该保留"),
    or take that back (``pending``). Nothing is rendered."""
    try:
        return {"ok": True, **survey_cut.verdict(task_id, keys, verdict, client_id=client_id)}
    except survey_cut.ReviewError as exc:
        raise Refused(str(exc), "cut_report") from exc


def cut_reminders(task_id: str, client_id: Optional[str] = None) -> dict[str, Any]:
    """The places of this task's cut report still asking the user, and where
    its judge stands (``cut_trust``): its reminders closed, closing them
    offered, how many of its decisions the user agreed with, and the sentence
    the page shows. Read-only; the answer is the user's (``choose_cut_reminders``)."""
    job = _job(task_id, client_id, "任务不存在")
    survey = debreath_job.debreath_state(job.get("result")).get("survey")
    if not isinstance(survey, dict) or not isinstance(survey.get("report"), dict):
        raise Refused("这个任务没有处理说明", "no_report")
    standing = cut_trust.of_job(job) or {}
    # Only for the conversation (decision 6.116): nothing is asked.
    chat_use = bool(chat_use_at_of(job))
    left = set() if chat_use else set(cut_trust.asking_places(survey))
    keep = ("key", "kind", "action", "text", "start", "end", "said", "doubt")
    # A place two judge sections both carry is asked about once, in the place
    # it first appears: the page counts it once too (``waiting`` is the page's
    # number, not the report's rows).
    places: list[dict[str, Any]] = []
    seen: set[str] = set()
    for section in survey["report"].get("sections") or []:
        if not isinstance(section, dict) or not section.get("judge"):
            continue
        for item in section.get("items") or []:
            if not isinstance(item, dict) or item.get("key") not in left:
                continue
            key = str(item.get("key"))
            if key in seen:
                continue
            seen.add(key)
            places.append({name: item.get(name) for name in keep if item.get(name) is not None})
    return {
        "ok": True,
        "task_id": task_id,
        "judged_by": survey.get("judged_by"),
        "released": bool(standing.get("released")),
        "offer": bool(standing.get("offer")),
        "turned_recently": bool(standing.get("turned_recently")),
        "agreed": standing.get("agreed") or 0,
        "tasks": standing.get("tasks") or 0,
        "sentence": agent_cut.CHAT_USE_NOT_ASKED if chat_use else standing.get("sentence"),
        "chat_use": chat_use,
        "waiting": len(places),
        "places": places,
    }


def choose_cut_reminders(
    task_id: str, choice: str, client_id: Optional[str] = None, page: bool = False,
) -> dict[str, Any]:
    """The user's answer about the reminders of this task's judge (close,
    keep asking, reopen; ``cut_trust.choose``). The page and an agent both
    call it on the user's word; closing is offered only once that judge has
    earned it, never taken on FluentFlow's own judgement. ``page`` marks the
    user's own click: stopping every judge's reminders (``close_all``, decision
    2.21) is the page's, so an agent relaying the user cannot take it."""
    if choice == "close_all" and not page:
        raise Refused("「以后都不问了」只能在页面上的处理说明里点", "cut_reminders")
    job = _job(task_id, client_id, "任务不存在")
    try:
        return {"ok": True, "standing": cut_trust.choose(job, choice)}
    except cut_trust.ChoiceError as exc:
        raise Refused(str(exc), "cut_reminders") from exc


def cut_report(task_id: str, client_id: Optional[str] = None, section: Optional[str] = None) -> dict[str, Any]:
    """The processing report as an agent reads it: every decision with the
    ``ref`` that turns it around and the ``key`` that agrees with it, the
    user's earlier changes (``index`` undoes one) and the answers so far.

    The sections the page folds away (其他处理 held 194 of 203 items, 82% of
    a long recording's report) come as a title and a count; ``section`` names
    one to read in full."""
    job = _job(task_id, client_id, "任务不存在")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    survey = debreath_job.debreath_state(result).get("survey") or {}
    report = survey.get("report") if isinstance(survey, dict) else None
    if not isinstance(report, dict):
        raise Refused("这个任务没有处理说明", "no_report")
    keep = ("ref", "key", "kind", "action", "text", "start", "end", "said", "unsure", "doubt")
    standing = cut_trust.of_job(job) or {}
    # Reminders closed, or a task only for the conversation (6.116): no
    # section asks the user.
    released = bool(standing.get("released")) or bool(chat_use_at_of(job))
    return {
        "ok": True,
        "task_id": task_id,
        "summary": report.get("summary"),
        # The user closed this judge's reminders (cut_trust): the report no
        # longer asks; the group is still there to read and turn around.
        "judge_released": standing.get("sentence") if released else None,
        # Closing them is offered on the page; only the user decides.
        "reminder_offer": standing.get("sentence") if standing.get("offer") else None,
        "sections": [_report_section(part, keep, section, released) for part in report.get("sections") or []],
        "user_changes": [
            {"index": index, **{k: change.get(k) for k in ("kind", "start", "end", "model_said", "user_said", "at", "undone_at")}}
            for index, change in enumerate(survey.get("user_changes") or [])
        ],
        "agreed": sorted((survey.get("verdicts") or {}).keys()),
        "rerendering": bool(survey.get("rerendering")),
    }


def _report_section(part: dict[str, Any], keep: tuple[str, ...], wanted: Optional[str], released: bool = False) -> dict[str, Any]:
    items = part.get("items") or []
    shown: dict[str, Any] = {"title": part.get("title"), "to_judge": bool(part.get("judge")) and not released}
    folded = bool(part.get("folded")) and not part.get("judge")
    if folded and (wanted or "").strip() != str(part.get("title") or ""):
        return {**shown, "folded": True, "item_count": len(items)}
    return {**shown, "items": [{k: item.get(k) for k in keep if item.get(k) is not None} for item in items]}


# ── pin, delete ──────────────────────────────────────────────────────────────

def pin_task(task_id: str, pinned: Any, client_id: Optional[str] = None) -> dict[str, Any]:
    """Pin a record to the top of the list, or unpin it (``study_record.mark``
    unpins a task when it is marked studied).

    Stored as ``metadata.pinned_at`` and nothing else. ``updated_at`` is left
    alone on purpose: pinning is not a change to the task, and unpinning one
    must put it back where it was; ``update_job_marks`` says when the mark
    moved instead, so a page keeps this over a reply read before it.
    """
    job = _job(task_id, client_id, "任务不存在")
    if not isinstance(pinned, bool):
        raise Refused("pinned 要传 true 或 false。", "bad_pinned", status=422)
    already = bool(pinned_at_of(job))
    if pinned != already:
        stamp = datetime.now(timezone.utc).isoformat() if pinned else None
        update_job_marks(task_id, {PINNED_AT_KEY: stamp})
        job = get_job(task_id, client_id=client_id) or job
    return job


def mark_chat_use(task_id: str, value: Any, client_id: Optional[str] = None) -> dict[str, Any]:
    """Mark the task as used only in the conversation (``{"chat_use": true}``),
    or put it back among the ordinary records.

    The page keeps those tasks out of 处理记录 and stops counting their cut
    places as waiting for the user; the agent can set it when it submits (the
    user said they only want a quick look). Stored as ``metadata.chat_use_at``
    and nothing else; like a pin it leaves ``updated_at`` alone, and
    ``update_job_marks`` says when it moved.
    """
    job = _job(task_id, client_id, "任务不存在")
    if not isinstance(value, bool):
        raise Refused("chat_use 要传 true 或 false。", "bad_chat_use", status=422)
    already = bool(chat_use_at_of(job))
    if value != already:
        stamp = datetime.now(timezone.utc).isoformat() if value else None
        update_job_marks(task_id, {CHAT_USE_AT_KEY: stamp})
        job = get_job(task_id, client_id=client_id) or job
    return job


def mark_problem_dismissed(task_id: str, dismissed: Any, client_id: Optional[str] = None) -> dict[str, Any]:
    """Say 不管了 about a record that counts as 有问题, or put it back.

    Stored as ``metadata.problem_dismissed_at`` and nothing else: the record
    leaves the 有问题 filter and its count but stays in 全部 (the page and
    ``problem_records``), and nothing about the task itself changes. Like a
    pin it leaves ``updated_at`` alone, and ``update_job_marks`` says when the
    mark moved.
    """
    job = _job(task_id, client_id, "任务不存在")
    if not isinstance(dismissed, bool):
        raise Refused("dismissed 要传 true 或 false。", "bad_dismissed", status=422)
    already = bool(problem_dismissed_at_of(job))
    if dismissed != already:
        stamp = datetime.now(timezone.utc).isoformat() if dismissed else None
        update_job_marks(task_id, {PROBLEM_DISMISSED_AT_KEY: stamp})
        job = get_job(task_id, client_id=client_id) or job
    return job


def delete_task(task_id: str, client_id: Optional[str] = None) -> dict[str, Any]:
    """Delete a finished task and the files it made, if they are
    FluentFlow's own (``cleanup_task_all_files`` never touches the user's
    files). A task still queued or working is refused: its runner would write
    the task back afterwards (``test_delete_busy_task``).
    """
    job = _job(task_id, client_id, "任务不存在")
    if job.get("status") in {"queued", "running"}:
        raise Refused("这个任务还在排队或处理中，先停止它，再删除。", "running")
    busy = task_activity.busy_reason(job)
    if busy:
        raise Refused(busy, "busy")
    cleanup_task_all_files(task_id, job.get("metadata"))
    if not delete_jobs([task_id], client_id=client_id):
        raise Refused("任务不存在", "not_found", status=404)
    return {"ok": True, "task_id": task_id, "deleted": True}


# ── cancel, stop, carry on ───────────────────────────────────────────────────

_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


async def cancel_task(task_id: str, client_id: Optional[str]) -> dict[str, Any]:
    """Cancel a task that has not finished transcribing (queued or running)."""
    job = _job(task_id, client_id)
    if job.get("status") in _TERMINAL_STATUSES:
        raise Refused(f"Job is already {job.get('status')}", "already_finished")

    cancelled_running_task = await JOB_EVENTS.cancel(task_id)
    cancelled_steps = cancel_job_steps(task_id)
    upsert_job(
        task_id=task_id,
        status="cancelled",
        client_id=job.get("client_id") or client_id,
        stage=job.get("stage") or "cancelled",
        progress=job.get("progress") or 0,
        source_type=job.get("source_type"),
        source_filename=job.get("source_filename"),
        source_file_size_mb=job.get("source_file_size_mb"),
        summary_status=job.get("summary_status"),
        error_reason="user_cancelled",
        metadata=job.get("metadata"),
    )
    await JOB_EVENTS.publish(
        task_id,
        {"stage": "error", "progress": job.get("progress") or 0, "error": "Task cancelled"},
    )
    log_event(
        task_id=task_id,
        event_name="task_cancelled",
        source_type=job.get("source_type"),
        source_filename=job.get("source_filename"),
        source_file_size_mb=job.get("source_file_size_mb"),
        stage=job.get("stage"),
        success=False,
        metadata=event_metadata(trigger="background_tasks"),
    )
    return {
        "ok": True,
        "task_id": task_id,
        "status": "cancelled",
        "cancelled_running_task": cancelled_running_task,
        "cancelled_steps": cancelled_steps,
        "queued_before_cancel": False,
    }


async def stop_step(task_id: str, client_id: Optional[str]) -> dict[str, Any]:
    """Stop the step the task is on: its transcription process, encode,
    Claude command line, or the request it is waiting on. The step is recorded
    as stopped, the task reads 已停下, and ``resume_task`` carries it on from
    there."""
    # The stop is registered before anything is read from the task store: the
    # note's thread sends its next chapter within milliseconds of the last
    # answer, and must see this stop. Reading first let one more request out
    # after the user pressed 停止, paid for by them (review of 2026-11-27: the
    # step write moved off the event loop, and with it that window widened).
    running = JOB_EVENTS.is_running(task_id)
    killed = task_stop.request(task_id) if running else 0
    job = _job(task_id, client_id, "任务不存在")
    starting = entering_queue(task_id)
    if starting and not running:
        killed = task_stop.request(task_id)
    recorded = (await task_steps.steps_of_off_loop([task_id])).get(task_id, [])
    current = task_activity.activity(job, recorded)
    open_steps = [name for name, status in task_steps.statuses(recorded).items() if status in task_steps.OPEN]

    if not open_steps and not starting and not JOB_EVENTS.is_running(task_id):
        if current.busy:
            raise Refused("这是单独发起的重新剪辑或重写笔记，不能停下，等它做完。", "rerun_not_stoppable")
        raise Refused("这个任务现在没有在做的步骤。", "not_working")
    if not running and not starting:
        # Still waiting its turn: no runner to cancel, and its thread starts
        # only once it has one, so this is early enough. The queue sees it and
        # does not start the task (``task_queue._start_behind_queue``).
        killed = task_stop.request(task_id)
    step = current.current_step or (open_steps[0] if open_steps else None)
    stopped_at_its_note = (job.get("status") in {"queued", "running"} and not task_stop.shutting_down()
                           and _transcript_note_under_way(task_id, client_id))
    if stopped_at_its_note:
        # A transcript file (a subtitle file, a link's captions) whose
        # transcript is stored and whose first note was being written: stopped
        # at its note, as a recording is once its transcript is stored. It
        # read 已取消 before (the review of 2026-11-26), while its note step
        # read 已停下; 接着做 writes the note from the stored transcript. Not
        # while the service stops: the steps stay as they are then, and a
        # cancelled task keeps the user's stop over the restart. Written
        # before the runner is cancelled: a cancelled runner marks its task
        # 已取消, and a cancelled task cannot be written back (``upsert_job``),
        # so the order decided which one the user saw (review of 2026-11-27).
        local_intake_flow._patch_result(task_id, client_id, {
            "summary_status": "failed", "summary_error": task_steps.STOPPED_NOTE, "summary_skipped": False,
        })
        upsert_job(task_id=task_id, status="completed", stage="done", summary_status="failed",
                   client_id=job.get("client_id"), metadata={"queue_wait": None})
    cancelled = await JOB_EVENTS.cancel(task_id)
    # Whatever no runner closes (a task still waiting for its turn).
    await task_steps.close_open_off_loop(task_id, stopped=True)
    if not task_stop.shutting_down():
        # The run is over, so the page must stop saying it was carried on after
        # a restart. A run that ended by itself clears it; a task stopped
        # before its runner started has no run to do that, and would keep the
        # mark over its own 已停下 (review of 2026-11-27).
        update_job_metadata(task_id, {task_flow.RESTART_RESUMED_KEY: None})

    if not stopped_at_its_note and job.get("status") in {"queued", "running"}:
        # Stopped before its transcript was stored: it reads stopped now, as a
        # cancel does, not once the task ahead of it in line is done (its
        # runner keeps its place until then, so the line stays serial).
        upsert_job(task_id=task_id, status="cancelled", client_id=job.get("client_id"),
                   stage=job.get("stage") or "cancelled", error_reason="user_stopped",
                   metadata={"queue_wait": None})
    if task_steps.NOTE in open_steps and job.get("status") == "completed":
        # The note's thread finishes on its own a few seconds later; until
        # then the task would still read 正在写笔记.
        result = (get_job(task_id, client_id=client_id) or {}).get("result") or {}
        if str(result.get("summary_status") or "") == "pending" and not str(result.get("summary_markdown") or "").strip():
            local_intake_flow._patch_result(task_id, client_id, {
                "summary_status": "failed", "summary_error": task_steps.STOPPED_NOTE, "summary_skipped": False,
            })
            upsert_job(task_id=task_id, status="completed", stage="done", summary_status="failed", client_id=job.get("client_id"))
    log_event(
        task_id=task_id,
        event_name="task_step_stopped",
        stage=step,
        success=True,
        metadata=event_metadata(step=step, stopped_processes=killed, cancelled_runner=cancelled),
    )
    return {
        "ok": True,
        "task_id": task_id,
        "stopped_step": None if step is None else {"step": step, "label": task_steps.LABELS.get(step, step)},
    }


def _transcript_note_under_way(task_id: str, client_id: Optional[str]) -> bool:
    """Whether a task made from a transcript file holds its transcript while
    it still runs: its first note is being written
    (``transcript_note.summarize_transcript_source`` stores the transcript,
    then waits for the model)."""
    from backend.core import transcript_note

    job = get_job(task_id, client_id=client_id) or {}
    return job.get("source_type") == "transcript_file" and transcript_note.stored_transcript_of(job)


RESTART_RESUME_LIMIT = 2
RESTART_RESUME_COUNT_KEY = "restart_resume_count"
RESTART_LEFT_REASON = "服务重启中断了这个任务：请重新提交，或对仍保留源文件的任务使用重试。"
RESTART_LEFT_SUBTITLE_REASON = "服务重启中断了这个任务，已连续几次：字幕还在，点「接着做」从断处接着做。"


async def resume_task(task_id: str, client_id: Optional[str]) -> dict[str, Any]:
    """Carry a task on from the first step that did not finish (stopped,
    failed, or cut off), in its place in the queue. The steps it already did
    are not done again; a cut whose decision was kept is only rendered again."""
    job = _job(task_id, client_id, "任务不存在")
    steps = (await task_steps.steps_of_off_loop([task_id])).get(task_id, [])
    current = task_activity.activity(job, steps)
    if current.busy:
        raise Refused(f"这个任务{current.label or '还在处理'}，等它停下或做完再接着做。", "busy")
    if JOB_EVENTS.is_running(task_id):
        # A task stopped while it waited in line keeps its place until the
        # task ahead is done (``task_queue.wait_for_queue_turn``).
        raise Refused("这个任务刚停下，还占着排队的位置，等前面那条做完再接着做。", "still_stopping")
    if task_id in debreath_job.running_task_ids() or visual_note_job.is_claimed(task_id):
        raise Refused("上次停下的那一步还在收尾，过几秒再接着做。", "still_stopping")
    if not steps:
        raise Refused("这个任务是在记录步骤之前处理的，没法从中断处接着做；可以重新提交这个文件。", "no_steps")
    start_at = task_activity.resume_point(task_id, steps)
    if start_at is None:
        raise Refused("这个任务的每一步都已经做完了。", "nothing_to_resume")
    update_job_metadata(task_id, {RESTART_RESUME_COUNT_KEY: 0, task_flow.RESTART_RESUMED_KEY: None})
    await _carry_on(job, start_at, route="/jobs/{task_id}/resume")
    log_event(task_id=task_id, event_name="task_resumed", stage=start_at, success=True,
              metadata=event_metadata(trigger="user", resume_from=start_at))
    return {"ok": True, "task_id": task_id,
            "resume_from": {"step": start_at, "label": task_steps.LABELS.get(start_at, start_at)}}


async def _carry_on(job: dict[str, Any], start_at: str, *, route: str) -> None:
    """Queue the task from ``start_at``; refuses when what that step needs is
    gone."""
    from backend.core import link_submission, task_submission, transcript_note

    task_id = str(job.get("task_id") or "")
    client_id = job.get("client_id")
    before_transcript = start_at in task_steps.BEFORE_TRANSCRIPT
    # A task made from subtitles has no recording: it reads them again, or at
    # its note writes it from the transcript it holds, and never enters the
    # transcription pipeline below.
    if transcript_note.subtitle_in_place_of(job) is not None:
        try:
            started = await transcript_note.resume_subtitle_in_place(job, route=route, start_at=start_at)
        except FileNotFoundError as exc:
            raise Refused(str(exc), "source_missing") from exc
    elif link_submission.captions_of(job) is not None:
        started = await link_submission.resume_captions_note(job, route=route, start_at=start_at)
    elif start_at == task_steps.FETCH and link_submission.link_of(job) and task_submission.find_source_file(task_id) is None:
        await task_steps.reopen_from_off_loop(task_id, start_at)
        reopen_job(task_id)
        try:
            started = await link_submission.resume_link_download(job)
        except FileNotFoundError as exc:
            raise Refused(str(exc), "source_missing") from exc
    else:
        try:
            ctx = task_submission.context_for_task(job, need_source=before_transcript or start_at == task_steps.CUT)
        except FileNotFoundError as exc:
            raise Refused(str(exc), "source_missing") from exc
        if before_transcript:
            reopen_job(task_id)
        ctx.event_route = route
        started = await _start_behind_queue(
            task_id=task_id, client_id=client_id, route=route, stage="processing", plan_steps=False,
            chained_worker=lambda previous, done: task_flow._run_serially(previous, done, ctx, start_at),
        )
    if not started:
        if task_stop.requested(task_id) and not JOB_EVENTS.is_running(task_id):
            raise Refused("这个任务已停下。", "stopped")
        raise Refused("这个任务已经在处理了。", "busy")


# ── after a restart ──────────────────────────────────────────────────────────

def stepped_tasks_cut_off() -> list[str]:
    """Tasks a stopped service left with a step not at its end, apart from
    those waiting for the user's agent (``task_flow.resume_agent_cuts``) and
    those exporting an agent's note to Feishu (``task_flow.resume_agent_exports``):
    each of those has one recovery of its own."""
    return [
        task_id for task_id in task_steps.interrupted()
        if not task_flow.agent_cut_goes_on(get_job(task_id))
        and not task_flow.agent_export_goes_on(get_job(task_id))
    ]


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


async def resume_after_restart(task_ids: list[str]) -> int:
    """Carry each task a restart cut off on in place, from the step it was on
    (decision 6.42). A task restarts have cut off mid-step more than
    ``RESTART_RESUME_LIMIT`` times in a row is left for the user, as before:
    it may be what brings the service down. Returns how many were queued."""
    resumed = 0
    jobs = [job for job in (get_job(task_id) for task_id in task_ids) if job]
    for job in sorted(jobs, key=lambda each: str(each.get("created_at") or "")):
        task_id = str(job.get("task_id"))
        status = str(job.get("status") or "")
        if status == "cancelled" and job.get("error_reason") != "worker_cancelled":
            # The user stopped or cancelled it while the service was stopping:
            # its steps were left open then (``task_steps`` writes nothing
            # while the service stops), so they are closed as stopped now and
            # the task stays as the user left it. Only a task the stopping
            # service cancelled (``run_worker_with_terminal_state`` writes
            # worker_cancelled) was cut off by the restart.
            task_steps.close_open(task_id, stopped=True)
            continue
        steps = task_steps.steps_of([task_id]).get(task_id, [])
        named = task_steps.statuses(steps)
        was_running = task_steps.RUNNING in named.values()
        metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
        count = int(metadata.get(RESTART_RESUME_COUNT_KEY) or 0) + (1 if was_running else 0)
        start_at = next((name for name in task_steps.ORDER if named.get(name) in task_steps.OPEN), None)
        reason = None
        # What the page says when the task is left for the user: the refusal
        # itself when it names what is gone (the subtitle file, decision 6.82,
        # where 重试 does nothing), a subtitle task's own at the restart
        # limit, else the restart's general sentence.
        told = RESTART_LEFT_REASON
        if start_at is None:
            continue
        if count > RESTART_RESUME_LIMIT:
            reason = "restart_limit"
            told = _restart_limit_told(job)
        else:
            update_job_metadata(task_id, {
                RESTART_RESUME_COUNT_KEY: count,
                task_flow.RESTART_RESUMED_KEY: {"step": start_at, "at": _now()},
            })
            try:
                await _carry_on(job, start_at, route="/startup/resume")
            except Refused as exc:
                if exc.code in {"busy", "stopped"}:
                    continue  # another runner or the user took over
                reason = exc.message
                if exc.code == "source_missing":
                    told = f"服务重启中断了这个任务。{exc.message}"
            except Exception as exc:  # noqa: BLE001 - left for the user, not lost
                logger.exception("could not carry %s on after the restart", task_id)
                reason = f"{type(exc).__name__}: {exc}"
        _log_restart(job, start_at, count=count, left_because=reason)
        if reason is None:
            resumed += 1
            continue
        update_job_metadata(task_id, {task_flow.RESTART_RESUMED_KEY: None})
        task_steps.close_open(task_id, error=task_steps.RESTART_ERROR)
        # Told on the page, as a restart-interrupted task always was; a
        # cancelled one here is one the stopping service cancelled (above).
        if status in {"queued", "running", "cancelled"}:
            if status == "cancelled":
                reopen_job(task_id)  # the one write that turns a cancelled task back
            upsert_job(
                task_id=task_id, status="failed", client_id=job.get("client_id"), stage="recovery", progress=0,
                error_reason=told,
                metadata={RESTART_INTERRUPTION_KEY: {
                    "interrupted_at": _now(), "started": was_running, "stage": job.get("stage"),
                    "progress": job.get("progress"),
                }, "queue_wait": None},
            )
    return resumed


def _restart_limit_told(job: dict[str, Any]) -> str:
    """What the page says when restarts kept cutting a task off. A task made
    from subtitles cannot use 重试 (decision 6.82): with its subtitles still
    there it is pointed to 接着做."""
    from backend.core import link_submission, transcript_note

    source = transcript_note.subtitle_in_place_of(job)
    if source is not None and not source.is_file():
        return f"服务重启中断了这个任务。这个任务的字幕文件已不在原来的位置：{source}；请重新提交这个字幕文件。"
    if source is not None or link_submission.captions_of(job) is not None:
        return RESTART_LEFT_SUBTITLE_REASON
    return RESTART_LEFT_REASON


def _log_restart(job: dict[str, Any], start_at: str | None, *, count: int, left_because: str | None) -> None:
    log_event(
        task_id=str(job.get("task_id") or ""),
        event_name="task_interrupted_by_restart",
        source_type=str(job.get("source_type") or "") or None,
        stage=start_at,
        success=left_because is None,
        error_reason=left_because,
        metadata=event_metadata(
            outcome="resumed" if left_because is None else "left_for_user",
            resumed_from_step=start_at,
            restart_count=count,
            # Carried on in place: the same task, not a new one.
            resumed_as=str(job.get("task_id") or "") if left_because is None else None,
        ),
    )


__all__ = [
    "Refused", "answer_cut_decisions", "cancel_task", "choose_cut_reminders", "cut_reminders", "cut_report",
    "delete_task", "flip_cut_decision", "mark_chat_use",
    "pin_task", "resume_after_restart", "resume_task", "stepped_tasks_cut_off", "stop_step", "undo_cut_change",
]
