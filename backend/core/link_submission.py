"""Video-link intake, shared by the link route and the Agent API: resolve a user-submitted share text or
video link on this machine, download it, and run the local pipeline.

Functionally local: no accounts, quota, or rate limits; the download worker
runs on ``local_job_runtime.JOB_EVENTS`` — the same hub the local read (SSE)
and cancel routes use — so resolving, downloading, processing, and cancelling
share one hub. Douyin links are fetched through the third-party ``miuistore``
resolver, always, and through Douyin's own share page when that fails (see
``video_source._resolve_douyin``). The browser login
(``cookies_from_browser``) comes from the request, else the remembered
``video_cookies_browser``
preference, else ``YT_DLP_COOKIES_FROM_BROWSER``. YouTube caption
downloads reuse the local transcript summarize core in-process instead of the
hosted HTTP self-call.

Classification note: this router is ``local_ready``. It composes local source
resolution and local policies into the shared media worker without importing
hosted account, quota, cloud-STT, or desktop-sync modules.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException

from backend.core.event_context import event_metadata
from backend.core.event_logger import log_event
from backend.core import task_steps, task_stop, youtube_verification
from backend.core.job_store import (
    get_job, list_jobs, progress_message_metadata, reopen_job, update_job_metadata, upsert_job,
)
from backend.core.local_entry_guards import CancellationGate, claim_task_id
from backend.core.local_config import ALLOWED_COOKIE_BROWSERS, get_preference, normalize_cookie_browser
from backend.core.local_error_diagnostics import diagnose_error
from backend.core.local_job_runtime import JOB_EVENTS
from backend.core.media_intake import (
    TRANSCRIPT_SUFFIXES,
    adopt_source_file,
    path_size_mb,
)
from backend.core.media_preflight import MediaPreflightError, preflight_media_file, video_undecodable
from backend.core.queue_options import _queue_options_from_mapping
from backend.core.local_config import saved_choices
from backend.core.runtime_env import truthy
from backend.core.storage_paths import _video_source_storage_dir, find_source_file
from backend.core.title_display import display_title_for_user
from backend.core.video_source import (
    DOUYIN_IMAGE_POST_MESSAGE,
    DOUYIN_PAID_MESSAGE,
    SavedVideoSource,
    VideoSourceProgress,
    display_title_for_source_input,
    download_video_source,
    extra_urls_ignored,
    extract_first_url,
    is_douyin_image_post,
    is_douyin_url,
    normalize_source_link,
)
from backend.core.task_detail_core import job_title
from backend.core.task_flow import RESTART_RESUMED_KEY, run_pipeline_then_note
from backend.core.transcript_parser import parse_transcript_file, utf16_without_mark
from backend.core.transcript_note import (
    export_stored_note,
    note_from_stored_transcript,
    stored_resume_point,
    summarize_transcript_source,
    transcript_read,
)
from backend.core.task_queue import _start_behind_queue, wait_for_queue_turn
from backend.core.task_submission import _effective_duration_limit, _local_media_job_context


_ROUTE = "/video-sources/jobs"
_ALLOWED_COOKIE_BROWSERS = ALLOWED_COOKIE_BROWSERS
EXTRA_URLS_WARNING = "分享文本里有多个链接，只处理了第一个支持的链接；其余链接请分别提交。"

# Link downloads skip the transcription queue (they compete with nothing it
# protects), so without a cap a batch of links all downloaded at once, each
# holding a thread of the default pool the rest of the server shares. They get
# a small pool of their own and at most this many run together.
_MAX_CONCURRENT_LINK_DOWNLOADS = 2
_DOWNLOAD_EXECUTOR = ThreadPoolExecutor(
    max_workers=_MAX_CONCURRENT_LINK_DOWNLOADS, thread_name_prefix="fluentflow-link-download"
)
_download_slots: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]] = {}


def _download_slot() -> asyncio.Semaphore:
    """The link-download semaphore of the running event loop (tests run
    several loops; a semaphore must not be shared between them)."""
    loop = asyncio.get_running_loop()
    entry = _download_slots.get(id(loop))
    if entry is None or entry[0] is not loop:
        entry = (loop, asyncio.Semaphore(_MAX_CONCURRENT_LINK_DOWNLOADS))
        _download_slots[id(loop)] = entry
    return entry[1]


# A download reports every megabyte. Writing each report to the database and
# fanning it out to every subscriber is more work than the download itself on
# a fast connection, so reports go out at most this often — unless the
# percentage moved by this much, or the stage changed, or it is the last one.
_PROGRESS_PUBLISH_INTERVAL_SECONDS = 2.0
_PROGRESS_PUBLISH_PERCENT_STEP = 5.0


def _friendly_error(error: Any, diagnosis: dict[str, Any] | None = None) -> str:
    return str((diagnosis or diagnose_error(error)).get("detail") or "").strip() or str(error)


def _video_cookies_browser(options: dict[str, Any]) -> str | None:
    """The browser whose login yt-dlp reads: the request's choice, else the
    remembered preference. None leaves yt-dlp to the environment variable.
    Only a known browser name is ever passed to --cookies-from-browser."""
    requested = normalize_cookie_browser((options or {}).get("cookies_from_browser"))
    if requested:
        return requested
    remembered = normalize_cookie_browser(get_preference("video_cookies_browser"))
    return remembered or None


def _video_source_progress_value(progress: VideoSourceProgress) -> float:
    if progress.stage == "resolving":
        return float(progress.percent or 8)
    if progress.stage == "downloading":
        pct = progress.percent if progress.percent is not None else 0
        return 10 + max(0, min(100, float(pct))) * 0.45
    if progress.stage == "saving":
        return 58
    return 0


def _public_video_source_metadata(saved: SavedVideoSource) -> dict[str, Any]:
    return {
        "provider": saved.provider,
        "media_type": saved.media_type or "video",
        "source_url": saved.source_url,
        "duration_seconds": saved.duration_seconds,
        "estimated_size_bytes": saved.estimated_size_bytes,
        "video_id": saved.video_id,
        "raw_title": saved.raw_title or saved.title,
        "display_title": saved.display_title or display_title_for_user(saved.title, saved.filename),
        "title": saved.title,
        "filename": saved.filename,
        # The task's own copy: the download is handed over to the task.
        "file_path": saved.file_path,
        "metadata_path": saved.metadata_path,
        "size_bytes": saved.size_bytes,
        "downloaded_at": saved.downloaded_at,
        "asset_strategy": saved.asset_strategy,
        "resolution_trace": saved.resolution_trace,
    }


async def _run_local_video_source_job(
    *,
    task_id: str,
    input_text: str,
    title: str | None,
    options: dict[str, str],
    client_id: Optional[str],
    gate: CancellationGate,
    route: str = _ROUTE,
    previous: Any = None,
    done: asyncio.Event | None = None,
) -> None:
    """Download the source, then run the local pipeline — all on the local hub.

    Runs under ``run_worker_with_terminal_state``: this body handles the
    failures it can describe well (resolution, size, preflight); anything that
    escapes — including cancellation — still ends in a terminal state.

    ``previous`` and ``done`` are this job's link in the serial chain. The
    download goes ahead at once — it is network, and competes with nothing the
    chain protects — and the pipeline waits its turn behind whatever is already
    transcribing. ``done`` is set however this ends, so the job behind it is
    never left waiting.
    """
    link_done = done if done is not None else asyncio.Event()
    stopped = False
    try:
        await _download_then_process(
            task_id=task_id,
            input_text=input_text,
            title=title,
            options=options,
            client_id=client_id,
            gate=gate,
            route=route,
            previous=previous,
            done=link_done,
        )
    except asyncio.CancelledError:
        stopped = True
        raise
    finally:
        link_done.set()
        # Ended without the pipeline (download failed, download only, a note
        # from captions), whose own end clears it otherwise: the run a restart
        # carried on is over. Cleared before the steps are closed, so nothing
        # reads a task whose every step ended as still saying it was resumed
        # (the steps are closed off the event loop, so that check can land
        # between two of those writes).
        update_job_metadata(task_id, {RESTART_RESUMED_KEY: None})
        # However the download ended, no step of it is left open.
        await task_steps.close_open_off_loop(task_id, stopped=stopped or task_stop.requested(task_id))


def _progress_throttle() -> Any:
    """Decide which download reports are worth persisting and publishing."""
    last = {"at": 0.0, "percent": None, "stage": None}

    def should_publish(progress: VideoSourceProgress) -> bool:
        percent = progress.percent
        finished = (
            (percent is not None and percent >= 100)
            or (progress.total_bytes and progress.loaded_bytes == progress.total_bytes)
        )
        now = time.monotonic()
        due = (
            finished
            or progress.stage != last["stage"]
            or now - last["at"] >= _PROGRESS_PUBLISH_INTERVAL_SECONDS
            or (
                percent is not None
                and (last["percent"] is None or percent - last["percent"] >= _PROGRESS_PUBLISH_PERCENT_STEP)
            )
        )
        if due:
            last.update(at=now, percent=percent, stage=progress.stage)
        return due

    return should_publish


@dataclass(frozen=True)
class _LinkTask:
    """What every step of one link download needs to know about its task."""

    task_id: str
    input_text: str
    title: str | None
    options: dict[str, str]
    client_id: Optional[str]
    gate: CancellationGate
    route: str


@dataclass(frozen=True)
class _Downloaded:
    """The downloaded file, already the task's own copy, and what the task
    records about it."""

    saved: SavedVideoSource
    target_path: Path
    suffix: str
    source_file_size_mb: float | None
    media_type: str
    source_type: str
    raw_title: str
    display_title: str


async def _download_then_process(
    *,
    task_id: str,
    input_text: str,
    title: str | None,
    options: dict[str, str],
    client_id: Optional[str],
    gate: CancellationGate,
    route: str,
    previous: Any,
    done: asyncio.Event,
) -> None:
    """Fetch the link, record the file, then end the task one of three ways:
    download only, a note from captions, or the transcription pipeline."""
    job = _LinkTask(task_id, input_text, title, options, client_id, gate, route)
    if not (await task_steps.steps_of_off_loop([task_id])).get(task_id):
        await task_steps.plan_off_loop(task_id)
    await task_steps.start_off_loop(task_id, task_steps.FETCH)

    download_only = download_only_requested(options)
    try:
        saved = await _fetch_link(job, download_only=download_only)
    except Exception as exc:
        resolution_trace = getattr(exc, "resolution_trace", None)
        await _record_fetch_failure(
            job,
            "video_source",
            exc,
            video_source={"resolution_trace": resolution_trace} if resolution_trace else None,
        )
        return

    downloaded = _record_downloaded(job, saved)
    if download_only:
        await _finish_download_only(task_id, client_id, downloaded.target_path)
        return

    await JOB_EVENTS.publish(task_id, {"stage": "queued", "progress": 0})
    if downloaded.media_type == "transcript":
        # Captions: nothing to transcribe, so the place in line passes on
        # while the text model writes the note (``task_queue._ChainLink``).
        done.set()
        await _note_from_captions(job, downloaded)
        return
    await _hand_to_pipeline(job, downloaded, previous=previous, done=done)


def _download_progress_reporter(job: _LinkTask, loop: asyncio.AbstractEventLoop) -> Any:
    """The ``on_progress`` callback for one download: throttled reports are
    persisted on the task and published on the hub."""
    should_publish = _progress_throttle()

    def on_progress(progress: VideoSourceProgress) -> None:
        # Runs in the executor thread: persist, then publish thread-safely.
        # After cancellation the download thread cannot be killed and keeps
        # calling this; the gate keeps it from resurrecting the job state.
        if job.gate.closed:
            return
        if not should_publish(progress):
            return
        progress_value = _video_source_progress_value(progress)
        upsert_job(
            task_id=job.task_id,
            status="running",
            client_id=job.client_id,
            stage=progress.stage,
            progress=progress_value,
            # Download text is progress, not the note's state: summary_status
            # carries only note statuses, and readers get this line as the
            # job's top-level progress_message while this stage lasts.
            metadata=event_metadata(
                route=job.route,
                queue_options=job.options,
                **progress_message_metadata(progress.message, progress.stage),
                video_source_progress={
                    "message": progress.message,
                    "percent": progress.percent,
                    "loaded_bytes": progress.loaded_bytes,
                    "total_bytes": progress.total_bytes,
                    "speed_bps": progress.speed_bps,
                    "eta_seconds": progress.eta_seconds,
                },
            ),
        )
        asyncio.run_coroutine_threadsafe(
            JOB_EVENTS.publish(
                job.task_id,
                {
                    "stage": progress.stage,
                    "progress": progress_value,
                    "message": progress.message,
                    "percent": progress.percent,
                    "loaded_bytes": progress.loaded_bytes,
                    "total_bytes": progress.total_bytes,
                    "speed_bps": progress.speed_bps,
                    "eta_seconds": progress.eta_seconds,
                },
            ),
            loop,
        )

    return on_progress


async def _fetch_link(job: _LinkTask, *, download_only: bool) -> SavedVideoSource:
    """Download the link in the link-download pool, at most
    ``_MAX_CONCURRENT_LINK_DOWNLOADS`` at once, reporting progress. The file is
    handed straight to the task (``adopt_source_file``). Raises what the
    download raises."""
    loop = asyncio.get_running_loop()
    on_progress = _download_progress_reporter(job, loop)
    cookies_browser = _video_cookies_browser(job.options)
    duration_limit = _effective_duration_limit(job.options.get("duration_limit_seconds"))
    slot = _download_slot()
    if slot.locked():
        on_progress(VideoSourceProgress(
            stage="resolving", message="等待前面的链接下载完成", percent=2,
        ))
    async with slot:
        return await loop.run_in_executor(
            _DOWNLOAD_EXECUTOR,
            lambda: download_video_source(
                job.input_text,
                title=job.title,
                video_dir=_video_source_storage_dir(),
                on_progress=on_progress,
                cookies_from_browser=cookies_browser,
                duration_limit_seconds=duration_limit,
                cancellation_event=job.gate.cancellation_event,
                deliver=lambda downloaded: adopt_source_file(
                    job.task_id, downloaded.suffix or ".mp4", downloaded
                ),
                video_only=download_only,
            ),
        )


async def _record_fetch_failure(
    job: _LinkTask, stage: str, error: Exception | str, **extra_metadata: Any
) -> None:
    """End the task as failed at ``stage``: the fetch step, the event log, the
    task record and the hub all get the same friendly reason."""
    diagnosis = diagnose_error(error)
    friendly_error = _friendly_error(error, diagnosis)
    await task_steps.finish_off_loop(job.task_id, task_steps.FETCH, task_steps.FAILED, friendly_error)
    log_event(
        task_id=job.task_id,
        event_name="task_failed",
        source_type="video",
        source_filename=job.title or (job.input_text[:80] if job.input_text else "video link"),
        stage=stage,
        success=False,
        error_reason=friendly_error,
        metadata=event_metadata(
            route=job.route,
            queue_options=job.options,
            raw_error=str(error),
            **extra_metadata,
        ),
    )
    upsert_job(
        task_id=job.task_id,
        status="failed",
        client_id=job.client_id,
        stage=stage,
        progress=100,
        error_reason=friendly_error,
    )
    await JOB_EVENTS.publish(
        job.task_id, {"stage": "error", "progress": 100, "error": friendly_error}
    )
    if diagnosis.get("code") == "youtube_bot_check" and not job.gate.cancellation_event.is_set():
        await asyncio.to_thread(
            youtube_verification.offer, extract_first_url(job.input_text) or "", _video_cookies_browser(job.options),
        )


def _record_downloaded(job: _LinkTask, saved: SavedVideoSource) -> _Downloaded:
    """Log the download and mark the task queued with the file's details."""
    # Already the task's own copy: the downloader handed it over.
    target_path = Path(saved.file_path)
    media_type = saved.media_type or "video"
    downloaded = _Downloaded(
        saved=saved,
        target_path=target_path,
        suffix=target_path.suffix or Path(saved.filename).suffix or ".mp4",
        source_file_size_mb=path_size_mb(target_path),
        media_type=media_type,
        source_type="transcript_file" if media_type == "transcript" else "video",
        raw_title=saved.raw_title or saved.title,
        display_title=saved.display_title or display_title_for_user(saved.title, saved.filename),
    )
    metadata = event_metadata(
        route=job.route,
        queue_options=job.options,
        source_path=str(target_path),
        raw_title=downloaded.raw_title,
        display_title=downloaded.display_title,
        video_source=_public_video_source_metadata(saved),
        asset_strategy=saved.asset_strategy,
    )
    log_event(
        task_id=job.task_id,
        event_name="video_source_downloaded",
        source_type=downloaded.source_type,
        source_filename=saved.filename,
        source_file_size_mb=downloaded.source_file_size_mb,
        stage="queued",
        success=True,
        metadata=metadata,
    )
    upsert_job(
        task_id=job.task_id,
        status="queued",
        client_id=job.client_id,
        stage="queued",
        progress=0,
        source_type=downloaded.source_type,
        source_filename=saved.filename,
        source_file_size_mb=downloaded.source_file_size_mb,
        metadata=metadata,
    )
    return downloaded


