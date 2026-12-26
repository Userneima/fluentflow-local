"""The media job pipeline.

Holds MediaJobContext, the _stream_media_job pipeline generator, execute_media_job,
and the transcript-correction / source-language helpers. Every entry (an
upload, a recording by path, a retry, a link) builds its context through
``task_submission._local_media_job_context``.

Blocks lifted out of the generator live in media_job_outcome (the cancelled and
failed endings) and media_job_stages (Lark export, speaker labelling, transcript
cleanup). Neither imports back into this module.
"""

from __future__ import annotations

from typing import Any, AsyncGenerator, Callable
import os
from dataclasses import asdict, dataclass
from pathlib import Path
import asyncio
import threading
import json
import shutil
import subprocess
import time
import logging
import re


from backend.core.audio_handler import (
    CompressedMp3InBackground,
    extract_stt_wav,
    require_audible_audio,
)
from backend.core.ai_summarizer import (
    generate_bilingual_segments_zh,
    plan_visual_evidence_requests,
    select_visual_evidence_frames,
    summarize_transcript_with_metadata,
    visual_requests_to_frame_segments,
)
from backend.core.local_error_diagnostics import NO_SPEECH, diagnose_error
from backend.core.media_probe import media_duration_seconds
from backend.core.runtime_env import truthy
from backend.core.ai_client import _chat, _get_client, _normalize_model, _normalize_provider, _provider_api_key
from backend.core import correction_notes, glossary_correction, model_usage, screen_text_transcript, short_recording, subtitle_correction, task_intelligence, task_stop, text_providers
from backend.core.claude_text import claude_chat, subscription_first
from backend.core.media_job_stages import (
    clean_transcript,
    export_note_to_lark,
    label_speakers,
)
from backend.core.media_job_outcome import (
    TerminalReport,
    _log_task_completed,
    _text_len,
    report_cancelled,
    report_failed,
)
from backend.core.media_preflight import SILENCE_GUARD_ENV, media_guard_enabled
from backend.core.media_intake import path_size_mb
from backend.core.event_context import (
    event_metadata,
    runtime_context_metadata,
)
from backend.core.event_logger import log_event
from backend.core.job_event_hub import JobEventHub, _sse, event_from_sse_chunk
from backend.core import note_versions
from backend.core.job_lifecycle import (
    result_for_summary_failure,
    result_for_summary_success,
    result_for_transcript_only,
)
from backend.core.job_store import get_job, progress_message_metadata, update_job_metadata, upsert_job
from backend.core.task_watch import TaskWatch
from backend.core.result_artifacts import (
    DEBREATH_MEDIA_KIND,
    TRANSCRIPT_MEDIA_CUT,
    TRANSCRIPT_MEDIA_SOURCE,
    _attach_enhanced_playback_audio_artifact,
    _attach_playback_audio_artifact,
    _attach_result_artifacts,
    _write_file_artifact,
)
from backend.core.speaker_diarization import build_speaker_annotated_transcript
from backend.core.voice_enhance import enhance_voice, measure_presence, stt_audio_source
from backend.core.stt_process import drain_queue, start_transcription_process, terminate_process
from backend.core.storage_paths import _artifact_storage_dir
from backend.core.visual_evidence import (
    build_visual_evidence_from_note_images,
    build_visual_key_moments,
    inject_visual_evidence_references,
    rewrite_note_image_references,
)


logger = logging.getLogger(__name__)



def _system_load() -> tuple[float, float, float] | None:
    """Host load over 1, 5 and 15 minutes, when the OS reports it."""
    try:
        return os.getloadavg()
    except (AttributeError, OSError):
        return None


def _model_used(source: Any) -> str | None:
    """``mlx-community/whisper-large-v3-turbo`` -> ``large-v3-turbo``; a local
    model folder (``.../models/large-v3``, with backslashes on Windows) -> its name."""
    name = re.split(r"[\\/]", str(source or "").rstrip("/\\"))[-1]
    for prefix in ("whisper-", "faster-whisper-"):
        if name.startswith(prefix):
            name = name[len(prefix):]
    return name or None

def _stt_realtime_factor(
    stt_elapsed_seconds: float | None,
    duration_seconds: float | None,
) -> float | None:
    if not stt_elapsed_seconds or not duration_seconds or duration_seconds <= 0:
        return None
    return max(round(stt_elapsed_seconds / duration_seconds, 4), 0.0001)


def require_speech(transcript_text: Any, segments: Any) -> None:
    """Fail a transcription that heard no one (a screen recording that took
    no system sound, a muted microphone): nothing after it has anything to
    work on, so the task fails here and says why, and ``task_flow`` skips the
    rest."""
    if not screen_text_transcript.has_speech(transcript_text, segments):
        raise RuntimeError(NO_SPEECH)


def _transcribed_total(duration_estimate_sec: float | None, transcription: Any) -> float | None:
    """How much of the recording a finished transcription covered: all of it."""
    total = duration_estimate_sec or getattr(transcription, "duration", None)
    try:
        return round(float(total), 1) if total else None
    except (TypeError, ValueError):
        return None


# Where the job's percentage stands while the media is prepared: from 2% to
# here, then the audio stage takes over. Cutting a long screen recording can take
# as long as transcribing it, so it gets a real share instead of one number.
PREPARE_PROGRESS_END = 18
_PREPARE_WRITE_SECONDS = 2.0


class _PrepareProgressWriter:
    """Write the preparing step's progress onto the job, at most every two
    seconds (the render reports from several ffmpeg processes at once).

    While the cut video renders behind the transcription (``background``), the
    job's stage and percentage belong to transcription; the render's progress
    then goes into ``video_render_*`` metadata only. If the pipeline ends up
    waiting for it (stage ``render_video``), it is that stage's line again.
    """

    def __init__(self, task_id: str) -> None:
        self.task_id = task_id
        self.background = False
        self.waiting = False
        self._lock = threading.Lock()
        self._last = {"at": 0.0, "label": None}

    def __call__(self, label: str, fraction: float | None) -> None:
        now = time.monotonic()
        with self._lock:
            if label == self._last["label"] and now - self._last["at"] < _PREPARE_WRITE_SECONDS and fraction != 1.0:
                return
            self._last.update(at=now, label=label)
        message = label if fraction is None else f"{label} {round(fraction * 100)}%"
        rounded = None if fraction is None else round(fraction, 4)
        if self.waiting:
            upsert_job(task_id=self.task_id, status="running", stage=RENDER_VIDEO_STAGE,
                       metadata={**progress_message_metadata(message, RENDER_VIDEO_STAGE),
                                 "video_render_fraction": rounded})
            return
        if self.background:
            upsert_job(task_id=self.task_id, status="running",
                       metadata={"video_render_step": label, "video_render_fraction": rounded})
            return
        progress = 2 if fraction is None else round(2 + fraction * (PREPARE_PROGRESS_END - 2), 1)
        upsert_job(
            task_id=self.task_id,
            status="running",
            stage="prepare_media",
            progress=progress,
            metadata={
                **progress_message_metadata(message, "prepare_media"),
                "prepare_step": label,
                "prepare_fraction": rounded,
            },
        )


def _prepare_progress_writer(task_id: str) -> _PrepareProgressWriter:
    return _PrepareProgressWriter(task_id)


# The stage a task shows when transcription has finished before the cut video it
# renders alongside: what is left is that render.
RENDER_VIDEO_STAGE = "render_video"


def _summary_result_metadata(summary_result: Any) -> dict[str, Any]:
    return {
        "resolved_note_mode": getattr(summary_result, "resolved_mode", None),
        "note_mode_chunk_count": getattr(summary_result, "chunk_count", None),
        "note_mode_transcript_length": getattr(summary_result, "transcript_length", None),
        "coverage_checked": getattr(summary_result, "coverage_checked", None),
        "coverage_revision_used": getattr(summary_result, "coverage_revision_used", None),
        "note_mode_segment_count": getattr(summary_result, "segment_count", None),
        "note_mode_evidence_count": getattr(summary_result, "evidence_count", None),
        "note_mode_chapter_count": getattr(summary_result, "chapter_count", None),
        "note_mode_important_evidence_count": getattr(summary_result, "important_evidence_count", None),
        "note_mode_covered_important_evidence_count": getattr(summary_result, "covered_important_evidence_count", None),
        "note_mode_coverage_missing_count": getattr(summary_result, "coverage_missing_count", None),
        "deadline_hit": bool(getattr(summary_result, "deadline_hit", False)),
    }


def _cleanup_payload(cleanup_result: Any) -> dict[str, Any]:
    return {
        "applied_count": cleanup_result.applied_count,
        "removed_segment_count": cleanup_result.removed_segment_count,
        "raw_length": cleanup_result.raw_length,
        "cleaned_length": cleanup_result.cleaned_length,
        "issues": [asdict(item) for item in cleanup_result.issues[:20]],
        "issue_count": len(cleanup_result.issues),
    }


# Probed through media_probe. Kept as a module-level name here because tests
# monkeypatch it on this module.
_media_duration_seconds = media_duration_seconds


def _duration_limit_error(
    duration_seconds: float,
    filename: str | None,
    limit_seconds: float | None,
) -> str | None:
    if not limit_seconds or limit_seconds <= 0 or duration_seconds <= limit_seconds:
        return None
    name = f"「{filename}」" if filename else "当前媒体"
    return f"{name}时长过长：约 {duration_seconds / 60:.1f} 分钟，当前限制为 {limit_seconds / 60:.1f} 分钟。"


def _stale_job_seconds() -> float:
    try:
        return max(float(os.environ.get("FLUENTFLOW_STALE_JOB_SECONDS", "7200")), 60.0)
    except ValueError:
        return 7200.0


class _SttWatch:
    """Stops a transcription that has gone quiet, never one that is just long.

    The limit counts from the last word the worker sent (progress, a status, a
    result), not from the start. Measured from the start it was a cap on
    recording length in disguise: a hosted-era setting that killed a local
    transcription at two hours however steadily it was moving, and threw the
    finished part away with it.
    """

    def __init__(self, limit_seconds: float, now: float) -> None:
        self.limit_seconds = limit_seconds
        self.last_heard = now

    def heard(self, now: float) -> None:
        self.last_heard = now

    def stalled(self, now: float) -> bool:
        return now - self.last_heard > self.limit_seconds


def _normalized_source_language(value: str | None) -> str | None:
    text = (value or "").strip().lower()
    if not text:
        return None
    if text.startswith("en") or text in {"english"}:
        return "en"
    if text.startswith("zh") or text in {"chinese", "mandarin"}:
        return "zh"
    return text.split("-", 1)[0]


def _is_english_source(value: str | None) -> bool:
    return _normalized_source_language(value) == "en"


def _translation_ai_kwargs(ai_kwargs: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in ai_kwargs.items()
        if key in {"api_key", "model", "provider"}
    }


