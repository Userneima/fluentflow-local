"""Local-edition task-detail policy and entry points."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from backend.core import job_store, model_usage, task_steps
from backend.core.event_logger import list_task_events
from backend.core.local_decision_log import build_decision_log as build_local_decision_log
from backend.core.local_error_diagnostics import diagnose_error
from backend.core.note_diagnosis import build_note_generation_diagnosis
from backend.core.storage_paths import find_source_file, in_place_source_path
from backend.core.task_detail_core import (
    STAGE_TO_STEP,
    STEP_ORDER,
    build_task_detail as build_task_detail_core,
    build_task_snapshot as build_task_snapshot_core,
)

# Which timeline step each pipeline event closes, for a task from before steps
# were recorded (``task_steps``): its event log is its record of what actually
# happened, so the detail page reads it instead of inferring every step from
# the job's final state.
EVENT_TO_STEP = {
    "video_source_downloaded": "source_fetch",
    "source_imported": "source_fetch",
    "audio_extracted": "audio_prepare",
    "stt_completed": "transcription",
    "transcript_ready": "subtitle_prepare",
    "summary_completed": "note_generation",
    "summary_regenerated": "note_generation",
    "agent_note_regenerated": "note_generation",
    "summary_failed": "note_generation",
    "task_completed": "result_save",
    "lark_export_completed": "feishu_export",
    "agent_export_completed": "feishu_export",
}
_RECORDED_STEP_PREFIX = "event:"


def _started_at(created_at: Any, duration: Any) -> str | None:
    try:
        seconds = float(duration)
        finished = datetime.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return (finished - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def recorded_steps_from_events(task_id: str, events: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Timeline steps the event log records for this task, latest event per step.

    Shaped like job_steps rows so the shared timeline builder marks them
    ``source: "recorded"``. A ``task_failed`` event fails the step its stage
    belongs to; steps with no event stay inferred.
    """
    events = list_task_events(task_id) if events is None else events
    steps: dict[str, dict[str, Any]] = {}
    for event in events:
        name = _text(event.get("event_name"))
        step_id = EVENT_TO_STEP.get(name)
        failed = event.get("success") == 0 or name.endswith("_failed")
        if name == "task_failed":
            step_id = STAGE_TO_STEP.get(_text(event.get("stage")))
        if not step_id:
            continue
        steps[step_id] = {
            "task_id": task_id,
            "step_type": _RECORDED_STEP_PREFIX + step_id,
            "status": "failed" if failed else "completed",
            "started_at": _started_at(event.get("created_at"), event.get("duration_seconds")),
            "finished_at": event.get("created_at"),
            "error_reason": _text(event.get("error_reason")) or None if failed else None,
            "recorded_by": "event_log",
            "event_name": name,
        }
    return sorted(steps.values(), key=lambda step: STEP_ORDER.get(step["step_type"][len(_RECORDED_STEP_PREFIX):], 0))


def _text(value: Any) -> str:
    return str(value or "").strip()


def _queue_options(metadata: dict[str, Any]) -> dict[str, Any]:
    value = metadata.get("queue_options")
    return value if isinstance(value, dict) else {}


def _source_type(job: dict[str, Any], result: dict[str, Any]) -> str:
    value = _text(job.get("source_type") or result.get("source"))
    return value or "unknown"