async def _note_from_captions(job: _LinkTask, downloaded: _Downloaded) -> None:
    await _note_from_caption_file(job, downloaded.target_path, downloaded.saved.filename)


def _readable_captions(raw: bytes, filename: str) -> bool:
    """Whether the captions read as text (``summarize_transcript_source``
    refuses the rest, and the fetch then fails with its reason)."""
    try:
        return not utf16_without_mark(raw) and bool(parse_transcript_file(raw, filename).text.strip())
    except Exception:  # noqa: BLE001 - refused with its reason below
        return False


async def _note_from_caption_file(job: _LinkTask, path: Path, filename: str) -> None:
    """A caption track is summarised like an uploaded transcript; nothing is
    transcribed, corrected, cut, compressed or exported."""
    task_id, client_id, options = job.task_id, job.client_id, job.options
    try:
        raw = await asyncio.to_thread(path.read_bytes)
        if _readable_captions(raw, filename):
            # The captions are read: the fetch is done and the note is its own
            # step, as for a subtitle file by path. Left open until the note
            # was written, a stop during the note carried the task on from the
            # fetch, and reading the captions again put back the transcript
            # the user had edited since (second review of decision 6.95).
            await transcript_read(task_id, note=not truthy(str(options.get("skip_summary") or "")))
        result = await summarize_transcript_source(
            raw=raw,
            filename=filename,
            client_id=client_id,
            task_id=task_id,
            ai_provider=options.get("ai_provider"),
            ai_model=options.get("ai_model"),
            note_mode=options.get("note_mode"),
            skip_summary=options.get("skip_summary"),
            system_prompt=options.get("system_prompt"),
            prompt_preset=options.get("prompt_preset"),
            prompt_preset_label=options.get("prompt_preset_label"),
            route=job.route,
        )
    except HTTPException as exc:
        await _record_fetch_failure(job, "transcript_parse", str(exc.detail))
        return
    except Exception as exc:
        await _record_fetch_failure(job, "summary", exc)
        return
    await task_steps.finish_off_loop(task_id, task_steps.FETCH, task_steps.DONE)
    await task_steps.settle_off_loop(
        task_id, task_steps.NOTE, task_steps.note_outcome(get_job(task_id, client_id=client_id)),
    )
    await task_steps.skip_open_off_loop(task_id)
    await JOB_EVENTS.publish(task_id, {"stage": "done", "progress": 100, "result": result})


