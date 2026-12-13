"""What the local edition does to a recording on its own, without being asked.

The product decision behind this file (owner, 2026-08-12): choosing a video to
make a note from is one action, not three. So the local edition removes the
breath gaps, transcribes the shortened audio, and writes the note from that same
shortened file — and the old step that produced a note from the full recording's
transcript first is gone from this path. Nothing is left for the user to click in
the ordinary case.

Two consequences are worth stating plainly, because automation moved both of
them out of the user's hands:

- **Order matters, and cutting first is the reason nothing has to be remapped.**
  The transcript is made *from* the shortened audio, so its timestamps are that
  file's from the start. The page plays that file, the note quotes that file, the
  subtitles fit that file. The alternative order needs a mapping layer between
  every pair of surfaces, and a mapping that is wrong is invisible.
- **Cutting first can destroy words, so it is allowed to decline.** Whatever the
  cut removes, the transcript will never contain, and recovering it costs a whole
  re-transcription. ``debreath_job.prepare_cut_media`` therefore falls back to the
  recording whenever its own spot check says the cuts sit close to the speech, and
  on any failure at all. This module never turns that into a failed upload.

The note runs after the transcript is stored rather than inside the pipeline's own
note stage. That is a real seam and it is visible: the task reaches "completed"
with its transcript, and the note lands about a minute later while the result says
it is still being written. Folding it into the pipeline's progress would mean
either teaching the note job not to persist as it goes or rebuilding the pipeline's
note stage around it — both larger than this, and neither changes what the user
gets.

Both steps are switchable, because both spend something the user might not want
spent on a given machine: minutes of CPU, and Claude usage (the user's Anthropic
API key by default, the local Claude subscription only when
``FLUENTFLOW_VISUAL_NOTE_CHANNEL=subscription`` opts into it).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.core import compress_media, debreath_job, silence_cuts, visual_note_channel, visual_note_job
from backend.core import device_profile, model_usage, note_versions, output_folder, task_steps
from backend.core.task_watch import TaskWatch
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from backend.core.job_store import get_job, save_result_changes, upsert_job
from backend.core.local_keyframe_provider import extract_keyframes
from backend.core.storage_cleanup import is_managed_path
from backend.core.local_config import resolve_secret

logger = logging.getLogger(__name__)

CUT_FIRST_ENV = "FLUENTFLOW_LOCAL_CUT_FIRST"
AUTO_NOTE_ENV = "FLUENTFLOW_LOCAL_AUTO_NOTE"
SURVEY_FIRST_ENV = "FLUENTFLOW_SURVEY_FIRST"

_OFF = {"0", "false", "no", "off", "disabled"}


def _enabled(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() not in _OFF


def cut_first_enabled() -> bool:
    """Whether an upload gets its breath gaps removed before anything reads it.

    On by default. Off means the recording is transcribed as it is and the cut
    stays a button on the result page — which is what a machine without spare CPU,
    or somebody working on material they do not want touched, should set.
    """
    return _enabled(CUT_FIRST_ENV)


def survey_first_enabled() -> bool:
    """Whether the recording is transcribed as it is and cut afterwards, from a
    model's reading of the whole transcript (``survey_cut``), instead of cut by
    loudness before anything reads it.

    On by default. Off restores cutting first.
    """
    return cut_first_enabled() and _enabled(SURVEY_FIRST_ENV)


def auto_note_enabled() -> bool:
    """Whether Claude writes the note from the frames without being asked.

    On by default. It spends the user's own Anthropic API key, or the local
    Claude subscription when ``FLUENTFLOW_VISUAL_NOTE_CHANNEL=subscription``
    opts into it. Off does not stop notes: the pipeline's own note stage then
    writes the text note from the transcript when a text-model key exists (no
    key, no note), and the frame note stays a button on the result page.
    """
    return _enabled(AUTO_NOTE_ENV)


def preprocess_media(
    task_id: str, source: Path, watch: TaskWatch | None = None, audio_first: bool = False,
) -> debreath_job.PreparedCut | None:
    """The pipeline's media-preparation hook: cut the gaps, or hand back the file.

    Returning ``None`` when switched off leaves the pipeline exactly as it was.
    ``watch`` carries the task's progress out and its cancellation in.

    ``audio_first`` (transcribe the cut audio while the cut video renders) is off.
    Measured 2026-10-13 on a 58-minute 2560x1440 recording: run side by side,
    the software video encode took 25 minutes instead of about 9 alone, and the
    transcription of the 30-minute cut ran at 0.57x realtime instead of about
    0.15x, so the transcript was ready after 25 minutes instead of about 15. Both
    compete for the same CPU. It is worth measuring again once the video encode
    runs on the hardware encoder, which does not.
    """
    if not cut_first_enabled() or survey_first_enabled():
        return None
    from backend.core import agent_cut  # imports this module

    if agent_cut.cut_declined(get_job(task_id) or {}):
        return None
    path = Path(source)
    watch = watch or TaskWatch()
    audio_first = audio_first or device_profile.audio_first()
    prepared = debreath_job.prepare_cut_media(task_id, path, watch=watch, audio_first=audio_first)
    if prepared.video is not None:
        # The cut video is still rendering; what happens to it once it exists
        # (delivered beside the original) is decided then, off the same rules.
        video = prepared.video
        finished = _AFTER_RENDER.submit(lambda: _settled(video.result(), path, watch, task_id))
        return replace(prepared, video=finished)
    return _settled(prepared, path, watch, task_id)


# Waits on a background render and then delivers it; holds no lock of its own.
_AFTER_RENDER = ThreadPoolExecutor(max_workers=2, thread_name_prefix="debreath-deliver")


def _settled(
    prepared: debreath_job.PreparedCut, path: Path, watch: TaskWatch, task_id: str,
) -> debreath_job.PreparedCut:
    """What a finished cut means for the user's folder: the cut in the task's
    output folder beside the original, or, when the cut was declined, a
    compressed copy there (``output_folder``)."""
    # A recording inside FluentFlow's own storage came from an upload; one outside
    # it is a file in the user's folder, and that is the case with somewhere to
    # deliver to.
    if prepared.used and prepared.path.suffix.lower() == ".m4a" and prepared.state.get("video_render_failed"):
        # Only the cut audio came out of a video recording: not a stand-in for it.
        return prepared
    if prepared.used and not is_managed_path(path):
        return debreath_job.PreparedCut(
            path=prepared.path,
            used=prepared.used,
            state={**prepared.state, **output_folder.deliver_media(task_id, path, prepared.path, output_folder.CUT_LABEL)},
            artifacts=prepared.artifacts,
        )
    if not prepared.used and not is_managed_path(path) and not prepared.state.get("already_cut"):
        # The cut was declined, so nothing made the recording smaller; a
        # high-bitrate screen recording would stay gigabytes. A compressed copy
        # goes beside it; the original and the transcript are untouched.
        return debreath_job.PreparedCut(
            path=prepared.path,
            used=False,
            state={**prepared.state, **_compress_beside(path, watch, task_id)},
            artifacts=prepared.artifacts,
        )
    return prepared


def _compress_beside(path: Path, watch: TaskWatch, task_id: str, *, phase: str = "") -> dict[str, Any]:
    try:
        target = output_folder.media_target(task_id, path, output_folder.COMPRESSED_LABEL, ".mp4")
        folder = target.parent
    except (OSError, output_folder.OutputFolderError) as exc:
        logger.warning("no output folder for %s, compressing beside it: %s", path, exc)
        folder, target = None, None
    with watch.phase(phase or PHASE_COMPRESS, _duration_or_zero(path)):
        state = compress_media.compress_beside(path, runner=watch.runner, target=target)
    if folder is not None:
        state = {**state, "output_folder": str(folder)}
    # compress_beside keeps whatever goes wrong to itself; a cancelled task is
    # not one of its failures to report.
    watch.check()
    return state


def compress_original(task_id: str, client_id: str | None, watch: TaskWatch | None = None) -> dict[str, Any] | None:
    """A compressed copy of a high-bitrate recording, uncut, in its output folder.

    Owner, 2026-10-18: a recording above ``compress_media.MIN_SOURCE_BPS`` also
    gets a smaller copy of the whole thing, beside the cut one, at the picture
    quality the cut is already made at. The cut leaves out what the model
    judged empty; this keeps everything, small enough to keep instead of the
    original. FluentFlow still never touches the original.

    Blocking; runs once the cut is rendered and before the machine is handed to
    the next recording. Returns what was recorded, or None when it does not
    apply (an upload, an audio recording, a copy made already). Never raises.
    """
    job = get_job(task_id, client_id=client_id)
    result = dict((job or {}).get("result") or {})
    if not job or result.get("compressed_copy") or debreath_job.debreath_state(result).get("compressed"):
        return None
    try:
        source = debreath_job.resolve_source(task_id)
    except debreath_job.DebreathError:
        return None
    if is_managed_path(source) or source.suffix.lower() not in visual_note_job.VIDEO_SUFFIXES:
        return None
    watch = watch or TaskWatch()
    try:
        state = _compress_beside(source, watch, task_id, phase=PHASE_COMPRESS_UNCUT)
    except Exception as exc:  # noqa: BLE001 - the task's own results stand
        if watch.cancelled.is_set():
            return None
        logger.warning("compressed copy of %s not made: %s", source, exc)
        state = {"compressed": False, "compress_error": f"压缩版没做成（{exc}），原文件不受影响。"}
    save_result_changes(task_id, result, {**result, "compressed_copy": state}, client_id=client_id)
    return state


def _duration_or_zero(path: Path) -> float:
    try:
        return silence_cuts.media_duration_seconds(path)
    except Exception:  # noqa: BLE001 - no length only means no percentage
        return 0.0


PHASE_COMPRESS = "剪不动气口，另存一份压缩版"
PHASE_COMPRESS_UNCUT = "另存一份没剪气口的压缩版"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _patch_result(task_id: str, client_id: str | None, fields: dict[str, Any]) -> dict[str, Any] | None:
    job = get_job(task_id, client_id=client_id)
    if not job:
        return None
    before = dict(job.get("result") or {})
    return save_result_changes(task_id, before, {**before, **fields}, client_id=client_id)


def auto_note_will_run() -> bool:
    """Whether the automatic note will actually produce something.

    The switch being on is not enough. The note it writes is Claude reading the
    frames, and a machine with no Anthropic key and no subscription channel
    cannot do that — so on a fresh install the switch alone meant no note at
    all: the pipeline's own text note had been turned off to avoid writing two,
    and the visual one then refused.

    Asked before the job starts, because that is when the pipeline decides
    whether to write the text note itself. When this is False the user gets the
    text note from whichever provider they configured, which is a smaller thing
    than the visual note and says so, rather than nothing.
    """
    if not auto_note_enabled():
        return False
    return visual_note_channel.resolve_channel(
        resolve_secret(None, "anthropic_api_key")
    ).available


def note_is_wanted(task_id: str, client_id: str | None) -> bool:
    """Whether this finished task should get a note written for it now.

    A task the caller asked to leave without a note is left without one: the
    automation replaces the old note step, it does not override an instruction.
    """
    job = get_job(task_id, client_id=client_id)
    if not job or str(job.get("status") or "") != "completed":
        return False
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    if result.get("note_declined"):
        return False
    if str(result.get("summary_markdown") or "").strip():
        return False
    if not (result.get("transcript_text") or result.get("raw_segments")):
        return False
    # A task whose own text note was switched off at submission because the
    # frame note would follow is owed a note, whatever is reachable now. Asking
    # "can Claude run?" again here turned an expired login into a task with no
    # note, no error and no record; `write_note` falls back instead.
    if result.get("note_deferred_to_visual_note"):
        return True
    return auto_note_will_run()


def mark_note_running(task_id: str, client_id: str | None) -> None:
    """Say the note is on its way, so the page does not read as "no note".

    Without this the result carries the pipeline's skipped-note state and the
    editor says the note was skipped — which would be a plain lie for about a
    minute, and the kind that makes a user go looking for a button.
    """
    _patch_result(task_id, client_id, {
        "summary_skipped": False,
        "summary_status": "pending",
        "summary_error": None,
    })
    upsert_job(task_id=task_id, status="completed", stage="note", summary_status="pending")


@model_usage.works_for(task_steps.NOTE)
def write_note(
    task_id: str,
    client_id: str | None,
    *,
    on_local_work_done: Callable[[], None] | None = None,
    planned_ranges: list[Any] | None = None,
) -> None:
    """Write the task's note from the file the transcript came from.

    Blocking: run it in a thread. Failures are recorded on the result in the
    user's words and never raised at the caller — the transcript and the cut file
    are already theirs, and losing those to a note failure would be the worst
    possible trade.
    """
    from backend.core import link_note_writer
    selected = link_note_writer.selected(get_job(task_id, client_id=client_id))
    if not selected:
        channel = visual_note_channel.resolve_channel(resolve_secret(None, "anthropic_api_key"))
        if not channel.available:
            _write_text_note_instead(task_id, client_id, channel, on_local_work_done=on_local_work_done)
            return
    try:
        visual_note_job.claim(task_id)
    except visual_note_job.VisualNoteError:
        return
    try:
        overrides = {}
        if selected:
            channel, chat = link_note_writer.components(selected)
            overrides = dict(channel=channel, writer=channel.write, checker=(chat, channel.name), reviser=chat)
        visual_note_job.run_visual_note(
            task_id,
            client_id=client_id,
            api_key=None if selected else resolve_secret(None, "anthropic_api_key"),
            **overrides,
            claimed=True,
            replace_note=True,
            keyframe_extractor=extract_keyframes,
            on_local_work_done=on_local_work_done,
            trigger="auto",
            **({"planned_ranges": planned_ranges} if planned_ranges else {}),
        )
        upsert_job(task_id=task_id, status="completed", stage="done", summary_status="completed")
    except visual_note_job.VisualNoteError as exc:
        # The one place the automation has to speak to a user: the note did not
        # get written, and what to do about it. `visual_note` already carries the
        # same sentence; this puts it where the note is supposed to be.
        _patch_result(task_id, client_id, {
            "summary_status": "failed",
            "summary_error": f"{exc}",
            "summary_skipped": False,
        })
        upsert_job(task_id=task_id, status="completed", stage="done", summary_status="failed")
        logger.warning("automatic note failed for %s: %s", task_id, exc)
    except Exception as exc:  # noqa: BLE001 - a note must not take the task with it
        _patch_result(task_id, client_id, {
            "summary_status": "failed",
            "summary_error": f"笔记生成失败：{type(exc).__name__}: {exc}",
            "summary_skipped": False,
        })
        upsert_job(task_id=task_id, status="completed", stage="done", summary_status="failed")
        logger.exception("automatic note failed for %s", task_id)
    finally:
        visual_note_job.release(task_id)



def _write_text_note_instead(
    task_id: str,
    client_id: str | None,
    channel: Any,
    *,
    on_local_work_done: Callable[[], None] | None = None,
) -> None:
    """The frame note cannot run now (an expired Claude login, a removed key):
    write the text note with the configured model, or say why there is none.

    Never raises, for the same reason ``write_note`` does not.
    """
    from backend.core.ai_summarizer import summarize_transcript_with_metadata, text_model_name
    from backend.core.event_context import event_metadata
    from backend.core.event_logger import list_task_events, log_event
    from backend.core.local_entry_guards import local_ai_kwargs

    from backend.core import note_prompt
    from backend.core.result_artifacts import _attach_result_artifacts

    job = get_job(task_id, client_id=client_id) or {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    options = metadata.get("queue_options") if isinstance(metadata.get("queue_options"), dict) else {}

    def _option(name: str) -> str | None:
        return str(options.get(name) or "").strip() or None

    # The settings the user submitted with, exactly as the pipeline's own note
    # stage would have used them.
    kwargs = local_ai_kwargs(
        ai_provider=options.get("ai_provider"),
        ai_model=options.get("ai_model"),
        system_prompt=_option("system_prompt"),
        note_mode=_option("note_mode"),
    )
    reason = channel.unavailable_reason or "结合画面的笔记现在写不了。"
    falls_back = bool(kwargs.get("api_key"))
    # A notice only when the text model writes the note and nothing is the
    # user's to fix (owner, 2026-11-21: a missing Anthropic Key read as a red
    # failure beside a 16,903-character note); an expired login or no note at
    # all stays a failure (``visual_note_channel.unavailable_outcome``). The
    # submission may have recorded the same reason and outcome already; once
    # is enough for one task (task_submission._log_visual_note_unavailable).
    outcome = visual_note_channel.unavailable_outcome(channel, falls_back)
    already_noted = any(
        event.get("event_name") == "visual_note_unavailable"
        and event.get("error_reason") == channel.unavailable_reason
        and bool(event.get("success")) == outcome["success"]
        for event in list_task_events(task_id)
    )
    if not already_noted:
        log_event(
            task_id=task_id,
            event_name="visual_note_unavailable",
            source_type=str(job.get("source_type") or "") or None,
            stage="summary",
            success=outcome["success"],
            error_reason=reason,
            metadata=event_metadata(
                channel=channel.name,
                at="note_step",
                reason=outcome["reason"],
                fallback=outcome["fallback"],
            ),
        )
    if on_local_work_done is not None:
        on_local_work_done()  # nothing below uses this machine
    if not kwargs.get("api_key"):
        if str(result.get("summary_markdown") or "").strip():
            # A note is already there (the cut was changed after it was
            # written): it stays, and says it is about the cut before the
            # change, with how to get one for this cut (10-18 review, item 1).
            _patch_result(task_id, client_id, {
                "summary_status": "completed",
                note_versions.STALE_FIELD: note_versions.stale(
                    str(result.get("summary_markdown") or ""),
                    f"剪辑改过了，这篇笔记还是改之前那版剪辑写的（{reason}也没有填文本模型的 Key）。"
                    "让你的 agent 重写这篇笔记，就会按现在的剪辑写。",
                ),
                "summary_error": None,
            })
            upsert_job(task_id=task_id, status="completed", stage="done", summary_status="completed")
            return
        # No model at all is a setup the product offers ("转录照常进行，笔记可以交给
        # 你的 agent 来写"), not a failure: recorded as skipped, with the reason, so
        # the page says what to do instead of "failed, try again", which cannot help.
        _patch_result(task_id, client_id, {
            "summary_status": "skipped",
            "summary_skipped": True,
            "summary_skipped_reason": "no_model_key",
            "summary_skipped_message": f"{reason}也没有填文本模型的 Key，所以这次只出了转录稿。",
            "summary_error": None,
        })
        upsert_job(task_id=task_id, status="completed", stage="done", summary_status="skipped")
        return
    # The transcript every text-model note reads (``note_prompt``); the
    # rules and the series' correction documents come with the task id.
    note_input, speaker_labeled = note_prompt.transcript_for_note(result)
    try:
        summary = summarize_transcript_with_metadata(
            note_input, speaker_labeled=speaker_labeled, task_id=task_id, client_id=client_id, **kwargs
        )
        markdown = str(summary.markdown or "").strip()
        if not markdown:
            raise RuntimeError("模型没有返回内容")
    except Exception as exc:  # noqa: BLE001 - a note must not take the task with it
        error = f"{reason}改用文本模型写笔记也没成功：{exc}"
        _patch_result(task_id, client_id, {
            "summary_status": "failed",
            "summary_error": error,
            "summary_skipped": False,
        })
        upsert_job(task_id=task_id, status="completed", stage="done", summary_status="failed")
        # The notice above says the text model writes the note; without this
        # the event log ended on it, green, for a task with no note (second
        # review, 2026-11-26).
        log_event(
            task_id=task_id,
            event_name="summary_failed",
            source_type=str(job.get("source_type") or "") or None,
            stage="summary",
            success=False,
            error_reason=error,
            metadata=event_metadata(
                at="note_step",
                fallback="text_note",
                ai_provider=kwargs.get("provider"),
                ai_model=kwargs.get("model"),
                raw_error=str(exc),
            ),
        )
        logger.warning("text-note fallback failed for %s: %s", task_id, exc)
        return
    fields: dict[str, Any] = {
        "summary_markdown": markdown,
        "summary_status": "completed",
        "summary_error": None,
        "summary_skipped": False,
        "note_written_by": note_prompt.TEXT_FALLBACK,
        "summary_written_from": note_prompt.TEXT_FALLBACK,
        "note_fallback_reason": reason,
        # Which text model, for the editor's 笔记说明: "a text model" alone
        # did not say whose.
        "note_text_model": text_model_name(**kwargs),
        "deadline_hit": bool(getattr(summary, "deadline_hit", False)),
        "prompt_preset": _option("prompt_preset"),
        "prompt_preset_label": _option("prompt_preset_label"),
    }
    for field, attribute in (("requested_note_mode", "requested_mode"), ("resolved_note_mode", "resolved_mode")):
        value = getattr(summary, attribute, None)
        if value:
            fields[field] = value
    note_versions.declare(fields, note_versions.GENERATED)
    latest = get_job(task_id, client_id=client_id)
    if latest:
        before = dict(latest.get("result") or {})
        next_result = {**before, **fields}
        # The note this replaces (a hand-edited one, an agent's) stays
        # restorable, as when Claude rewrites it (10-18 review, item 1).
        next_result["visual_note"] = visual_note_job.record_replaced_note(before, replaced_by=note_prompt.TEXT_FALLBACK)
        speaker_payload = next_result.get("speaker_diarization")
        if isinstance(speaker_payload, dict):
            next_result["speaker_diarization"] = {**speaker_payload, "note_input_labeled": speaker_labeled}
        # Stopped after the last answer came back: the note is not saved and
        # does not replace the one the task has (``task_flow`` records the
        # stop). Asked right before the note's file and record are written,
        # nothing in between that waits.
        model_usage.stop_if_asked()
        # The downloadable note file, as the pipeline writes it.
        save_result_changes(
            task_id, before, _attach_result_artifacts(task_id, next_result, parts=("summary",)), client_id=client_id,
        )
    upsert_job(task_id=task_id, status="completed", stage="done", summary_status="completed")

__all__ = [
    "AUTO_NOTE_ENV",
    "CUT_FIRST_ENV",
    "auto_note_enabled",
    "auto_note_will_run",
    "cut_first_enabled",
    "survey_first_enabled",
    "mark_note_running",
    "note_is_wanted",
    "preprocess_media",
    "write_note",
]