class LocalTaskDetailPolicy:
    @staticmethod
    def note_generation_diagnosis(
        job: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        return build_note_generation_diagnosis(
            job,
            result,
            diagnose_error=diagnose_error,
        )

    @staticmethod
    def diagnose_error(error: Any) -> dict[str, Any]:
        return diagnose_error(error)

    @staticmethod
    def build_decision_log(
        result: dict[str, Any],
        *,
        job: dict[str, Any],
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        return build_local_decision_log(result, job=job, metadata=metadata)

    @staticmethod
    def stt_route(result: dict[str, Any], metadata: dict[str, Any]) -> str:
        provider = _text(
            result.get("stt_provider") or _queue_options(metadata).get("stt_provider")
        )
        model = _text(result.get("stt_model") or _queue_options(metadata).get("stt_model"))
        if provider == "local":
            return "本地 · faster-whisper" + (f" / {model}" if model else "")
        if provider:
            return f"转写引擎：{provider}" + (f" / {model}" if model else "")
        return ""

    @staticmethod
    def route_snapshot(
        job: dict[str, Any],
        result: dict[str, Any],
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        queue_options = _queue_options(metadata)
        processing_plan = (
            result.get("processing_plan")
            if isinstance(result.get("processing_plan"), dict)
            else {}
        )
        execution = (
            processing_plan.get("execution")
            if isinstance(processing_plan.get("execution"), dict)
            else {}
        )
        provider = _text(
            result.get("stt_provider")
            or metadata.get("stt_provider")
            or queue_options.get("stt_provider")
        )
        model = _text(
            result.get("stt_model")
            or metadata.get("stt_model")
            or queue_options.get("stt_model")
        )
        source_type = _source_type(job, result)
        transcription = ""
        if source_type == "transcript_file":
            transcription = "transcript_file"
        elif provider == "local":
            transcription = "local"
        elif provider:
            transcription = provider
        else:
            transcription = _text(execution.get("scope")) or "local"
        route = {
            "transcription": transcription,
            "stt_provider": provider or None,
            "stt_model": model or None,
            "execution_scope": _text(execution.get("scope")) or None,
            "transcription_tool": _text(execution.get("transcription_tool")) or None,
        }
        return {key: value for key, value in route.items() if value not in (None, "")}

    @staticmethod
    def next_action_for_failure(
        job: dict[str, Any],
        failed_step: dict[str, Any] | None,
    ) -> str:
        error_text = _text(
            job.get("error_reason") or (failed_step or {}).get("error_reason")
        ).lower()
        if any(token in error_text for token in ("lark", "feishu", "飞书")):
            return "检查本机飞书应用或 lark-cli 连接后重试导出。"
        if any(token in error_text for token in ("not found", "404", "归属")):
            return "刷新本机任务列表；如果仍找不到，请重新提交。"
        if job.get("source_type") == "video_link":
            return "重新粘贴链接再试；如果仍失败，改用本机上的视频文件。"
        return "在本机重新提交任务；如果连续失败，请查看本机日志。"

    @staticmethod
    def is_source_retryable(job: dict[str, Any]) -> bool:
        # Local retry re-runs via /jobs/{id}/retry from FluentFlow's stored copy
        # or, for a task submitted by path, from the user's file where it sits;
        # offer it whenever the route would find one of them.
        if _text(job.get("status")) != "failed":
            return False
        if find_source_file(_text(job.get("task_id"))) is not None:
            return True
        if in_place_source_path(job) is not None:
            return True
        # A link task cut off while downloading fetches the link again
        # (10-18 review, item 16: it was told its file was gone).
        from backend.core.video_source import link_of_task

        return bool(link_of_task(job))

    @staticmethod
    def additional_stage_step(_stage: str) -> str | None:
        return None

    @staticmethod
    def additional_recorded_step(step_type: str) -> str | None:
        if step_type.startswith(_RECORDED_STEP_PREFIX):
            step_id = step_type[len(_RECORDED_STEP_PREFIX):]
            return step_id if step_id in STEP_ORDER else None
        return None


POLICY = LocalTaskDetailPolicy()


def build_task_snapshot(
    job: dict[str, Any],
    *,
    job_steps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return build_task_snapshot_core(job, policy=POLICY, job_steps=job_steps)


# How a recorded step's status reads on the timeline.
_TIMELINE_STATUS = {
    task_steps.PENDING: "pending",
    task_steps.RUNNING: "running",
    task_steps.DONE: "completed",
    task_steps.FAILED: "failed",
    task_steps.SKIPPED: "skipped",
    task_steps.STOPPED: "stopped",
}


def timeline_from_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The task's timeline, one entry per recorded step (``task_steps``), in
    their order: what ran, when, and how it ended."""
    timeline = []
    for name in task_steps.ORDER:
        step = next((each for each in steps if _text(each.get("step_type")) == job_store.TASK_STEP_PREFIX + name), None)
        if step is None:
            continue
        entry = {
            "id": name,
            "title": task_steps.LABELS[name],
            "status": _TIMELINE_STATUS.get(_text(step.get("status")), "pending"),
            "source": "recorded",
            "started_at": step.get("started_at"),
            "finished_at": step.get("finished_at"),
            "error_reason": _text(step.get("error_reason")) or None,
        }
        timeline.append({key: value for key, value in entry.items() if value is not None and value != ""})
    return timeline


def build_task_detail(
    job: dict[str, Any],
    *,
    job_steps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The detail page's data. A task that records its steps gets its timeline
    from them; one from before steps were recorded, from its event log."""
    task_id = _text(job.get("task_id"))
    recorded = task_steps.steps_of([task_id]).get(task_id, []) if task_id else []
    if not job_steps:
        job_steps = recorded_steps_from_events(task_id)
    detail = build_task_detail_core(job, policy=POLICY, job_steps=job_steps)
    if recorded:
        detail["timeline"] = timeline_from_steps(recorded)
        detail["recorded_steps"] = recorded
        detail["data_quality"] = {**detail.get("data_quality", {}), "has_recorded_steps": True,
                                  "timeline_sources": ["recorded"]}
    if task_id:
        # Each step's model calls, tokens and money (``model_usage``).
        detail["model_usage"] = model_usage.for_task(task_id)
    return detail


# ── the restart-interruption notice ─────────────────────────────────────────

def interrupted_task(job: dict[str, Any]) -> dict[str, Any]:
    """One task a service restart cut off, as the notice lists it: what it was,
    whether it was running, whether it can be retried, and where to find the
    recording or link when it cannot (``job_store.RESTART_INTERRUPTION_KEY``)."""
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    interruption = metadata.get(job_store.RESTART_INTERRUPTION_KEY)
    interruption = interruption if isinstance(interruption, dict) else {}
    video_source = metadata.get("video_source") if isinstance(metadata.get("video_source"), dict) else {}
    folder_intake = metadata.get("folder_intake") if isinstance(metadata.get("folder_intake"), dict) else {}
    retryable = POLICY.is_source_retryable(job)
    filename = _text(job.get("source_filename"))
    return {
        "task_id": job.get("task_id"),
        "title": _text(
            metadata.get("display_title")
            or video_source.get("display_title")
            or metadata.get("raw_title")
            or filename
        ) or _text(job.get("task_id")),
        "filename": filename or None,
        "source_type": job.get("source_type"),
        "started": bool(interruption.get("started")),
        "interrupted_at": interruption.get("interrupted_at"),
        "retryable": retryable,
        # Where the recording was, for the ones that cannot be re-run: the user
        # has to find it again (or paste the link again) to resubmit.
        "original_path": None if retryable else (_text(folder_intake.get("original_path")) or None),
        "source_link": None if retryable else (
            _text(video_source.get("source_url") or metadata.get("video_source_input_preview")) or None
        ),
    }


def interrupted_tasks(client_id: str | None = None) -> list[dict[str, Any]]:
    """Tasks the last service restart cut off that nobody has acknowledged, the
    notice's own order (oldest first)."""
    return [
        interrupted_task(job)
        for job in job_store.list_unacknowledged_restart_interruptions(client_id=client_id)
    ]