async def _hand_to_pipeline(
    job: _LinkTask, downloaded: _Downloaded, *, previous: Any, done: asyncio.Event
) -> None:
    """Check the file can be transcribed, build the task's context, then wait
    for the queue and run the pipeline from transcription."""
    task_id, client_id, options = job.task_id, job.client_id, job.options
    target_path = downloaded.target_path
    try:
        media_preflight = await asyncio.to_thread(preflight_media_file, target_path)
    except MediaPreflightError as exc:
        error, code = await asyncio.to_thread(downloaded_file_refusal, exc, job.input_text, target_path)
        await _record_fetch_failure(
            job,
            "import",
            error,
            media_preflight={"status": "rejected", "code": code, **exc.metadata},
        )
        return

    effective_duration_limit = _effective_duration_limit(options.get("duration_limit_seconds"))
    if effective_duration_limit is not None:
        options["duration_limit_seconds"] = str(effective_duration_limit)
    options.setdefault("title", downloaded.raw_title)
    ctx = _local_media_job_context(
        task_id=task_id,
        client_id=client_id,
        source_type=downloaded.source_type,
        source_filename=downloaded.saved.filename,
        raw_title=downloaded.raw_title,
        display_title=downloaded.display_title,
        suffix=downloaded.suffix,
        td=tempfile.mkdtemp(),
        in_path=target_path,
        content=b"",
        source_file_size_mb=downloaded.source_file_size_mb,
        duration_preflight_sec=media_preflight.duration_seconds,
        options=options,
        duration_limit_seconds=effective_duration_limit,
    )
    ctx.event_route = job.route
    await task_steps.finish_off_loop(task_id, task_steps.FETCH, task_steps.DONE)
    # The expensive part waits its turn; the download above did not have to.
    await wait_for_queue_turn(previous, task_id, client_id)
    await run_pipeline_then_note(done, ctx, start_at=task_steps.TRANSCRIBE)