def _translation_writer(
    translation_kwargs: dict[str, Any], secret_resolver: Any,
) -> tuple[Any, str]:
    """Who translates an English recording's subtitles: the Claude
    subscription when this machine opted into it (already paid for), else the
    chosen text model when it has a key, otherwise Claude through the note's
    channel.

    Someone whose notes are written by Claude often has no DeepSeek key, and
    every English recording they processed came back without Chinese subtitles.
    With neither, the text model is kept so the error names the key to add.
    """
    subscribed = subscription_first(_key_chat(translation_kwargs))
    if subscribed is not None:
        return subscribed
    provider = str(translation_kwargs.get("provider") or "")
    try:
        _provider_api_key(_normalize_provider(provider or None), translation_kwargs.get("api_key"))
        return None, provider or "text_model"
    except ValueError:
        pass
    anthropic_key = secret_resolver(None, "anthropic_api_key") if secret_resolver else None
    found = claude_chat(anthropic_key)
    if found is None:
        return None, provider or "text_model"
    return found


def _key_chat(kwargs: dict[str, Any]) -> Any:
    """A ``(system, user) -> text`` call on the configured text model, or
    ``None`` without a key for it."""
    try:
        provider = _normalize_provider(kwargs.get("provider") or None)
        client = _get_client(provider=provider, api_key=kwargs.get("api_key"))
    except Exception:  # noqa: BLE001 - no key is an answer, not an error
        return None
    model = _normalize_model(provider, kwargs.get("model"))
    return lambda system, user: _chat(client, model, system, user, temperature=0.1)


def _subtitle_chat(ai_kwargs: dict[str, Any], secret_resolver: Any) -> tuple[Any, str | None]:
    """The writer that reads the transcript for misheard words, picked as the
    subtitle translation picks it; ``(None, None)`` when there is none."""
    kwargs = _translation_ai_kwargs(ai_kwargs)
    try:
        writer, channel = _translation_writer(kwargs, secret_resolver)
    except Exception:  # noqa: BLE001 - no model means the step is skipped
        return None, None
    if writer is not None:
        return writer, channel
    keyed = _key_chat(kwargs)
    return (keyed, channel) if keyed is not None else (None, None)