def download_only_requested(options: dict[str, Any] | None) -> bool:
    """Whether a link task only fetches the video (``download_only``), with no
    transcription, cut or note after it."""
    return truthy(str((options or {}).get("download_only") or ""))


async def _finish_download_only(task_id: str, client_id: Optional[str], target_path: Path) -> None:
    """End a download-only task once its video is here: the video goes into the
    link's output folder (``output_folder.sync``, as for every link), every
    later step reads skipped, and the task is completed with
    ``result.download_only``, which the pages show as 已下载.

    It never waits in the transcription queue: there is nothing for it to wait
    for. No preflight either: the checks there are whether a recording can be
    transcribed, and a video without speech is still a fine download."""
    from backend.core import output_folder

    await task_steps.finish_off_loop(task_id, task_steps.FETCH, task_steps.DONE)
    await task_steps.skip_open_off_loop(task_id)
    upsert_job(task_id=task_id, status="running", client_id=client_id, stage="saving", progress=90,
               result={"download_only": True, "downloaded_file": str(target_path)})
    record = await asyncio.to_thread(output_folder.sync, task_id)
    job = get_job(task_id, client_id=client_id) or {}
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    result = dict(job.get("result") or {}) if isinstance(job.get("result"), dict) else {}
    kept = str(metadata.get("kept_original_path") or "").strip()
    if record and record.get("path"):
        # The folder holds only the video: no empty 过程文件 beside it.
        try:
            (Path(record["path"]) / output_folder.PROCESS_DIRNAME).rmdir()
        except OSError:
            pass
    result.update(download_only=True, downloaded_file=kept or str(target_path))
    upsert_job(task_id=task_id, status="completed", client_id=client_id, stage="done", progress=100, result=result)
    await JOB_EVENTS.publish(task_id, {"stage": "done", "progress": 100, "result": result})


_ACTIVE_STATUSES = frozenset({"queued", "running"})
DUPLICATE_LINK_MESSAGE = "这个链接已经处理过了。要再处理一次，请确认后重新提交。"


def _same_link_task(
    link: str | None, client_id: Optional[str], *, download_only: bool = False
) -> dict[str, Any] | None:
    """The task this link already has: an active one first, else a completed one.

    Failed and cancelled tasks never count, so a link that went wrong can always
    be submitted again. Compared on ``normalize_source_link``, so the same video
    shared twice with different tracking parameters is still the same link.
    A download-only task does not count for a full submission: it holds the
    video, not the transcript and note asked for now.
    """
    if not link:
        return None
    completed: dict[str, Any] | None = None
    for job in list_jobs(limit=None, client_id=client_id, include_result=False):
        metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
        stored = str(metadata.get("video_source_url") or "").strip()
        if not stored or normalize_source_link(stored) != link:
            continue
        stored_options = metadata.get("queue_options") if isinstance(metadata.get("queue_options"), dict) else {}
        if not download_only and download_only_requested(stored_options):
            continue
        status = str(job.get("status") or "")
        if status in _ACTIVE_STATUSES:
            return job
        if status == "completed" and completed is None:
            completed = job
    return completed


def _refuse_or_reuse_duplicate(
    input_text: str, client_id: Optional[str], *, allow_duplicate: bool, download_only: bool = False
) -> dict[str, Any] | None:
    """Answer a link FluentFlow already has, before anything is downloaded.

    Submitting one link twice used to download, transcribe and write the note
    twice and leave two identical records (measured 2026-10-08). A link still
    queued or running answers with that task (``duplicate_of_active``) — the
    caller wanted it processed and it is being processed. A link already done
    is refused with 409 ``duplicate_link`` unless the caller confirms with
    ``allow_duplicate``.
    """
    existing = _same_link_task(normalize_source_link(input_text), client_id, download_only=download_only)
    if existing is None:
        return None
    status = str(existing.get("status") or "")
    if status in _ACTIVE_STATUSES:
        return {**existing, "duplicate_of_active": True}
    if allow_duplicate:
        return None
    raise HTTPException(
        status_code=409,
        detail={
            "code": "duplicate_link",
            "existing_task_id": existing.get("task_id"),
            "existing_status": status,
            "message": DUPLICATE_LINK_MESSAGE,
        },
    )