async def _run_subtitle_correction_stage(
    ctx: "MediaJobContext", *, video: Path, segments: list[dict[str, Any]], ai_kwargs: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Correct misheard words from the subtitles burned into the picture.

    Returns the segments to carry on with and the fields for the result. Never
    fails the task: without text recognition, a picture, subtitles or a model
    the transcript goes on as it was."""
    if not subtitle_correction.enabled():
        return segments, {}
    chat, channel = _subtitle_chat(ai_kwargs or {}, ctx.secret_resolver) if ai_kwargs is not None else (None, None)
    # The step runs in a worker thread, which a cancelled task does not stop
    # by itself: without this it went on decoding the whole video and calling
    # the model after the task was cancelled (review, 2026-10-25).
    # Stopped with the task too (the user's 停下, the service stopping), not
    # only when this coroutine is cancelled: it used to run every batch to the
    # end first (165 seconds, 2026-10-26).
    stop = task_stop.either(ctx.task_id_value, threading.Event())
    try:
        outcome = await ctx.loop.run_in_executor(
            None, model_usage.carry(lambda: subtitle_correction.correct_from_subtitles(video, segments, chat, stop=stop)),
        )
    except asyncio.CancelledError:
        stop.set()
        raise
    if outcome.status == "cancelled":
        # The task was stopped under it: the transcript is not stored as if
        # corrected, the run ends here as a cancelled one.
        raise asyncio.CancelledError()
    log_event(
        task_id=ctx.task_id_value,
        event_name="subtitle_correction_completed" if outcome.status != "failed" else "subtitle_correction_failed",
        source_type=ctx.source_type,
        source_filename=ctx.source_filename,
        stage="subtitle_correction",
        duration_seconds=round(outcome.seconds, 3),
        success=outcome.status != "failed",
        error_reason=outcome.reason if outcome.status == "failed" else None,
        metadata=event_metadata(route=ctx.event_route, **outcome.meta(channel)),
    )
    fields: dict[str, Any] = {"subtitle_correction": outcome.meta(channel)}
    if outcome.corrections:
        fields["subtitle_corrections"] = outcome.corrections
    return outcome.segments, fields


async def _run_glossary_correction_stage(
    ctx: "MediaJobContext", *, segments: list[dict[str, Any]], ai_kwargs: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Correct misheard words from the series' word list and the context.

    Returns the segments to carry on with and the fields for the result,
    which always record the sentences of the transcript as HourNote wrote
    them, so a later run of this step can tell the ones the user edits. Never
    fails the task: without a model the transcript goes on as it was."""
    if not glossary_correction.enabled():
        return segments, {glossary_correction.FINGERPRINTS: glossary_correction.fingerprints(segments)}
    chat, channel = _subtitle_chat(ai_kwargs or {}, ctx.secret_resolver) if ai_kwargs is not None else (None, None)
    try:
        glossary = correction_notes.for_task(ctx.task_id_value, ctx.client_id)
    except Exception:  # noqa: BLE001 - no word list is an answer, not an error
        glossary = ""
    # Stopped with the task too (the user's 停下, the service stopping), not
    # only when this coroutine is cancelled: it used to run every batch to the
    # end first (165 seconds, 2026-10-26).
    stop = task_stop.either(ctx.task_id_value, threading.Event())
    try:
        outcome = await ctx.loop.run_in_executor(
            None, model_usage.carry(lambda: glossary_correction.correct(segments, glossary, chat, stop=stop)),
        )
    except asyncio.CancelledError:
        stop.set()
        raise
    if outcome.status == "cancelled":
        # The task was stopped under it: the transcript is not stored as if
        # corrected, the run ends here as a cancelled one.
        raise asyncio.CancelledError()
    log_event(
        task_id=ctx.task_id_value,
        event_name="glossary_correction_completed" if outcome.status != "failed" else "glossary_correction_failed",
        source_type=ctx.source_type,
        source_filename=ctx.source_filename,
        stage="glossary_correction",
        duration_seconds=round(outcome.seconds, 3),
        success=outcome.status != "failed",
        error_reason=outcome.reason if outcome.status == "failed" else None,
        metadata=event_metadata(route=ctx.event_route, **outcome.meta(channel)),
    )
    fields: dict[str, Any] = {
        glossary_correction.META: outcome.meta(channel),
        glossary_correction.FINGERPRINTS: glossary_correction.fingerprints(outcome.segments),
    }
    if outcome.corrections:
        fields[glossary_correction.FIELD] = outcome.corrections
    return outcome.segments, fields


@dataclass
class MediaJobContext:
    """All state the media processing pipeline needs, decoupled from FastAPI Request."""

    task_id_value: str
    client_id: Any
    source_type: str
    source_filename: str
    raw_title_value: str
    display_title_value: str
    suffix: str
    td: str
    in_path: Any
    content: bytes
    source_fingerprint: Any
    source_file_size_mb: float | None
    max_upload_mb: Any
    duration_preflight_sec: float | None
    task_started_at: float
    loop: Any
    model_size: str
    speed_profile: str
    language: str
    stt_provider_value: str
    diarization_requested: bool
    do_lark: bool
    summary_disabled: bool
    generate_visuals: bool
    source_last_modified_ms: Any
    export_to_lark: Any
    lark_export_route: Any
    lark_via_cli: Any
    folder_token: Any
    deepseek_api_key: Any
    openai_api_key: Any
    qwen_api_key: Any
    ai_provider: Any
    ai_model: Any
    note_mode: Any
    skip_summary: Any
    system_prompt: Any
    prompt_preset: Any
    prompt_preset_label: Any
    title: Any
    lark_app_id: Any
    lark_app_secret: Any
    duration_limit_seconds: float | None
    # Whether to correct the muffled far-field profile: measure the consonant
    # band, write a clearer take, and transcribe from it. Off unless asked,
    # because most material does not need it and the correction damages an
    # already-mixed soundtrack. Off also means the recognizer reads the plain
    # audio, so an upload nobody asked about behaves exactly as it did before.
    voice_enhance_requested: bool = False
    # Agent submissions do not spend background model calls for understanding.
    agent_intelligence: bool = False
    # AI credential policy: the caller's strict provider-to-key matcher.
    ai_kwargs_builder: Any = None
    # Event hub the worker publishes to, shared with live progress and
    # cancellation. Required: execute_media_job refuses to run without it.
    job_events: Any = None
    finalize_result_storage: Any = None
    auto_lark_exporter: Any = None
    enforce_history_retention: Any = None
    secret_resolver: Any = None
    keyframe_extractor: Any = None
    friendly_error: Any = None
    stt_provider_labeler: Any = None
    # Optional: give the pipeline a different file to work from than the one that
    # was uploaded. Called once, before audio extraction, with (task_id, path);
    # returns an object carrying `path`, `state` and `artifacts`, or None to leave
    # the recording alone. The local edition injects breath-gap removal here so
    # the transcript is made from the shortened audio and therefore carries that
    # file's timestamps from the start — nothing downstream has to remap anything.
    # No composition root that passes nothing behaves differently in any way.
    media_preprocessor: Any = None
    # Why the pipeline's own note stage is off: the user asked for a transcript
    # only, or the note will be written from the frames after the transcript.
    note_deferred_to_visual_note: bool = False
    # Set when the frame note was wanted but Claude could not be reached at
    # submission, so the text model writes the note instead. The reason is shown
    # with that note, with a warning that it is written from the transcript only.
    note_fallback_reason: str | None = None
    # The entry that started this job, written on every event it logs. Without
    # it every upload, batch, folder, retry and link read as "/process".
    event_route: str = "/process"
    # Resuming a task cut off after its transcription (``task_flow``): what the
    # transcription produced, so only the corrections run again. ``on_transcribed``
    # gets that record the moment it exists, ``save_checkpoint`` each time a
    # correction adds to it.
    transcribe_checkpoint: Any = None
    on_transcribed: Any = None
    save_checkpoint: Any = None
    # Called as the pipeline starts writing its own note (``task_flow``: the
    # note step opens, so the answers it gets are kept for carrying it on).
    on_note_started: Any = None


def _declared_generated(result: dict[str, Any]) -> dict[str, Any]:
    """The finished result with its note declared as generated. Declared here,
    at the end: the note is rewritten after ``result_for_summary_success``
    (its screenshots and the frames left out), and a declaration only holds
    for the note it was made on."""
    if str(result.get("summary_markdown") or "").strip():
        note_versions.declare(result, note_versions.GENERATED)
    return result


def _finalize_result_storage(ctx: MediaJobContext, result: dict[str, Any]) -> dict[str, Any]:
    if not ctx.finalize_result_storage:
        return result
    job = get_job(ctx.task_id_value)
    metadata = job.get("metadata") if isinstance(job, dict) else None
    return ctx.finalize_result_storage(ctx.task_id_value, result, metadata)

def _enforce_history_retention(ctx: MediaJobContext) -> None:
    if ctx.enforce_history_retention: ctx.enforce_history_retention(ctx.client_id)



# ── resuming after the transcription ─────────────────────────────────────────
#
# The transcription is the long, local part of a task; the corrections after it
# call models. A task cut off between the two (a restart, the user stopping it)
# carries on from what the transcription produced, kept here as plain data.

def _transcribed_checkpoint(ctx: "MediaJobContext", *, base_result: dict[str, Any], tr: Any,
                            cleanup_payload: dict[str, Any], **values: Any) -> dict[str, Any]:
    playback = values.pop("playback_audio_path")
    enhanced = values.pop("enhanced_playback_audio_path")
    in_path = values.pop("in_path")
    return {
        "base_result": dict(base_result),
        "tr": {
            "text": getattr(tr, "text", ""),
            "language": getattr(tr, "language", None),
            "language_probability": getattr(tr, "language_probability", None),
            "engine": getattr(tr, "engine", None),
            "model_name": getattr(tr, "model_name", None),
            "vad_filter": getattr(tr, "vad_filter", None),
        },
        "cleanup_payload": cleanup_payload,
        "cleaned_text": values.get("transcript_text") or "",
        "in_path": str(in_path),
        "playback_audio_path": _keep_for_resume(ctx.task_id_value, playback),
        "enhanced_playback_audio_path": _keep_for_resume(ctx.task_id_value, enhanced),
        **values,
    }


def _keep_for_resume(task_id: str, path: Any) -> str | None:
    """The playback takes are written in the job's scratch folder, which is
    gone after a restart; the checkpoint keeps its own copy."""
    if not path or not Path(path).is_file():
        return None
    folder = _artifact_storage_dir() / task_id / RESUME_DIRNAME
    folder.mkdir(parents=True, exist_ok=True)
    kept = folder / Path(path).name
    # A take carried on from an earlier run is already the kept one.
    if Path(path).resolve() != kept.resolve():
        shutil.copyfile(path, kept)
    return str(kept)


RESUME_DIRNAME = "resume"
_AUDIO_KEPT_FILE = "audio.json"


def _source_stamp(path: Path) -> dict[str, Any] | None:
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return {"path": str(path), "size": stat.st_size, "mtime": stat.st_mtime}


def _keep_audio_for_resume(ctx: "MediaJobContext", in_path: Path, *, out_audio: Any, playback: Any,
                           enhanced: Any, voice_presence: Any, stt_audio_take: str) -> None:
    """Keep this task's extracted takes beside its transcription checkpoint, for
    a run carried on after the transcription was cut off. Only for a run that
    can be carried on (``save_checkpoint``); dropped with that checkpoint."""
    if ctx.save_checkpoint is None:
        return
    try:
        stamp = _source_stamp(in_path)
        stt_wav = _keep_for_resume(ctx.task_id_value, out_audio)
        if stamp is None or stt_wav is None:
            return
        record = {
            "source": stamp, "stt_wav": stt_wav,
            "playback": _keep_for_resume(ctx.task_id_value, playback),
            "enhanced": _keep_for_resume(ctx.task_id_value, enhanced),
            "voice_presence": voice_presence, "stt_audio_take": stt_audio_take,
        }
        path = Path(stt_wav).parent / _AUDIO_KEPT_FILE
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001 - carrying on would extract again, nothing worse
        logger.warning("could not keep the audio of %s for carrying on", ctx.task_id_value, exc_info=True)


def _kept_audio_for_resume(ctx: "MediaJobContext", in_path: Path) -> tuple[Any, ...] | None:
    """The takes kept by ``_keep_audio_for_resume``, when they are of this very
    file (same path, size and time) and still all there; else None."""
    if ctx.save_checkpoint is None:
        return None
    path = _artifact_storage_dir() / ctx.task_id_value / RESUME_DIRNAME / _AUDIO_KEPT_FILE
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("source") != _source_stamp(in_path):
        return None
    takes = [record.get("stt_wav"), record.get("playback"), record.get("enhanced")]
    if not takes[0] or any(take and not Path(take).is_file() for take in takes):
        return None
    return (Path(takes[0]), Path(takes[1]) if takes[1] else None, Path(takes[2]) if takes[2] else None,
            record.get("voice_presence"), str(record.get("stt_audio_take") or "plain"))


def _checkpoint_advanced(ctx: "MediaJobContext", checkpoint: dict[str, Any], **changes: Any) -> dict[str, Any]:
    advanced = {**checkpoint, **changes}
    if ctx.save_checkpoint is not None:
        ctx.save_checkpoint(advanced)
    return advanced


def _from_checkpoint(checkpoint: dict[str, Any]) -> tuple[Any, ...]:
    import types

    tr = types.SimpleNamespace(**checkpoint["tr"])
    cleanup = types.SimpleNamespace(cleaned_text=checkpoint.get("cleaned_text") or "")
    playback = checkpoint.get("playback_audio_path")
    enhanced = checkpoint.get("enhanced_playback_audio_path")
    return (
        dict(checkpoint["base_result"]), tr, cleanup, checkpoint.get("cleanup_payload") or {},
        list(checkpoint.get("raw_segments_payload") or []), list(checkpoint.get("segments_payload") or []),
        dict(checkpoint.get("speaker_payload") or {}), checkpoint.get("transcript_text") or "",
        checkpoint.get("duration_sec") or 0.0, checkpoint.get("duration_estimate_sec"),
        checkpoint.get("stt_elapsed_sec") or 0.0, checkpoint.get("stt_realtime_factor"),
        checkpoint.get("stt_model_for_result"), Path(checkpoint["in_path"]),
        Path(playback) if playback and Path(playback).is_file() else None,
        Path(enhanced) if enhanced and Path(enhanced).is_file() else None,
        checkpoint.get("voice_presence"), checkpoint.get("stt_audio_take") or "plain",
        dict(checkpoint.get("preprocess_artifacts") or {}),
    )


# The stages below stay in this module rather than `media_job_stages`: tests
# stand in for the recognizer and the text model by replacing this module's
# names (``start_transcription_process``, ``summarize_transcript_with_metadata``).
@dataclass
class _SttRun:
    """One transcription's child process and what it handed back. Held outside
    the stage because the pipeline's ``finally`` and its failure report stop
    and name that process."""

    process: Any = None
    queue: Any = None
    result: Any = None
    elapsed_sec: float = 0.0


async def _transcribe_stage(
    ctx: "MediaJobContext", run: _SttRun, out_audio: Any, duration_estimate_sec: float | None,
) -> AsyncGenerator[str, None]:
    """Stage 2: run the recognizer in its child process, writing its progress
    (22 to 60) onto the job and streaming it, until it hands back the
    transcription (``run.result``)."""
    task_id_value = ctx.task_id_value
    stt_provider_value = ctx.stt_provider_value
    stt_provider_label = ctx.stt_provider_labeler
    status_progress_floor = {
        "starting": 22.0,
        "downloading_model": 22.0,
        "loading_model": 23.0,
        "chunking_audio": 24.0,
        "preparing_audio": 24.0,
        "waiting_first_segment": 25.0,
        "transcribing_chunks": 25.0,
        "transcribing_segments": 25.0,
    }
    progress_state: dict[str, Any] = {
        "latest": 22.0,
        "stt_progress": 0.0,
        "transcribed_seconds": 0.0,
        "duration_seconds": duration_estimate_sec,
        "stt_status": "starting",
    }

    stt_started_at = time.perf_counter()
    stt_watch = _SttWatch(_stale_job_seconds(), stt_started_at)
    run.process, run.queue = start_transcription_process(
        out_audio,
        audio_only=ctx.source_type == "audio",
        model_size=ctx.model_size,
        speed_profile=ctx.speed_profile,
        language=ctx.language,
    )
    stt_result = None
    stt_error: str | None = None
    last_sent_progress = 22.0
    last_emit_at = time.perf_counter()
    while True:
        if stt_watch.stalled(time.perf_counter()):
            if run.process is not None and run.process.is_alive():
                run.process.terminate()
                run.process.join(timeout=5)
            raise RuntimeError(
                f"STT processing timed out: no progress for {stt_watch.limit_seconds / 60:.0f} minutes"
            )
        for message in drain_queue(run.queue):
            stt_watch.heard(time.perf_counter())
            message_type = message.get("type")
            if message_type == "progress":
                safe_frac = max(0.0, min(float(message.get("value") or 0), 1.0))
                progress_state["stt_progress"] = safe_frac
                progress_state["latest"] = max(
                    float(progress_state.get("latest") or 22.0),
                    22 + safe_frac * 38,  # 22–60 range
                )
                if duration_estimate_sec:
                    progress_state["transcribed_seconds"] = safe_frac * duration_estimate_sec
            elif message_type == "status":
                status = message.get("status") or progress_state["stt_status"]
                progress_state["stt_status"] = status
                progress_state["latest"] = max(
                    float(progress_state.get("latest") or 22.0),
                    status_progress_floor.get(str(status), 22.0),
                )
            elif message_type == "result":
                stt_result = message.get("result")
            elif message_type == "error":
                stt_error = message.get("error") or "STT worker failed"

        if stt_result is not None:
            break
        if stt_error:
            raise RuntimeError(stt_error)
        if run.process is not None and not run.process.is_alive():
            for message in drain_queue(run.queue):
                if message.get("type") == "result":
                    stt_result = message.get("result")
                elif message.get("type") == "error":
                    stt_error = message.get("error") or "STT worker failed"
            if stt_result is not None:
                break
            if stt_error:
                raise RuntimeError(stt_error)
            raise RuntimeError(f"STT worker exited unexpectedly with code {run.process.exitcode}")

        await asyncio.sleep(0.5)
        latest_progress = float(progress_state.get("latest") or 22.0)
        now = time.perf_counter()
        if latest_progress >= last_sent_progress + 1 or now - last_emit_at >= 2:
            last_sent_progress = max(last_sent_progress, latest_progress)
            last_emit_at = now
            upsert_job(
                task_id=task_id_value,
                status="running",
                stage="stt",
                progress=round(latest_progress, 1),
                metadata={
                    "stt_provider": stt_provider_value,
                    "stt_provider_label": stt_provider_label(stt_provider_value),
                    "stt_progress": round(float(progress_state.get("stt_progress") or 0), 4),
                    "transcribed_seconds": round(float(progress_state.get("transcribed_seconds") or 0), 1),
                    "duration_seconds": round(duration_estimate_sec, 1) if duration_estimate_sec else None,
                    "stt_elapsed_seconds": round(now - stt_started_at, 1),
                    "stt_status": progress_state.get("stt_status"),
                },
            )
            yield _sse({
                "stage": "stt",
                "progress": round(latest_progress, 1),
                "stt_progress": round(float(progress_state.get("stt_progress") or 0), 4),
                "transcribed_seconds": round(float(progress_state.get("transcribed_seconds") or 0), 1),
                "duration_seconds": round(duration_estimate_sec, 1) if duration_estimate_sec else None,
                "stt_elapsed_seconds": round(now - stt_started_at, 1),
                "stt_status": progress_state.get("stt_status"),
                "stt_provider": stt_provider_value,
            })
    if run.process is not None:
        run.process.join(timeout=2)
    run.result = stt_result
    stt_elapsed_sec = time.perf_counter() - stt_started_at
    run.elapsed_sec = stt_elapsed_sec
    upsert_job(
        task_id=task_id_value,
        status="running",
        stage="stt",
        progress=60,
        metadata={
            "stt_provider": stt_provider_value,
            "stt_provider_label": stt_provider_label(stt_provider_value),
            "stt_progress": 1,
            # Written here as well as in the progress loop: the loop only
            # writes every few seconds, so a short file finished with the
            # row still saying "preparing_audio" and 0 seconds transcribed.
            "stt_status": "done",
            "transcribed_seconds": _transcribed_total(duration_estimate_sec, stt_result),
            "stt_elapsed_seconds": round(stt_elapsed_sec, 1),
            "duration_seconds": round(duration_estimate_sec, 1) if duration_estimate_sec else None,
        },
    )
    yield _sse({
        "stage": "stt",
        "progress": 60,
        "stt_progress": 1,
        "transcribed_seconds": round(duration_estimate_sec, 1) if duration_estimate_sec else None,
        "duration_seconds": round(duration_estimate_sec, 1) if duration_estimate_sec else None,
        "stt_provider": stt_provider_value,
    })


@dataclass
class _TextNote:
    """What a text model's note produced: the note and the screenshots it asked for."""

    summary_result: Any
    markdown: str
    visual_requests: list[dict[str, Any]]
    visual_selections: list[dict[str, Any]]
    frame_paths: list[str]
    frame_metadata: list[dict[str, Any]]
    visual_evidence_error: str | None
    visual_plan_covered_until: float | None


async def _write_text_note(
    ctx: "MediaJobContext", *, note_transcript_text: str, note_segments_payload: list[dict[str, Any]],
    speaker_payload: dict[str, Any], base_result: dict[str, Any], in_path: Path, duration_sec: float,
    summary_started_at: float, on_text_written: Callable[[Any, str], None],
) -> _TextNote:
    """Stage 3: the text model writes the note, then picks screenshots for the
    places it asked for them. Raises when the note itself fails; a failure in
    the screenshots only leaves ``visual_evidence_error``. ``on_text_written``
    receives the draft before screenshots are picked. It is not yet saved."""
    task_id_value = ctx.task_id_value
    loop = ctx.loop
    source_type = ctx.source_type
    source_filename = ctx.source_filename
    source_file_size_mb = ctx.source_file_size_mb
    event_route = ctx.event_route or "/process"
    ai_provider = ctx.ai_provider
    ai_model = ctx.ai_model
    secret_resolver = ctx.secret_resolver
    keyframe_extractor = ctx.keyframe_extractor
    friendly_error_message = ctx.friendly_error
    summary_result = None
    visual_requests: list[dict[str, Any]] = []
    visual_selections: list[dict[str, Any]] = []
    frame_paths: list[str] = []
    frame_metadata: list[dict[str, Any]] = []
    visual_evidence_error: str | None = None
    visual_plan_covered_until: float | None = None
    kwargs = ctx.ai_kwargs_builder(
        deepseek_api_key=ctx.deepseek_api_key,
        openai_api_key=ctx.openai_api_key,
        qwen_api_key=ctx.qwen_api_key,
        ai_provider=ai_provider,
        ai_model=ai_model,
        system_prompt=ctx.system_prompt,
        note_mode=ctx.note_mode,
    )
    # Mode planning is intentionally a no-op; the summarizer resolves
    # "auto" from transcript length in the same model call.
    note_mode_plan: dict[str, Any] = {}
    # The note is written from one flat string, so a speaker that only
    # lives in a segment field never reaches the writing model. Build a
    # prefixed copy for the note call and leave the stored transcript
    # text alone: downstream consumers read that one.
    note_speaker_text = build_speaker_annotated_transcript(note_segments_payload)
    note_input_text = note_speaker_text or note_transcript_text
    # Same dict the result carries, so whether the note actually saw
    # speaker labels is answerable from the stored task.
    speaker_payload["note_input_labeled"] = bool(note_speaker_text)
    def task_work(work: Any) -> Any:
        # Bound to the task, so 停下这一步 stops the note's requests
        # (its chapters, its check, picking its pictures) on the
        # worker thread too (``model_usage.unless_stopping``), as for
        # a transcript file's note (``transcript_note``): cancelling
        # this coroutine alone left the thread asking to the end.
        def run() -> Any:
            with task_stop.bound(ctx.task_id_value):
                return work()
        return model_usage.carry(run)

    summary_result = await loop.run_in_executor(None, task_work(lambda: summarize_transcript_with_metadata(
        note_input_text,
        speaker_labeled=bool(note_speaker_text),
        task_id=ctx.task_id_value,
        client_id=ctx.client_id,
        **kwargs,
    )))
    summary_md = summary_result.markdown
    if not summary_md.strip():
        raise ValueError("AI summarization returned empty result")
    on_text_written(summary_result, summary_md)
    if ctx.generate_visuals and source_type == "video" and note_segments_payload:
        try:
            if keyframe_extractor is None:
                raise RuntimeError("Media job context is missing a keyframe extraction policy")
            visual_plan = await loop.run_in_executor(
                None,
                task_work(lambda: plan_visual_evidence_requests(
                    summary_md,
                    note_segments_payload,
                    api_key=kwargs.get("api_key"),
                    model=kwargs.get("model"),
                    provider=kwargs.get("provider"),
                )),
            )
            visual_requests = visual_plan.requests
            if visual_plan.transcript_truncated:
                visual_plan_covered_until = visual_plan.covered_until_seconds
            if visual_requests:
                frames_output_dir = _artifact_storage_dir() / task_id_value / "frames"
                frames_output_dir.mkdir(parents=True, exist_ok=True)
                keyframe_result = await loop.run_in_executor(
                    None,
                    lambda: keyframe_extractor(
                        str(in_path),
                        frames_output_dir,
                        segments=visual_requests_to_frame_segments(visual_requests),
                        scene_threshold=0.3,
                        max_scene_frames=0,
                        min_gap_seconds=0.8,
                    ),
                )
                frame_paths = [str(f["path"]) for f in keyframe_result.frames]
                frame_metadata = keyframe_result.frames
                if keyframe_result.skipped_reason:
                    visual_evidence_error = keyframe_result.skipped_reason
                    logger.info(
                        "Frame extraction skipped for %s via %s: %s",
                        task_id_value,
                        keyframe_result.provider,
                        keyframe_result.skipped_reason,
                    )
            if frame_metadata:
                visual_api_key = secret_resolver(
                    ctx.qwen_api_key, text_providers.PROVIDERS["qwen"].key_write,
                )
                if not visual_api_key and (kwargs.get("provider") == "qwen"):
                    visual_api_key = kwargs.get("api_key") or ""
                visual_selection = await loop.run_in_executor(
                    None,
                    task_work(lambda: select_visual_evidence_frames(
                        visual_requests,
                        frame_metadata,
                        api_key=visual_api_key or None,
                        provider="qwen",
                    )),
                )
                visual_selections = visual_selection.selections
        except Exception as exc:
            visual_evidence_error = friendly_error_message(exc)
            logger.warning("Visual evidence planning failed for %s: %s", task_id_value, exc)
    log_event(
        task_id=task_id_value,
        event_name="summary_completed",
        source_type=source_type,
        source_filename=source_filename,
        source_duration_seconds=round(duration_sec, 1),
        source_file_size_mb=source_file_size_mb,
        transcript_length=_text_len(note_transcript_text),
        summary_length=_text_len(summary_md),
        stage="summary",
        duration_seconds=round(time.perf_counter() - summary_started_at, 3),
        success=True,
        metadata=event_metadata(
            route=event_route,
            ai_provider=(ai_provider or "").strip() or None,
            ai_model=(ai_model or "").strip() or None,
            requested_note_mode=note_mode_plan.get("requested_note_mode") or (summary_result.requested_mode if summary_result is not None else None),
            **_summary_result_metadata(summary_result),
            **{key: value for key, value in note_mode_plan.items() if key.startswith("note_mode_plan_")},
            visual_request_count=len(visual_requests) if visual_requests else None,
            visual_selection_count=len(visual_selections) if visual_selections else None,
            visual_evidence_error=visual_evidence_error,
            visual_plan_covered_until_seconds=visual_plan_covered_until,
            frame_count=len(frame_paths) if frame_paths else None,
            note_generation_transcript_source=base_result.get("note_generation_transcript_source"),
        ),
    )
    return _TextNote(
        summary_result=summary_result, markdown=summary_md, visual_requests=visual_requests,
        visual_selections=visual_selections, frame_paths=frame_paths, frame_metadata=frame_metadata,
        visual_evidence_error=visual_evidence_error, visual_plan_covered_until=visual_plan_covered_until,
    )


def _attach_text_note_pictures(task_id_value: str, result: dict[str, Any], summary_md: str, note: _TextNote) -> str:
    """Put the screenshots the text model's note asked for onto ``result`` (in
    place) and into the note; return the note as it now reads."""
    visual_requests = note.visual_requests
    visual_selections = note.visual_selections
    frame_paths = note.frame_paths
    frame_metadata = note.frame_metadata
    visual_evidence_error = note.visual_evidence_error
    visual_plan_covered_until = note.visual_plan_covered_until
    if visual_requests:
        result["visual_requests"] = visual_requests
    if visual_selections:
        result["visual_frame_selections"] = visual_selections
        summary_md = inject_visual_evidence_references(summary_md, visual_selections)

    # Register frame files as artifacts
    if frame_paths:
        frame_artifacts = []
        for fm in frame_metadata:
            frame_name = Path(fm["path"]).name
            try:
                art = _write_file_artifact(task_id_value, "frame", f"frames/{frame_name}", fm["path"])
                for key in (
                    "timestamp_seconds",
                    "source",
                    "provider",
                    "visual_hash",
                    "brightness",
                    "contrast",
                    "edge_contrast",
                    "low_information",
                    "visual_request_id",
                    "note_section",
                    "query",
                    "reason",
                    "purpose",
                ):
                    if fm.get(key) is not None:
                        art[key] = fm.get(key)
                art["content_type"] = "image/jpeg"
                frame_artifacts.append(art)
            except Exception as exc:
                logger.warning("Frame artifact write failed for %s: %s", task_id_value, exc)
        if frame_artifacts:
            result["frame_artifacts"] = frame_artifacts
            result["visual_evidence_pipeline"] = "text_plan_qwen_local_window"
            result["frame_count"] = len(frame_artifacts)
            summary_md = rewrite_note_image_references(summary_md, frame_artifacts)
            result["summary_markdown"] = summary_md
            visual_payload = build_visual_evidence_from_note_images(
                summary_md,
                frame_artifacts,
                provider=frame_artifacts[0].get("provider"),
            )
            result.update(visual_payload)
            result.update(build_visual_key_moments(
                visual_selections,
                frame_artifacts,
                visual_evidence=visual_payload.get("visual_evidence") if isinstance(visual_payload.get("visual_evidence"), list) else [],
                provider=frame_artifacts[0].get("provider"),
            ))
        elif visual_requests:
            summary_md = str(result.get("summary_markdown") or summary_md)
            result["visual_evidence"] = []
            result["visual_artifacts"] = {}
            result["visual_key_moments"] = []
            result["visual_key_moments_status"] = "unavailable"
            result["visual_key_moments_reason"] = "没有成功写入候选帧产物；关键画面候选不可用。"
            result["visual_evidence_status"] = "unavailable"
            result["visual_evidence_reason"] = (
                visual_evidence_error
                or "截图候选帧没有成功写入产物，最终笔记不插入截图。"
            )
    elif visual_requests:
        result["visual_evidence"] = []
        result["visual_artifacts"] = {}
        result["visual_key_moments"] = []
        result["visual_key_moments_status"] = "unavailable"
        result["visual_key_moments_reason"] = "文本模型提出了截图需求，但当前任务没有生成可用候选帧。"
        result["visual_evidence_status"] = "unavailable"
        result["visual_evidence_reason"] = (
            visual_evidence_error
            or "文本模型提出了截图需求，但当前任务没有生成可用候选帧。"
        )

    if visual_plan_covered_until is not None:
        # The planner only read the transcript up to this point, so the
        # note after it has no screenshots. Say so in the task record
        # instead of leaving the second half silently bare.
        result["visual_plan_covered_until_seconds"] = round(visual_plan_covered_until, 1)
        result["visual_plan_coverage_note"] = (
            f"转录稿太长，截图规划只读到第 {int(visual_plan_covered_until // 60)} 分钟，之后的内容没有配图。"
        )
    return summary_md


async def _stream_media_job(ctx: MediaJobContext) -> AsyncGenerator[str, None]:
    """Run the full media pipeline for one job, yielding SSE chunks. No FastAPI Request."""
    task_id_value = ctx.task_id_value
    event_route = ctx.event_route or "/process"
    source_type = ctx.source_type
    source_filename = ctx.source_filename
    raw_title_value = ctx.raw_title_value
    display_title_value = ctx.display_title_value
    td = ctx.td
    in_path = ctx.in_path
    source_fingerprint = ctx.source_fingerprint
    source_file_size_mb = ctx.source_file_size_mb
    task_started_at = ctx.task_started_at
    loop = ctx.loop
    model_size = ctx.model_size
    speed_profile = ctx.speed_profile
    language = ctx.language
    stt_provider_value = ctx.stt_provider_value
    voice_enhance_requested = bool(ctx.voice_enhance_requested)
    do_lark = ctx.do_lark
    summary_disabled = ctx.summary_disabled
    deepseek_api_key = ctx.deepseek_api_key
    openai_api_key = ctx.openai_api_key
    qwen_api_key = ctx.qwen_api_key
    ai_provider = ctx.ai_provider
    ai_model = ctx.ai_model
    note_mode = ctx.note_mode
    prompt_preset = ctx.prompt_preset
    prompt_preset_label = ctx.prompt_preset_label
    duration_limit_seconds = ctx.duration_limit_seconds
    secret_resolver = ctx.secret_resolver
    ai_kwargs_builder = ctx.ai_kwargs_builder
    friendly_error_message = ctx.friendly_error
    stt_provider_label = ctx.stt_provider_labeler
    media_preprocessor = ctx.media_preprocessor

    current_stage = "import"
    duration_sec: float | None = None
    duration_estimate_sec: float | None = None
    transcript_text = ""
    summary_md = ""
    summary_status: str | None = None
    lark_success: bool | None = None
    stt_run = _SttRun()
    playback_audio_path: Path | None = None
    enhanced_playback_audio_path: Path | None = None
    voice_presence: dict[str, float] | None = None
    stt_audio_take = "plain"
    # Filled by the optional preprocessor below, merged into the result once
    # there is one. Held here rather than written straight to the job row because
    # the result does not exist yet at that point in the pipeline.
    preprocess_state: dict[str, Any] = {}
    preprocess_artifacts: dict[str, dict[str, Any]] = {}
    # The cut video, when it renders while the cut audio is transcribed.
    pending_video = None
    prepare_watch: TaskWatch | None = None
    # The playback MP3, while it encodes beside the transcription.
    pending_playback: CompressedMp3InBackground | None = None
    try:
        if secret_resolver is None:
            raise RuntimeError("Media job context is missing a secret resolver")
        if ai_kwargs_builder is None:
            raise RuntimeError("Media job context is missing an AI credential policy")
        if friendly_error_message is None:
            raise RuntimeError("Media job context is missing an error presentation policy")
        if stt_provider_label is None:
            raise RuntimeError("Media job context is missing an STT provider label policy")

        # A task cut off after its transcription carries on from here: what
        # the transcription produced was kept (``transcribe_checkpoint``), so
        # only the corrections that had not finished run again (decision 6.42).
        checkpoint = ctx.transcribe_checkpoint
        if checkpoint is None:
            # ── Stage 0: Prepare the media the rest of the job reads ───
            # Optional and injected. The local edition removes the breath gaps here,
            # so everything after this line — the audio, the transcript and its
            # timestamps, the note, the page's player — belongs to one file. It runs
            # before the duration limit is measured on purpose: the shortened file is
            # what the user is going to work with, so it is what should be measured.
            audio_start_progress = 5
            if media_preprocessor is not None:
                current_stage = "prepare_media"
                upsert_job(task_id=task_id_value, status="running", stage="prepare_media", progress=2)
                yield _sse({"stage": "prepare_media", "progress": 2})
                # The step runs in a worker thread; ``watch`` is its line back. Its
                # progress lands on the job, and a cancelled task stops the ffmpeg it
                # is running instead of leaving it to re-encode the whole recording.
                progress_writer = _prepare_progress_writer(task_id_value)
                prepare_watch = watch = TaskWatch(on_progress=progress_writer)
                prepared = await loop.run_in_executor(
                    None, lambda: media_preprocessor(task_id_value, in_path, watch=watch)
                )
                audio_start_progress = PREPARE_PROGRESS_END
                if prepared is not None:
                    preprocess_state = dict(getattr(prepared, "state", None) or {})
                    preprocess_artifacts = dict(getattr(prepared, "artifacts", None) or {})
                    prepared_path = getattr(prepared, "path", None)
                    if prepared_path:
                        in_path = Path(prepared_path)
                    pending_video = getattr(prepared, "video", None)
                    if pending_video is not None:
                        progress_writer.background = True

            # ── Stage 1: Audio extraction ──────────────────────
            current_stage = "audio"
            upsert_job(task_id=task_id_value, status="running", stage="audio", progress=audio_start_progress)
            yield _sse({"stage": "audio", "progress": audio_start_progress})
            audio_started_at = time.perf_counter()

            # Carried on after a restart cut the transcription off: the takes
            # this task already extracted are used again rather than extracted
            # a second time (26 seconds on the owner's run, 2026-11-21).
            # Only for the file as given: a prepared (cut) file is made anew each
            # run, so its takes are neither read back nor kept.
            audio_resumable = Path(in_path) == Path(ctx.in_path)
            kept_audio = _kept_audio_for_resume(ctx, in_path) if audio_resumable else None
            if kept_audio is not None:
                (out_audio, playback_audio_path, enhanced_playback_audio_path,
                 voice_presence, stt_audio_take) = kept_audio
                if playback_audio_path is None:
                    # The audio is kept for resuming before the playback MP3 is
                    # waited for, so a resumed run encodes it again beside its
                    # transcription, as the first run did (decision 4.23).
                    pending_playback = CompressedMp3InBackground(in_path, output_path=Path(td) / "playback.mp3")
            else:
                # The plain take is always kept: it is what the editor falls back to
                # and what a re-transcription reads, so a re-run reproduces this run.
                # Nothing before the transcript needs it, so it encodes while the
                # recognizer runs instead of before (decision 4.23).
                pending_playback = CompressedMp3InBackground(in_path, output_path=Path(td) / "playback.mp3")
                # Only when asked. Most material does not need correcting, the
                # correction damages an already-mixed soundtrack, and no threshold
                # separates those cases (see `voice_enhance`) — so an upload nobody said
                # anything about is left alone entirely, including what the recognizer
                # reads. Correcting it also changes what silence looks like: `loudnorm`
                # lifts the gaps between words, which is why de-breathing measures its
                # own threshold per file instead of trusting a constant.
                #
                # When asked: measure the consonant band, write a clearer take, and
                # transcribe from that. Measured on four speakers with two whisper sizes,
                # it transcribes at least as well and better on consonant-dense words —
                # "IG ID / EVN ID" came back as "Agent ID / Event ID".
                if voice_enhance_requested:
                    try:
                        reading = await loop.run_in_executor(None, lambda: measure_presence(in_path))
                        voice_presence = reading.as_dict()
                        enhanced_playback_audio_path = await loop.run_in_executor(
                            None,
                            lambda: enhance_voice(in_path, output_path=Path(td) / "playback_enhanced.m4a"),
                        )
                    except Exception as exc:  # noqa: BLE001 - clarity is optional, the transcript is not
                        logger.warning("Voice enhancement skipped for %s: %s", task_id_value, exc)
                        enhanced_playback_audio_path = None

                # Derived from the corrected take that was just written, not by filtering
                # the original a second time. The two are not interchangeable, and the
                # measurement that justified feeding the recognizer corrected audio was
                # made on this one. Filtering the original straight to a recognizer input
                # skips a lossy generation and should be the better of the two, but when
                # compared it dropped a company name the m4a-derived take recovered
                # ("MyFitnessPal" survived as "MetfitnessPal", against nothing at all),
                # so the measured path wins over the one that ought to be better.
                stt_source, stt_audio_take = stt_audio_source(enhanced_playback_audio_path, in_path)
                audio_output_format = "wav"
                out_audio = await loop.run_in_executor(
                    None, lambda: extract_stt_wav(stt_source, output_path=Path(td) / "stt.wav")
                )
                if media_guard_enabled(SILENCE_GUARD_ENV) and not screen_text_transcript.picture_note_wanted(
                    get_job(task_id_value)
                ):
                    # Checked on the plain take on purpose. `loudnorm` lifts a near-silent
                    # recording's noise floor into audible range, so the corrected take
                    # would report sound where the recording has none. A video whose
                    # sound is digitally silent fails as nearly silent, so the page offers
                    # 「照画面写笔记」; asked for, the check is skipped and the empty
                    # transcript is read from the screen instead. The recognizer's WAV is
                    # the plain take unless corrected, and reads in seconds where the
                    # recording's own audio takes ten times as long.
                    plain_take = out_audio if stt_audio_take == "plain" else in_path
                    await loop.run_in_executor(
                        None,
                        lambda: screen_text_transcript.guard_silence(
                            Path(in_path), lambda: require_audible_audio(plain_take)
                        ),
                    )

                audio_elapsed_sec = time.perf_counter() - audio_started_at
                log_event(
                    task_id=task_id_value,
                    event_name="audio_extracted",
                    source_type=source_type,
                    source_filename=source_filename,
                    source_file_size_mb=source_file_size_mb,
                    stage="audio",
                    duration_seconds=round(audio_elapsed_sec, 3),
                    success=True,
                    metadata=event_metadata(
                        route=event_route,
                        stt_provider=stt_provider_value,
                        stt_provider_label=stt_provider_label(stt_provider_value),
                        audio_output_format=audio_output_format,
                        audio_output_size_mb=path_size_mb(out_audio),
                        system_load_avg=_system_load(),
                        stt_audio_take=stt_audio_take,
                        presence_deficit_db=(voice_presence or {}).get("presence_deficit_db"),
                    ),
                )
                if audio_resumable:
                    _keep_audio_for_resume(
                        ctx, in_path, out_audio=out_audio, playback=playback_audio_path,
                        enhanced=enhanced_playback_audio_path, voice_presence=voice_presence,
                        stt_audio_take=stt_audio_take,
                    )
            upsert_job(task_id=task_id_value, status="running", stage="audio", progress=20)
            yield _sse({"stage": "audio", "progress": 20})


            # ── Stage 2: STT transcription ─────────────────────
            current_stage = "stt"
            upsert_job(task_id=task_id_value, status="running", stage="stt", progress=22)
            yield _sse({"stage": "stt", "progress": 22, "stt_progress": 0, "stt_status": "starting"})

            duration_estimate_sec = _media_duration_seconds(out_audio)
            if duration_estimate_sec:
                duration_error = _duration_limit_error(duration_estimate_sec, source_filename, duration_limit_seconds)
                if duration_error:
                    raise RuntimeError(duration_error)
            # An encode that already failed (no MP3 encoder in this ffmpeg, a
            # full disk) fails the task now, in seconds, as it did before the
            # MP3 moved beside the transcription, not after the whole of it.
            playback_failure = pending_playback.failure() if pending_playback is not None else None
            if playback_failure is not None:
                raise playback_failure

            async for chunk in _transcribe_stage(ctx, stt_run, out_audio, duration_estimate_sec):
                yield chunk
            tr = stt_run.result
            stt_elapsed_sec = stt_run.elapsed_sec

            duration_sec = tr.duration or (tr.segments[-1].end if tr.segments else 0)
            stt_realtime_factor = _stt_realtime_factor(stt_elapsed_sec, duration_sec)
            transcript_text = tr.text
            stt_model_for_result = model_size
            log_event(
                task_id=task_id_value,
                event_name="stt_completed",
                source_type=source_type,
                source_filename=source_filename,
                source_duration_seconds=round(duration_sec, 1),
                source_file_size_mb=source_file_size_mb,
                transcript_length=_text_len(transcript_text),
                stage="stt",
                duration_seconds=round(stt_elapsed_sec, 3),
                success=True,
                metadata=event_metadata(
                    **runtime_context_metadata(),
                    route=event_route,
                    source_fingerprint=source_fingerprint,
                    stt_provider=stt_provider_value,
                    stt_provider_label=stt_provider_label(stt_provider_value),
                    stt_model=stt_model_for_result,
                    stt_speed=speed_profile,
                    stt_language=language,
                    device_requested=getattr(tr, "device_requested", None) or "auto",
                    device_resolved=getattr(tr, "device_resolved", None),
                    vad_filter=getattr(tr, "vad_filter", None),
                    cpu_threads=getattr(tr, "cpu_threads", None),
                    num_workers=getattr(tr, "num_workers", None),
                    detected_language=tr.language,
                    language_probability=tr.language_probability,
                    segment_count=len(tr.segments),
                    stt_realtime_factor=stt_realtime_factor,
                    model_cache_hit=getattr(tr, "model_cache_hit", None),
                    model_load_seconds=getattr(tr, "model_load_seconds", None),
                    model_source=getattr(tr, "model_source", None),
                    compute_type=getattr(tr, "compute_type", None),
                ),
            )
            base_result: dict[str, Any] = {
                "task_id": task_id_value,
                "filename": source_filename,
                "raw_title": raw_title_value,
                "display_title": display_title_value,
                "source_file_available": True,
            }
            if pending_playback is not None:
                try:
                    playback_audio_path = await loop.run_in_executor(None, pending_playback.path)
                except subprocess.CalledProcessError as exc:
                    # Failed after the transcription started: the transcript is
                    # kept and the task goes on without a playback take, which
                    # the result already allows for. Why it is missing stays in
                    # the result and the task's events (the checkpoint carries
                    # ``base_result``, so a resumed run keeps it too).
                    playback_error = (exc.stderr or "").strip()[-500:] or str(exc)
                    logger.warning("Playback MP3 of %s failed, the task goes on without it: %s",
                                   task_id_value, playback_error)
                    base_result["playback_audio_error"] = playback_error
                    log_event(
                        task_id=task_id_value, event_name="playback_audio_failed", source_type=source_type,
                        source_filename=source_filename, stage="audio", success=False,
                        error_reason=playback_error, metadata=event_metadata(route=event_route),
                    )
                    playback_audio_path = None
                pending_playback = None
            if pending_video is not None:
                # Transcribed from the cut audio; the result records the cut video,
                # so it waits for it here. Usually it is long done.
                if not pending_video.done():
                    current_stage = RENDER_VIDEO_STAGE
                    progress_writer.waiting = True
                    upsert_job(task_id=task_id_value, status="running", stage=RENDER_VIDEO_STAGE)
                    yield _sse({"stage": RENDER_VIDEO_STAGE})
                finished = await asyncio.wrap_future(pending_video)
                pending_video = None
                preprocess_state = dict(finished.state or {})
                preprocess_artifacts = dict(finished.artifacts or {})
                in_path = Path(finished.path)
            if preprocess_state:
                base_result["debreath"] = preprocess_state
                # Which file this transcript describes, and therefore which file the
                # page should play. Recorded rather than inferred: a transcript's
                # timestamps only mean something against one file, and getting that
                # wrong is invisible — the captions are simply progressively late.
                if preprocess_state.get("used_for_transcription"):
                    base_result["transcript_media"] = TRANSCRIPT_MEDIA_CUT
                    base_result["playback_media_kind"] = DEBREATH_MEDIA_KIND
                else:
                    base_result["transcript_media"] = TRANSCRIPT_MEDIA_SOURCE
            cleanup_result, raw_segments_payload = clean_transcript(
                ctx, transcription=tr, duration_sec=duration_sec
            )
            transcript_text = cleanup_result.cleaned_text
            segments_payload = list(cleanup_result.cleaned_segments)
            segments_payload, speaker_payload = await label_speakers(
                ctx,
                segments_payload=segments_payload,
                duration_sec=duration_sec,
                audio_path=out_audio,
            )
            cleanup_payload = _cleanup_payload(cleanup_result)
            if not screen_text_transcript.has_speech(transcript_text, segments_payload):
                # No one speaks: a video's on-screen text becomes the transcript,
                # or the task fails here with why (before the checkpoint, so the
                # transcription step reads failed).
                segments_payload = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: screen_text_transcript.transcript_or_refuse(
                        Path(in_path),
                        duration_seconds=duration_sec,
                        agent_writes=bool(ctx.agent_intelligence),
                        asked=screen_text_transcript.picture_note_wanted(get_job(task_id_value)),
                    ),
                )
                transcript_text = screen_text_transcript.joined(segments_payload)
                base_result["transcript_source"] = screen_text_transcript.SCREEN_TEXT
                # Nothing to cut by speech: the rest runs as for cut=false.
                update_job_metadata(task_id_value, {"cut": False})
            if not preprocess_state:
                # A short recording is not cut unless a cut was asked for.
                short_recording.skip_cut_if_short(task_id_value, duration_sec)
            checkpoint = _transcribed_checkpoint(
                ctx, base_result=base_result, tr=tr, cleanup_payload=cleanup_payload,
                raw_segments_payload=raw_segments_payload, segments_payload=segments_payload,
                speaker_payload=speaker_payload, transcript_text=transcript_text, duration_sec=duration_sec,
                duration_estimate_sec=duration_estimate_sec, stt_elapsed_sec=stt_elapsed_sec,
                stt_realtime_factor=stt_realtime_factor, stt_model_for_result=stt_model_for_result,
                in_path=in_path, playback_audio_path=playback_audio_path,
                enhanced_playback_audio_path=enhanced_playback_audio_path, voice_presence=voice_presence,
                stt_audio_take=stt_audio_take, preprocess_artifacts=preprocess_artifacts,
            )
            if ctx.on_transcribed is not None:
                ctx.on_transcribed(checkpoint)
        else:
            (base_result, tr, cleanup_result, cleanup_payload, raw_segments_payload, segments_payload,
             speaker_payload, transcript_text, duration_sec, duration_estimate_sec, stt_elapsed_sec,
             stt_realtime_factor, stt_model_for_result, in_path, playback_audio_path,
             enhanced_playback_audio_path, voice_presence, stt_audio_take,
             preprocess_artifacts) = _from_checkpoint(checkpoint)
            require_speech(transcript_text, segments_payload)
        # A correction that finished before an interruption is not run again:
        # its result is in the checkpoint, segments included.
        subtitle_fields: dict[str, Any] = dict(checkpoint.get("subtitle_fields") or {})
        if "subtitle_fields" in checkpoint:
            pass
        elif base_result.get("transcript_source") == screen_text_transcript.SCREEN_TEXT:
            # The transcript is the on-screen text itself: nothing to correct it against.
            subtitle_fields = {"subtitle_correction": {
                "status": "skipped", "reason": "screen_text",
                "detail": "没有人说话，转录稿就是画面上的文字，不用再拿字幕校正。",
            }}
        elif ctx.agent_intelligence:
            subtitle_fields = {"subtitle_correction": task_intelligence.deferred_step()}
        elif subtitle_correction.enabled() and segments_payload:
            current_stage = "subtitle_correction"
            upsert_job(task_id=task_id_value, status="running", stage="subtitle_correction", progress=60)
            yield _sse({"stage": "subtitle_correction", "progress": 60})
            segments_payload, subtitle_fields = await _run_subtitle_correction_stage(
                ctx,
                video=Path(in_path),
                segments=segments_payload,
                ai_kwargs=ai_kwargs_builder(
                    deepseek_api_key=deepseek_api_key,
                    openai_api_key=openai_api_key,
                    qwen_api_key=qwen_api_key,
                    ai_provider=ai_provider,
                    ai_model=ai_model,
                    system_prompt=None,
                ) if ai_kwargs_builder is not None else None,
            )
            if subtitle_fields.get("subtitle_corrections"):
                transcript_text = subtitle_correction.joined(segments_payload)
            checkpoint = _checkpoint_advanced(
                ctx, checkpoint, subtitle_fields=subtitle_fields,
                segments_payload=segments_payload, transcript_text=transcript_text,
            )
        glossary_fields: dict[str, Any] = dict(checkpoint.get("glossary_fields") or {})
        if "glossary_fields" in checkpoint:
            pass
        elif ctx.agent_intelligence:
            glossary_fields = {
                glossary_correction.META: task_intelligence.deferred_step(),
                glossary_correction.FINGERPRINTS: glossary_correction.fingerprints(segments_payload),
            }
        elif segments_payload:
            if glossary_correction.enabled():
                current_stage = "glossary_correction"
                upsert_job(task_id=task_id_value, status="running", stage="glossary_correction", progress=60)
                yield _sse({"stage": "glossary_correction", "progress": 60})
            segments_payload, glossary_fields = await _run_glossary_correction_stage(
                ctx,
                segments=segments_payload,
                ai_kwargs=ai_kwargs_builder(
                    deepseek_api_key=deepseek_api_key,
                    openai_api_key=openai_api_key,
                    qwen_api_key=qwen_api_key,
                    ai_provider=ai_provider,
                    ai_model=ai_model,
                    system_prompt=None,
                ) if ai_kwargs_builder is not None else None,
            )
            if glossary_fields.get(glossary_correction.FIELD):
                transcript_text = subtitle_correction.joined(segments_payload)
            checkpoint = _checkpoint_advanced(
                ctx, checkpoint, glossary_fields=glossary_fields,
                segments_payload=segments_payload, transcript_text=transcript_text,
            )
        source_language = _normalized_source_language(getattr(tr, "language", None)) or _normalized_source_language(language)
        bilingual_segments: list[dict[str, Any]] = []
        translation_status = "not_applicable"
        translation_error: str | None = None
        if _is_english_source(source_language) and segments_payload and ctx.agent_intelligence:
            translation_status = "agent_required"
        elif _is_english_source(source_language) and segments_payload:
            current_stage = "translation"
            translation_status = "running"
            upsert_job(task_id=task_id_value, status="running", stage="translation", progress=61)
            yield _sse({"stage": "translation", "progress": 61})
            translation_started_at = time.perf_counter()
            try:
                translation_kwargs = _translation_ai_kwargs(ai_kwargs_builder(
                    deepseek_api_key=deepseek_api_key,
                    openai_api_key=openai_api_key,
                    qwen_api_key=qwen_api_key,
                    ai_provider=ai_provider,
                    ai_model=ai_model,
                    system_prompt=None,
                ))
                translation_chat, translation_channel = _translation_writer(translation_kwargs, secret_resolver)
                translation_result = await loop.run_in_executor(
                    None,
                    model_usage.carry(lambda: generate_bilingual_segments_zh(
                        segments_payload, **translation_kwargs, chat=translation_chat,
                    )),
                )
                bilingual_segments = translation_result.segments
                translation_status = "completed" if bilingual_segments else "failed"
                if not bilingual_segments:
                    translation_error = "AI returned no usable bilingual subtitle segments"
                log_event(
                    task_id=task_id_value,
                    event_name="translation_completed" if bilingual_segments else "translation_failed",
                    source_type=source_type,
                    source_filename=source_filename,
                    source_duration_seconds=round(duration_sec, 1),
                    source_file_size_mb=source_file_size_mb,
                    transcript_length=_text_len(transcript_text),
                    stage="translation",
                    duration_seconds=round(time.perf_counter() - translation_started_at, 3),
                    success=bool(bilingual_segments),
                    error_reason=translation_error,
                    metadata=event_metadata(
                        route=event_route,
                        source_language=source_language,
                        bilingual_segment_count=len(bilingual_segments),
                        translated_segment_count=len([segment for segment in bilingual_segments if segment.get("text_zh")]),
                        translation_chunk_count=translation_result.chunk_count,
                        translation_channel=translation_channel,
                    ),
                )
            except Exception as exc:
                translation_status = "failed"
                translation_error = friendly_error_message(exc)
                logger.warning("Segment translation failed for %s: %s", task_id_value, exc)
                log_event(
                    task_id=task_id_value,
                    event_name="translation_failed",
                    source_type=source_type,
                    source_filename=source_filename,
                    source_duration_seconds=round(duration_sec, 1),
                    source_file_size_mb=source_file_size_mb,
                    transcript_length=_text_len(transcript_text),
                    stage="translation",
                    duration_seconds=round(time.perf_counter() - translation_started_at, 3),
                    success=False,
                    error_reason=translation_error,
                    metadata=event_metadata(route=event_route, source_language=source_language, raw_error=str(exc)),
                )
        base_result.update({
            "task_id": task_id_value,
            "filename": source_filename,
            "raw_title": raw_title_value,
            "display_title": display_title_value,
            "transcript_text": transcript_text,
            "raw_transcript_text": tr.text,
            "cleaned_transcript_text": cleanup_result.cleaned_text,
            "transcript_text_preview": transcript_text[:200],
            "summary_markdown": "",
            "audio_duration_seconds": round(duration_sec, 1),
            "stt_elapsed_seconds": round(stt_elapsed_sec, 1),
            "stt_realtime_factor": stt_realtime_factor,
            "stt_provider": stt_provider_value,
            "stt_provider_label": "MLX Whisper" if getattr(tr, "engine", None) == "mlx" else stt_provider_label(stt_provider_value),
            "stt_model": stt_model_for_result,
            # What actually ran: the setting ``stt_model`` names (large-v3) is
            # served on Apple GPUs by large-v3-turbo. Shown on the page; the
            # setting stays as it was, so a retry asks for the same thing.
            "stt_recovered": getattr(tr, "vad_filter", None) is False,
            "stt_model_used": _model_used(getattr(tr, "model_name", None)) or stt_model_for_result,
            "stt_speed": speed_profile,
            "stt_language": language,
            "detected_language": tr.language,
            "source_language": source_language,
            "subtitle_mode": "bilingual_zh" if bilingual_segments else "source_only",
            "translation_status": translation_status,
            "translation_error": translation_error,
            "source_fingerprint": source_fingerprint,
            "display_segments": bilingual_segments or segments_payload,
            "raw_segments": segments_payload,
            "speaker_diarization": speaker_payload,
            "stt_raw_segments": raw_segments_payload,
            "transcript_cleanup": cleanup_payload,
            "status": "transcript_ready",
            "source": source_type,
            "summary_skipped": summary_disabled,
            "intelligence": "agent" if ctx.agent_intelligence else "fluentflow",
        })
        base_result.update(subtitle_fields)
        base_result.update(glossary_fields)
        note_transcript_text = transcript_text
        note_segments_payload = segments_payload
        if not summary_disabled:
            base_result["note_generation_transcript_source"] = "transcript_text"
        if playback_audio_path is not None:
            base_result = _attach_playback_audio_artifact(task_id_value, base_result, playback_audio_path)
        if enhanced_playback_audio_path is not None:
            base_result = _attach_enhanced_playback_audio_artifact(
                task_id_value, base_result, enhanced_playback_audio_path, voice_presence
            )
        elif voice_presence:
            # Measured but not corrected: the number is still worth reporting.
            base_result["voice_presence"] = voice_presence
        # Which take this transcript actually came from, so a re-run can
        # reproduce it and a reader can tell whether enhancement was in play.
        base_result["transcription_audio_take"] = stt_audio_take
        base_result = _attach_result_artifacts(task_id_value, base_result)
        if preprocess_artifacts:
            # After the standard artifacts, so the cut outputs cannot be dropped
            # by the pass that rewrites transcript and note files.
            base_result["artifacts"] = {
                **dict(base_result.get("artifacts") or {}),
                **preprocess_artifacts,
            }
        current_stage = "transcript_ready"
        log_event(
            task_id=task_id_value,
            event_name="transcript_ready",
            source_type=source_type,
            source_filename=source_filename,
            source_duration_seconds=round(duration_sec, 1),
            source_file_size_mb=source_file_size_mb,
            transcript_length=_text_len(transcript_text),
            stage="transcript_ready",
            success=True,
            metadata=event_metadata(route=event_route, source_fingerprint=source_fingerprint),
        )
        upsert_job(
            task_id=task_id_value,
            status="running",
            stage="transcript_ready",
            progress=60,
            result=base_result,
            summary_status="pending",
        )
        yield _sse({
            "stage": "transcript_ready",
            "progress": 60,
            "result": base_result,
        })

        if summary_disabled:
            summary_status = "skipped"
            log_event(
                task_id=task_id_value,
                event_name="summary_skipped",
                source_type=source_type,
                source_filename=source_filename,
                source_duration_seconds=round(duration_sec, 1),
                source_file_size_mb=source_file_size_mb,
                transcript_length=_text_len(note_transcript_text),
                stage="summary",
                success=True,
                metadata=event_metadata(
                    route=event_route,
                    reason=(
                        "deferred_to_visual_note"
                        if ctx.note_deferred_to_visual_note
                        else "transcript_only_mode"
                    ),
                ),
            )
            result = result_for_transcript_only(base_result)
            # The note step after the pipeline reads this: a deferred note is
            # still owed even if Claude has become unreachable since submission.
            result["note_deferred_to_visual_note"] = bool(ctx.note_deferred_to_visual_note)
            # The caller asked for the transcript only (skip_summary). The note
            # step after the pipeline must not write one anyway (found
            # 2026-10-13: it asked only whether Claude was reachable).
            result["note_declined"] = truthy(ctx.skip_summary)
            result = _attach_result_artifacts(task_id_value, result)
            result = _finalize_result_storage(ctx, result)
            upsert_job(
                task_id=task_id_value,
                status="completed",
                stage="done",
                progress=100,
                result=result,
                summary_status=summary_status,
            )
            _log_task_completed(
                task_id=task_id_value,
                started_at=task_started_at,
                final_status="completed",
                source_type=source_type,
                source_filename=source_filename,
                source_duration_seconds=round(duration_sec, 1),
                source_file_size_mb=source_file_size_mb,
                transcript_length=_text_len(transcript_text),
                summary_length=0,
                summary_status=summary_status,
                lark_requested=do_lark,
                lark_success=None,
                stt_provider=stt_provider_value,
                stt_provider_labeler=stt_provider_label,
                completion_reason="summary_skipped",
            )
            _enforce_history_retention(ctx)
            yield _sse({"stage": "done", "progress": 100, "result": result})
            return

        # ── Stage 3: AI summarization ──────────────────────
        current_stage = "summary"
        if ctx.on_note_started is not None:
            ctx.on_note_started()
        upsert_job(task_id=task_id_value, status="running", stage="summary", progress=62)
        yield _sse({"stage": "summary", "progress": 62})

        summary_error: str | None = None
        summary_result = None
        note_mode_plan: dict[str, Any] = {}
        summary_started_at = time.perf_counter()

        def text_written(written_result: Any, written_md: str) -> None:
            nonlocal summary_result, summary_md, summary_status
            summary_result, summary_md, summary_status = written_result, written_md, "completed"

        try:
            note = await _write_text_note(
                ctx, note_transcript_text=note_transcript_text, note_segments_payload=note_segments_payload,
                speaker_payload=speaker_payload, base_result=base_result, in_path=in_path,
                duration_sec=duration_sec, summary_started_at=summary_started_at,
                on_text_written=text_written,
            )
            summary_md = note.markdown
        except Exception as exc:
            logger.warning("AI summarization failed: %s", exc)
            summary_error = friendly_error_message(exc)
            summary_md = ""
            summary_status = "failed"
            summary_elapsed_sec = time.perf_counter() - summary_started_at
            log_event(
                task_id=task_id_value,
                event_name="summary_failed",
                source_type=source_type,
                source_filename=source_filename,
                source_duration_seconds=round(duration_sec, 1),
                source_file_size_mb=source_file_size_mb,
                transcript_length=_text_len(transcript_text),
                stage="summary",
                duration_seconds=round(summary_elapsed_sec, 3),
                success=False,
                error_reason=summary_error,
                metadata=event_metadata(
                    route=event_route,
                    ai_provider=(ai_provider or "").strip() or None,
                    ai_model=(ai_model or "").strip() or None,
                    requested_note_mode=note_mode_plan.get("requested_note_mode") or (note_mode or "").strip() or None,
                    raw_error=str(exc),
                    note_generation_transcript_source=base_result.get("note_generation_transcript_source"),
                    **{key: value for key, value in note_mode_plan.items() if key.startswith("note_mode_plan_")},
                ),
            )
            result = result_for_summary_failure(base_result, summary_error)
            result.update({key: value for key, value in note_mode_plan.items() if key.startswith("note_mode_plan_")})
            result = _attach_result_artifacts(task_id_value, result)
            result = _finalize_result_storage(ctx, result)
            upsert_job(
                task_id=task_id_value,
                status="completed",
                stage="done",
                progress=100,
                result=result,
                summary_status=summary_status,
                error_reason=summary_error,
            )
            _log_task_completed(
                task_id=task_id_value,
                started_at=task_started_at,
                final_status="completed",
                source_type=source_type,
                source_filename=source_filename,
                source_duration_seconds=round(duration_sec, 1),
                source_file_size_mb=source_file_size_mb,
                transcript_length=_text_len(note_transcript_text),
                summary_length=0,
                summary_status=summary_status,
                lark_requested=do_lark,
                lark_success=False if do_lark else None,
                stt_provider=stt_provider_value,
                stt_provider_labeler=stt_provider_label,
                completion_reason="summary_failed",
            )
            _enforce_history_retention(ctx)
            yield _sse({"stage": "done", "progress": 100, "result": result})
            return

        upsert_job(task_id=task_id_value, status="running", stage="summary", progress=88)
        yield _sse({"stage": "summary", "progress": 88})

        # ── Build result ───────────────────────────────────
        result = result_for_summary_success(
            base_result,
            summary_md,
            requested_note_mode=note_mode_plan.get("requested_note_mode") or (summary_result.requested_mode if summary_result is not None else None),
            resolved_note_mode=summary_result.resolved_mode if summary_result is not None else None,
            note_mode_chunk_count=summary_result.chunk_count if summary_result is not None else None,
            note_mode_segment_count=getattr(summary_result, "segment_count", None) if summary_result is not None else None,
            note_mode_evidence_count=getattr(summary_result, "evidence_count", None) if summary_result is not None else None,
            note_mode_chapter_count=getattr(summary_result, "chapter_count", None) if summary_result is not None else None,
            note_mode_important_evidence_count=getattr(summary_result, "important_evidence_count", None) if summary_result is not None else None,
            note_mode_covered_important_evidence_count=getattr(summary_result, "covered_important_evidence_count", None) if summary_result is not None else None,
            note_mode_coverage_missing_count=getattr(summary_result, "coverage_missing_count", None) if summary_result is not None else None,
            chapter_coverage=getattr(summary_result, "chapter_coverage", None) if summary_result is not None else None,
            note_mode_plan_reason=note_mode_plan.get("note_mode_plan_reason"),
            note_mode_plan_confidence=note_mode_plan.get("note_mode_plan_confidence"),
            note_mode_plan_warnings=note_mode_plan.get("note_mode_plan_warnings"),
            note_mode_plan_provider=note_mode_plan.get("note_mode_plan_provider"),
            note_mode_plan_model=note_mode_plan.get("note_mode_plan_model"),
            note_mode_plan_fallback=note_mode_plan.get("note_mode_plan_fallback"),
            note_mode_plan_error=note_mode_plan.get("note_mode_plan_error"),
            note_mode_plan_selected_mode=note_mode_plan.get("note_mode_plan_selected_mode"),
            prompt_preset=(prompt_preset or "").strip() or None,
            prompt_preset_label=(prompt_preset_label or "").strip() or None,
            deadline_hit=bool(getattr(summary_result, "deadline_hit", False)),
        )
        if ctx.note_fallback_reason:
            result.update({
                "note_written_by": "text_fallback",
                "summary_written_from": "text_fallback",
                "note_fallback_reason": ctx.note_fallback_reason,
            })
        summary_md = _attach_text_note_pictures(task_id_value, result, summary_md, note)

        # ── Stage 4: Lark export (optional) ───────────────
        if do_lark:
            current_stage = "export"
            yield _sse({"stage": "export", "progress": 90})
            lark_success = await export_note_to_lark(
                ctx,
                result=result,
                duration_sec=duration_sec,
                transcript_text=transcript_text,
                summary_md=summary_md,
            )

        # ── Done ───────────────────────────────────────────
        result = _attach_result_artifacts(task_id_value, _declared_generated(result))
        result = _finalize_result_storage(ctx, result)
        _log_task_completed(
            task_id=task_id_value,
            started_at=task_started_at,
            final_status="completed",
            source_type=source_type,
            source_filename=source_filename,
            source_duration_seconds=round(duration_sec, 1) if duration_sec is not None else None,
            source_file_size_mb=source_file_size_mb,
            transcript_length=_text_len(transcript_text),
            summary_length=_text_len(summary_md),
            summary_status=summary_status,
            lark_requested=do_lark,
            lark_success=lark_success,
            stt_provider=stt_provider_value,
            stt_provider_labeler=stt_provider_label,
        )
        upsert_job(
            task_id=task_id_value,
            status="completed",
            stage="done",
            progress=100,
            result=result,
            summary_status=summary_status,
        )
        from backend.core import review_page

        # After the row is saved, so the page carries the Feishu link the
        # export just wrote (2026-12-02; it used to publish too early).
        review_page.schedule_after_export(task_id_value, bool(lark_success))
        _enforce_history_retention(ctx)
        yield _sse({"stage": "done", "progress": 100, "result": result})

    except asyncio.CancelledError:
        report_cancelled(
            TerminalReport(
                ctx=ctx,
                current_stage=current_stage,
                stt_process=stt_run.process,
                duration_sec=duration_sec,
                duration_estimate_sec=duration_estimate_sec,
                transcript_text=transcript_text,
                summary_md=summary_md,
                summary_status=summary_status,
                lark_success=lark_success,
            )
        )
        raise
    except Exception as exc:
        friendly_error = report_failed(
            TerminalReport(
                ctx=ctx,
                current_stage=current_stage,
                stt_process=stt_run.process,
                duration_sec=duration_sec,
                duration_estimate_sec=duration_estimate_sec,
                transcript_text=transcript_text,
                summary_md=summary_md,
                summary_status=summary_status,
                lark_success=lark_success,
            ),
            exc,
        )
        yield _sse({"stage": "error", "progress": 0, "error": friendly_error,
                    "diagnosis": diagnose_error(friendly_error, source_type=ctx.source_type)})
    finally:
        # A job that ends any other way than by taking the cut video (cancelled,
        # failed) stops the render it started instead of leaving it running.
        if prepare_watch is not None and pending_video is not None and not pending_video.done():
            prepare_watch.cancel()
        elif prepare_watch is not None and current_stage == "prepare_media":
            prepare_watch.cancel()
        if pending_playback is not None:
            pending_playback.stop()
        if stt_run.process is not None and stt_run.process.is_alive():
            terminate_process(stt_run.process)
        if stt_run.queue is not None:
            try:
                stt_run.queue.close()
                stt_run.queue.join_thread()
            except Exception:
                pass
        shutil.rmtree(td, ignore_errors=True)


async def execute_media_job(ctx: MediaJobContext) -> None:
    """Drain the pipeline stream into the job event hub."""
    hub = ctx.job_events
    if hub is None:
        raise RuntimeError("Media job context is missing an event hub")
    terminal_sent = False
    try:
        async for chunk in _stream_media_job(ctx):
            event = event_from_sse_chunk(chunk)
            if event is None:
                continue
            if JobEventHub.is_terminal(event):
                terminal_sent = True
            await hub.publish(ctx.task_id_value, event)
    except asyncio.CancelledError:
        terminal_sent = True
        await hub.publish(
            ctx.task_id_value,
            {"stage": "error", "progress": 0, "error": "Task cancelled"},
        )
    except Exception as exc:
        logger.exception("Background processing failed")
        await hub.publish(
            ctx.task_id_value,
            {"stage": "error", "progress": 0, "error": str(exc)},
        )
    finally:
        if not terminal_sent:
            job = get_job(ctx.task_id_value)
            if job and job.get("status") in {"completed", "failed", "cancelled"}:
                await hub.publish(ctx.task_id_value, JobEventHub.event_from_job(job))