def allow_duplicate_requested(payload: dict[str, Any] | None) -> bool:
    """``allow_duplicate`` at the top of the request or inside its options."""
    body = payload or {}
    options = body.get("options") if isinstance(body.get("options"), dict) else {}
    value = body.get("allow_duplicate", options.get("allow_duplicate"))
    if value is None:
        return False
    return value is True or truthy(str(value))


async def submit_video_source_job(
    *,
    input_text: str,
    title: str,
    raw_options: dict[str, Any],
    client_id: Optional[str],
    route: str = _ROUTE,
    bound_writer: str | None = None,
    extra_metadata: dict[str, Any] | None = None,
    allow_duplicate: bool = False,
) -> dict[str, Any]:
    """Validate, claim, persist, and start a video-source download job on the
    local hub. Shared by the video-source route and the local Agent API.

    A link already queued or running returns that task with
    ``duplicate_of_active: true`` instead of starting a second one; a link
    already completed is refused (409 ``duplicate_link``) unless
    ``allow_duplicate`` is true.
    """
    if not input_text:
        raise HTTPException(status_code=400, detail="缺少视频分享文本或视频链接")
    if len(input_text) > 4000:
        raise HTTPException(status_code=400, detail="分享文本过长")
    if await asyncio.to_thread(is_douyin_image_post, input_text):
        # Said at once: an image post has nothing to transcribe, and finding
        # out after the queue and the resolver cost the user minutes.
        raise HTTPException(status_code=400, detail=DOUYIN_IMAGE_POST_MESSAGE)
    duplicate = _refuse_or_reuse_duplicate(
        input_text, client_id, allow_duplicate=allow_duplicate,
        download_only=download_only_requested(raw_options),
    )
    if duplicate is not None:
        return duplicate

    # The saved choices filled in before the options are stored (decision 6.31).
    options = saved_choices(_queue_options_from_mapping(raw_options))
    # Only local preferences or an existing task can supply this internal argument.
    if bound_writer in ("codex", "claude"):
        options["link_note_writer"] = bound_writer
    task_id_value = claim_task_id(None, client_id=client_id)
    raw_title = title or display_title_for_source_input(input_text, input_text[:80])
    display_name = display_title_for_user(raw_title, raw_title)
    # The link itself, whole, so a retry fetches exactly this link; the preview
    # below is cut at 200 characters and can lose a link at the end of long
    # share text.
    source_url = extract_first_url(input_text)
    ignored_extra = extra_urls_ignored(input_text)
    link_metadata: dict[str, Any] = {}
    if source_url:
        link_metadata["video_source_url"] = source_url
    if title:
        link_metadata["video_source_title"] = title
    if ignored_extra:
        link_metadata["video_source_extra_urls_ignored"] = True
    metadata = event_metadata(
        route=route,
        queue_options=options,
        raw_title=raw_title,
        display_title=display_name,
        video_source_input_preview=input_text[:200],
        **link_metadata,
        **(extra_metadata or {}),
    )
    log_event(
        task_id=task_id_value,
        event_name="video_source_submitted",
        source_type="video_link",
        source_filename=display_name,
        stage="queued",
        success=True,
        metadata=metadata,
    )
    upsert_job(
        task_id=task_id_value,
        status="queued",
        client_id=client_id,
        stage="queued",
        progress=0,
        source_type="video_link",
        source_filename=display_name,
        metadata=metadata,
    )
    gate = CancellationGate()
    await _start_behind_queue(
        task_id=task_id_value,
        client_id=client_id,
        route=route,
        stage="video_source",
        gate=gate,
        chained_worker=lambda previous, done: _run_local_video_source_job(
            task_id=task_id_value,
            input_text=input_text,
            title=title or None,
            options=options,
            client_id=client_id,
            gate=gate,
            route=route,
            previous=previous,
            done=done,
        ),
    )
    return {
        "task_id": task_id_value,
        "status": "queued",
        "stage": "queued",
        "progress": 0,
        "source_type": "video_link",
        "source_filename": display_name,
        "metadata": metadata,
        "extra_urls_ignored": ignored_extra,
        **({"warning": EXTRA_URLS_WARNING} if ignored_extra else {}),
    }


def downloaded_file_refusal(exc: MediaPreflightError, input_text: str, path: Any) -> tuple[Any, str]:
    """What to tell the user about a downloaded file the checks refused.

    A Douyin file that opens but whose sound and picture both fail to decode
    is a paid video's encrypted copy (2026-10-28, 归芯: "文件可能已损坏" told
    the user nothing); said as that (owner, 2026-11-06). Sound alone failing
    is not enough: a damaged download can do that too (Codex push review)."""
    if (exc.code == "media_audio_unreadable" and is_douyin_url(extract_first_url(input_text or "") or "")
            and video_undecodable(path)):
        return DOUYIN_PAID_MESSAGE, "douyin_paid"
    return exc, exc.code


def list_link_jobs(limit: int = 50, client_id: str | None = None, *, include_agent: bool = False) -> list[dict[str, Any]]:
    """The tasks submitted as video links, newest first: the page's link list
    plus agent-submitted video links when requested.

    The rule is applied by the database, before the limit: keeping only the
    newest 200 tasks and filtering them here hid every link task older than
    that, and could not say whether more were left."""
    safe_limit = max(1, min(int(limit or 50), 200))
    return list_jobs(limit=safe_limit, client_id=client_id, route=_ROUTE,
                     or_agent_input_type="video_link" if include_agent else None)


def link_job_brief(job: dict[str, Any]) -> dict[str, Any]:
    """One link task as an agent's list shows it: which link, how far it got,
    and why it stopped. The note and the transcript stay behind get_task."""
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    return {
        "task_id": job.get("task_id"),
        # The one naming rule (the detail page, the package and refusals read
        # it too): a link still downloading has no result yet, and names itself
        # from the metadata it was submitted with.
        "title": job_title(job, result, metadata),
        "status": job.get("status"),
        "stage": job.get("stage"),
        "progress": job.get("progress"),
        "link": link_of(job) or None,
        "error": job.get("error_reason") or None,
        "created_at": job.get("created_at"),
    }


def link_of(job: dict[str, Any]) -> str:
    """The link a link task was submitted with ('' when it has none)."""
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    return str(metadata.get("video_source_url") or "").strip() or (
        extract_first_url(str(metadata.get("video_source_input_preview") or "")) or ""
    )


def captions_of(job: dict[str, Any]) -> Path | None:
    """The caption file a link task already holds as its source, or None when
    the task is not one whose link came with captions."""
    if str(job.get("source_type") or "") != "transcript_file" or not link_of(job):
        return None
    source = find_source_file(str(job.get("task_id") or ""))
    return source if source is not None and source.suffix.lower() in TRANSCRIPT_SUFFIXES else None


async def resume_captions_note(job: dict[str, Any], *, route: str, start_at: str = task_steps.FETCH) -> bool:
    """Carry on a link task whose captions are on disk, after a restart or a
    stop: the link is not fetched again and nothing is transcribed. Cut off
    before its transcript was stored, the note is written from the captions
    again, as when they arrived; at its note with the transcript stored, from
    that transcript, so what the user edited in it stays
    (``transcript_note.note_from_stored_transcript``); at its Feishu step (an
    agent's note whose export failed), only that note is exported
    (``transcript_note.stored_resume_point``)."""

    task_id = str(job.get("task_id") or "")
    client_id = job.get("client_id")
    source = captions_of(job)
    if source is None:
        raise FileNotFoundError("这个链接任务下载的字幕已不在，没法接着做；请重新提交链接。")
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    stored = metadata.get("queue_options")
    options = dict(stored) if isinstance(stored, dict) else {}
    filename = str(job.get("source_filename") or source.name)
    link = _LinkTask(task_id, link_of(job), None, options, client_id, CancellationGate(), route)
    resume_at = stored_resume_point(job, start_at)
    await task_steps.reopen_from_off_loop(task_id, resume_at)
    if not (resume_at != task_steps.FETCH and job.get("status") == "completed"):
        reopen_job(task_id)

    async def worker(_previous: Any, done: asyncio.Event) -> None:
        # Nothing is transcribed: the place in line passes on at once
        # (``task_queue._ChainLink``), as when the captions first arrived.
        done.set()
        stopped = False
        try:
            if resume_at == task_steps.FEISHU:
                await export_stored_note(task_id, client_id)
            elif resume_at == task_steps.NOTE:
                await task_steps.start_off_loop(task_id, task_steps.NOTE)
                result = await note_from_stored_transcript(task_id, client_id=client_id, options=options,
                                                           route=route)
                await task_steps.settle_off_loop(
                    task_id, task_steps.NOTE, task_steps.note_outcome(get_job(task_id, client_id=client_id)),
                )
                await task_steps.skip_open_off_loop(task_id)
                await JOB_EVENTS.publish(task_id, {"stage": "done", "progress": 100, "result": result})
            else:
                await task_steps.start_off_loop(task_id, task_steps.FETCH)
                await _note_from_caption_file(link, source, filename)
        except asyncio.CancelledError:
            stopped = True
            raise
        finally:
            done.set()
            # Cleared before the steps are closed: a task whose every step
            # ended must not still say it was carried on after a restart.
            update_job_metadata(task_id, {RESTART_RESUMED_KEY: None})
            await task_steps.close_open_off_loop(task_id, stopped=stopped or task_stop.requested(task_id))

    return await _start_behind_queue(task_id=task_id, client_id=client_id, route=route, stage="transcript_file",
                                     gate=link.gate, plan_steps=False, chained_worker=worker)


async def resume_link_download(job: dict[str, Any]) -> bool:
    """Fetch a link task's video again under the same task, and carry on from
    there (``task_actions.resume_task``): its download never finished."""
    task_id = str(job.get("task_id") or "")
    client_id = job.get("client_id")
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    link = link_of(job)
    if not link:
        raise FileNotFoundError("这个链接任务找不到原来的链接，没法接着做；请重新提交链接。")
    stored = metadata.get("queue_options")
    options = dict(stored) if isinstance(stored, dict) else {}
    # The browser whose login is read follows the settings now.
    options.pop("cookies_from_browser", None)
    title = str(metadata.get("video_source_title") or "").strip() or None
    gate = CancellationGate()
    return await _start_behind_queue(
        task_id=task_id,
        client_id=client_id,
        route=_ROUTE,
        stage="video_source",
        gate=gate,
        plan_steps=False,
        chained_worker=lambda previous, done: _run_local_video_source_job(
            task_id=task_id, input_text=link, title=title, options=options, client_id=client_id,
            gate=gate, route=_ROUTE, previous=previous, done=done,
        ),
    )
