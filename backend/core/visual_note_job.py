"""Write the task's note from the de-breathed version of its recording.

This is the second half of one flow, and the first half is not optional. The
breath gaps come out of the recording first, producing a shortened file and a
cut list; then the note is written from *that* file — its pictures, and the
transcript moved onto its clock. There is no path here that reads the original
recording, and that is the product decision rather than an implementation
detail: a note that was written from the full recording but presented next to
the shortened one leaves the user holding two versions of the same lecture and
no way to tell which the note describes.

Three things are enforced rather than trusted, because each is easy to fake:

- The media is the cut file. Frames are extracted from it, so a frame's label is
  a moment in the file the user can play. No cut file means the flow refuses and
  names its first step instead of quietly falling back to the original.
- The subtitles are remapped. The transcript's timestamps belong to the original
  recording and are simply wrong for a shortened file, so they go through
  ``cut_timeline`` first, and what that cost — lines dropped, lines shortened —
  is recorded rather than smoothed over.
- An audio-only task is told it has no pictures and gets a note written from its
  subtitles alone, recorded as such. What it must never get is that same note
  under a label claiming something looked at a screen.

The rest of the order is: check, extract, ask, record. Everything that can
refuse does so before a paid request is made, and every refusal names the thing
to go and fix — an unfinished task, a cut file no longer on the machine, or no
way to reach Claude at all. It never falls back to another provider, because
which model read this material is the whole claim. Which of the two Claude
channels paid is chosen by ``visual_note_channel``, shown in the preview before
the button, and recorded on the finished note.

Which frames the note cites is measured from the note, not reported by the
model: the markdown is scanned for image references that resolve to frames that
were actually sent, and ``basis`` is derived from that count. A model that says
it read the pictures and cites none is recorded as transcript-only.

Frames are sampled by ffmpeg scene detection — mechanical, and the honest
description of it is "where the picture changed", not "the important moments".
Choosing which of them matters is left to the model that can see them.

The note this produces becomes the task's note, because the flow's whole point
is that there is one note and it describes the file the user now has. The note
it replaces is never destroyed: it is kept on the record that replaced it and
can be put back. Nothing here replaces anything without the caller having asked
— the page asks under a button that says so, and an agent has to pass the flag.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import tempfile
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.core import claude_vision, cut_timeline, debreath_job, model_usage, task_steps, task_stop, visual_note_channel
from backend.core import note_coverage, note_join, note_progress, note_skills, note_versions, visual_note_check
from backend.core.claude_vision import ClaudeVisionError, FrameInput
from backend.core.visual_note_channel import Channel
from backend.core.event_context import event_metadata
from backend.core.event_logger import log_event
from backend.core.job_store import (
    VersionMoved, get_job, list_jobs_by_statuses, save_result_changes, update_job_result, upsert_job,
)
from backend.core.result_artifacts import (
    DEBREATH_MEDIA_KIND,
    TRANSCRIPT_MEDIA_CUT,
    VISUAL_NOTE_ARTIFACT_FILENAME,
    VISUAL_NOTE_ARTIFACT_SUFFIXES,
    VISUAL_NOTE_KIND,
    _attach_result_artifacts,
    _write_file_artifact,
    describe_existing_artifact,
    resolve_artifact_file,
    write_text_artifact,
)
from backend.core.result_schema import NOTE_FROM_CUT_MEDIA, content_versions, frame_note_written_from
from backend.core.title_display import display_title_for_user
from backend.core.storage_paths import _artifact_storage_dir, find_source_file, in_place_source_path

logger = logging.getLogger(__name__)

STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

BASIS_BOTH = "transcript_and_frames"
BASIS_TRANSCRIPT_ONLY = "transcript_only"

# Which file the note was written from. Recorded on the note, because months
# later "does this describe the recording I uploaded or the shortened one" is not
# answerable from the note's text.
MEDIA_CUT = "debreath_media"
MEDIA_SOURCE_UNCHANGED = "source_no_cuts"

# The provenance stamp left on the task's own note when this flow wrote it:
# NOTE_FROM_CUT_MEDIA when the note read the shortened file, NOTE_FROM_SOURCE_MEDIA
# when it read the original recording (cut declined, or nothing to cut).
SUMMARY_WRITTEN_FROM = NOTE_FROM_CUT_MEDIA

# Only a finished task has a transcript that is done being written and a source
# that was fully fetched.
ELIGIBLE_STATUSES = frozenset({"completed"})

VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".flv", ".wmv", ".mpg", ".mpeg"}

# Frames are copied in under their own prefix rather than written straight into
# the shared frames/ directory: the original screenshot pipeline's frames live
# there too, and scene extraction deletes scene_*.jpg in whatever directory it
# is pointed at.
_FRAME_PREFIX = "note"

_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")

_running: set[str] = set()


class VisualNoteError(RuntimeError):
    """A reason worth showing the user, in their language."""

    def __init__(self, message: str, *, actionable: bool = False) -> None:
        super().__init__(message)
        self.actionable = actionable


class NoteMovedError(VisualNoteError):
    """The note changed after the caller read the version it named."""


NOTE_MOVED = ("笔记在你读取之后被改过（网页、Obsidian、飞书或别的 agent），这次没有保存，笔记保持别处改后的样子。"
              "重新读一遍任务（get_task 拿 note_version，get_task_package 拿笔记全文），把你的修改合并进最新的笔记，"
              "带新的 note_version 再存。")


def check_base(result: dict[str, Any] | None, base_version: str | None) -> dict[str, str] | None:
    """The note version a write names, checked against the task's now.
    Returns what to check again in the write itself; None when none was named
    (the write goes ahead as before)."""
    base = str(base_version or "").strip()
    if not base:
        return None
    if content_versions(result if isinstance(result, dict) else {}).get("note_version") != base:
        raise NoteMovedError(NOTE_MOVED)
    return {"note_version": base}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def visual_note_state(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    state = result.get("visual_note")
    return dict(state) if isinstance(state, dict) else {}


def is_running(result: Any) -> bool:
    return visual_note_state(result).get("status") == STATUS_RUNNING


def claim(task_id: str) -> None:
    """Reserve this task's slot, or refuse in the caller's words.

    Public so an HTTP route can claim while the requester is still waiting on
    the response. A background task that claims for itself has already answered
    "accepted" by the time it refuses, where nobody sees it.
    """
    if task_id in _running:
        raise VisualNoteError("这个任务的视觉笔记正在生成中，等它结束再提交")
    _running.add(task_id)


def is_claimed(task_id: str) -> bool:
    """Whether a note for this task holds the slot in this process (it may
    still be finishing after its task was stopped)."""
    return task_id in _running


def release(task_id: str) -> None:
    """Give the slot back. Idempotent."""
    _running.discard(task_id)


@dataclass(frozen=True)
class CutMedia:
    """The file this note will be written from, and how it came to be.

    ``unchanged`` is the one case where the file is the recording the user
    uploaded: the cut list found nothing quiet enough to remove, so the shortened
    version and the original are the same audio on the same clock. Saying that
    out loud is the honest version — the alternative would be a flow that dead
    ends on well-edited material, or one that silently reads the original while
    the page claims otherwise.
    """

    path: Path
    filename: str
    has_video: bool
    unchanged: bool
    render_verified: bool | None = None
    # Set when the note is written while the cut is still rendering: ``path``
    # is then the original, and these are the stretches the cut will keep, on
    # both clocks. Pictures are taken from the original at the moment each one
    # will have in the cut, and the note reads exactly as if written from it.
    planned_ranges: tuple[cut_timeline.KeptRange, ...] = ()

    @property
    def kind(self) -> str:
        return MEDIA_SOURCE_UNCHANGED if self.unchanged else MEDIA_CUT

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "filename": self.filename,
            "has_video": self.has_video,
            "unchanged": self.unchanged,
            "render_verified": self.render_verified,
            "artifact_kind": None if self.unchanged else DEBREATH_MEDIA_KIND,
            **({"pictures_from_original": True} if self.planned_ranges else {}),
        }


def _task_artifact_dir(task_id: str) -> Path:
    return _artifact_storage_dir() / task_id


def _cut_declined(task_id: str) -> bool:
    from backend.core import agent_cut  # imports this module through local_intake_flow

    from backend.core import link_note_writer, local_intake_flow

    job = get_job(task_id) or {}
    return agent_cut.cut_declined(job) or (
        bool(link_note_writer.selected(job)) and not local_intake_flow.cut_first_enabled()
    )


def cut_media(task_id: str, result: dict[str, Any]) -> CutMedia | None:
    """The de-breathed file for this task, or ``None`` with no guessing.

    Deliberately strict. Everything this returns has been found on disk, so a
    caller cannot end up extracting frames from a file that is not there, and it
    never substitutes the original recording for a missing cut file — the whole
    point of the flow is which file the note read.
    """
    state = debreath_job.debreath_state(result)
    plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}

    def recording() -> CutMedia | None:
        """The recording, as this note's material: FluentFlow's own copy, or the
        user's file where it sits for a task submitted by path."""
        source = find_source_file(task_id) or in_place_source_path(get_job(task_id))
        if not source:
            return None
        return CutMedia(
            path=source,
            filename=source.name,
            has_video=source.suffix.lower() in VIDEO_SUFFIXES,
            unchanged=True,
        )

    if not state and _cut_declined(task_id):
        # Submitted with cut=false (only the transcript wanted): nothing is
        # cut, so the note reads the recording, pictures included.
        return recording()
    if state.get("status") == debreath_job.STATUS_FAILED and not _transcript_is_native_to_cut_media(result):
        # The cut did not come out, and the transcript is the recording's
        # (transcribed before the cut, or the cut never used): the note reads
        # the recording, pictures included. Without this an agent writing the
        # note of a task whose cut failed got the transcript alone, while the
        # recording sat there (10-18 review, item 7).
        return recording()
    if state.get("status") != debreath_job.STATUS_COMPLETED:
        return None

    # The note reads whatever the transcript describes. That is the whole rule, and
    # it is why a declined cut no longer costs the user their note: when the spot
    # check found the cuts too close to the speech (or the render failed its own
    # check), the transcript was made from the recording — so the note is about the
    # recording, and refusing to write one left a 50-minute task with a transcript
    # and an error message. Reported that way, on a faintly recorded meeting.
    if state.get("used_for_transcription") is False:
        return recording()
    if not state.get("rendered"):
        # Nothing was quiet enough to remove, so the recording already is the
        # shortened version. A plan-only run has no file to read and is refused by
        # the sentence in `_cut_media_reason`.
        if plan.get("cut_count") == 0:
            return recording()
        return None
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    record = artifacts.get(DEBREATH_MEDIA_KIND)
    filename = str((record or {}).get("filename") or state.get("media_filename") or "")
    path = resolve_artifact_file(_task_artifact_dir(task_id), filename)
    if path is None:
        return None
    return CutMedia(
        path=path,
        filename=filename or path.name,
        has_video=path.suffix.lower() in VIDEO_SUFFIXES,
        unchanged=False,
        render_verified=state.get("render_verified"),
    )


def planned_cut_media(task_id: str, ranges: list[cut_timeline.KeptRange]) -> CutMedia | None:
    """The original, read as the cut that is being rendered from ``ranges``.

    The cut's stretches are known once the model has decided what to cut; the
    file takes minutes more to render. The note does not wait for it: its
    transcript is moved onto the cut's clock by the same ranges the render
    uses, and its pictures are taken from the original at the matching moments
    (to-do batch three, 2026-10-16)."""
    if not ranges:
        return None
    source = find_source_file(task_id) or in_place_source_path(get_job(task_id))
    if not source or not Path(source).is_file():
        return None
    source = Path(source)
    return CutMedia(
        path=source,
        filename=source.name,
        has_video=source.suffix.lower() in VIDEO_SUFFIXES,
        unchanged=False,
        planned_ranges=tuple(ranges),
    )


def _missing_recording_reason(task_id: str, why: str) -> str:
    job = get_job(task_id) or {}
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    origin = metadata.get("folder_intake") if isinstance(metadata.get("folder_intake"), dict) else {}
    recorded = str(origin.get("original_path") or "").strip()
    if recorded:
        return f"{why}，但它已经不在 {recorded} 了。把文件放回这个位置，再写笔记。"
    return f"{why}，但本机已经找不到这个任务的录音了（可能被挪走、删掉，或处理完一周没动后被 FluentFlow 清理了）。在首页重新提交这个文件，再写笔记。"


def _cut_media_reason(task_id: str, result: dict[str, Any]) -> str:
    """Why there is no file to write from, as the step to go and do.

    Every branch names the first half of the flow, because that is the answer in
    every case: this note is written from the shortened file, and there is not
    one yet.
    """
    state = debreath_job.debreath_state(result)
    status = state.get("status")
    if not state and _cut_declined(task_id):
        return _missing_recording_reason(task_id, "这个任务提交时选了不剪，笔记要读原录音")
    if not state:
        return "这条录像还没有去气口（剪掉空白）后的版本。让你的 agent 用 debreath_task 剪一次，或用 retry_task 从原片再走一遍（会另起一条记录），笔记会根据剪好的文件来写。"
    if status == debreath_job.STATUS_RUNNING:
        return "去气口还在进行，等剪后的文件出来再写笔记。"
    if status == debreath_job.STATUS_FAILED and not _transcript_is_native_to_cut_media(result):
        return _missing_recording_reason(task_id, "剪后视频没有导出成功，笔记要读原片")
    if status == debreath_job.STATUS_FAILED:
        reason = str(state.get("error") or "").strip()
        return f"上一次去气口没成功{('：' + reason) if reason else ''}。让你的 agent 用 debreath_task 再剪一次，或用 retry_task 从原片再走一遍（会另起一条记录），剪成了再写笔记。"
    plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
    if state.get("used_for_transcription") is False:
        return _missing_recording_reason(task_id, "这次转写用的是原录音，笔记也要读原录音")
    if not state.get("rendered") and plan.get("cut_count") == 0:
        return _missing_recording_reason(task_id, "去气口没找到可剪的空白，笔记要读原录音")
    if not state.get("rendered"):
        return "上一次只生成了剪辑表，还没有剪出成品。让你的 agent 用 debreath_task 把成品剪出来，或用 retry_task 从原片再走一遍（会另起一条记录）。"
    return "剪后的文件已经不在本机了（可能被删掉了）。在处理说明里点任意一处改判，FluentFlow 会从原片重新导出（你的 agent 用 flip_cut_decision），导出后就能再写笔记；没有处理说明的旧任务，在首页重新提交原片。"


def _cut_list_payload(task_id: str, result: dict[str, Any]) -> dict[str, Any] | None:
    """The stored cut list, read from disk. ``None`` when it is not there.

    The job row keeps only counts, so the ranges needed to move a timestamp come
    from the artifact. Without it the remap cannot be done, and it is not
    something to approximate.
    """
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    record = artifacts.get(debreath_job.CUT_LIST_KIND)
    path = resolve_artifact_file(_task_artifact_dir(task_id), (record or {}).get("filename"))
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _transcript_is_native_to_cut_media(result: dict[str, Any]) -> bool:
    """Whether this transcript was produced from the cut file in the first place.

    True for anything the local edition cut before transcribing: the timestamps
    are the cut file's already. Read from the result, because "a cut list exists"
    does not distinguish the two orders, and converting a native transcript would
    shift every timestamp a second time.
    """
    return str(result.get("transcript_media") or "") == TRANSCRIPT_MEDIA_CUT


def _transcript_for_media(
    task_id: str, result: dict[str, Any], media: CutMedia
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """The transcript on the clock of the file being read, and what that cost.

    The lines themselves come back alongside the text, because the frame pass
    needs their start times on this same clock and deciding that clock twice is
    how the pictures end up captioned by the wrong half of the recording.

    Three cases, and which one applies is recorded rather than inferred:

    - the transcript came *from* this file (the cut ran before transcription):
      used as it stands, because it is already that file's clock;
    - nothing was cut, so the recording is the file: used as it stands;
    - otherwise every timestamp moves through the cut list, and a missing cut list
      refuses rather than sending the recording's timings alongside the shortened
      file's pictures.
    """
    segments = cut_timeline.timeline_segments(result)
    if not segments:
        return "", {"source": cut_timeline.TIMELINE_SOURCE_ORIGINAL, "segments": 0, "chars": 0}, []
    if _transcript_is_native_to_cut_media(result):
        text = cut_timeline.timestamped_transcript(segments)
        return text, {
            "source": cut_timeline.TIMELINE_SOURCE_NATIVE,
            "segments": len(segments),
            "source_segments": len(segments),
            "dropped_segments": 0,
            "shortened_segments": 0,
            "chars": sum(len(str(item.get("text") or "")) for item in segments),
        }, segments
    if media.planned_ranges:
        report = cut_timeline.remap_segments(segments, list(media.planned_ranges))
        if not report.segments:
            raise VisualNoteError("按剪辑表重算之后，字幕没有剩下可用的内容，笔记未生成。")
        return cut_timeline.timestamped_transcript(report.segments), report.as_dict(), report.segments
    if media.unchanged:
        text = cut_timeline.timestamped_transcript(segments)
        return text, {
            "source": cut_timeline.TIMELINE_SOURCE_ORIGINAL,
            "segments": len(segments),
            "source_segments": len(segments),
            "dropped_segments": 0,
            "shortened_segments": 0,
            "chars": sum(len(str(item.get("text") or "")) for item in segments),
        }, segments
    payload = _cut_list_payload(task_id, result)
    if payload is None:
        raise VisualNoteError(
            "找不到这次去气口的剪辑表，没法把字幕时间点对到剪后的文件上。让你的 agent 用 debreath_task 重新剪一次，或用 retry_task 从原片再走一遍（会另起一条记录）。"
        )
    report = cut_timeline.remap_segments(segments, cut_timeline.kept_ranges(payload))
    if not report.segments:
        raise VisualNoteError("按剪辑表重算之后，字幕没有剩下可用的内容，笔记未生成。")
    return cut_timeline.timestamped_transcript(report.segments), report.as_dict(), report.segments


def describe(
    task_id: str,
    job: dict[str, Any],
    *,
    api_key: str | None = None,
    channel: Channel | None = None,
    planned_ranges: list[cut_timeline.KeptRange] | None = None,
) -> dict[str, Any]:
    """What would happen if this ran, without spending anything.

    This is the cheap half of the entry, and it exists for four reasons: running
    it spends the user's own model allowance, it sends stills and subtitles of
    their recording to an outside service, it replaces the note the task
    currently has, and which credential pays is a choice they should see before
    it is made rather than after. All four belong on screen before the button.

    The numbers here are the real ones, not a template: the transcript size is
    counted *after* the timestamps have been moved onto the cut file's clock, and
    the frame budget is zero for material that has no picture. A preview that
    promised twenty frames for an audio recording would be the same lie the run
    is built to avoid.
    """
    active = channel or visual_note_channel.resolve_channel(api_key)
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    status = str(job.get("status") or "")
    state = visual_note_state(result)
    current_note = str(result.get("summary_markdown") or "").strip()

    payload: dict[str, Any] = {
        "task_id": task_id,
        "eligible": False,
        "reason": None,
        "model": active.model,
        "channel": active.name,
        "channel_label": active.label,
        "frame_budget": 0,
        "transcript_chars": 0,
        "transcript_chars_dropped": 0,
        "transcript_covered_until": "",
        "transcript_parts": 0,
        "media": None,
        "subtitle_timeline": None,
        "media_warnings": [],
        # Whether anything at all can pay for the run. On the subscription
        # channel that is a login, not a key, and the user configured nothing.
        "credential_configured": active.available,
        "source_filename": None,
        "status": state.get("status"),
        "has_note": bool(state.get("markdown")),
        # The flow produces the task's note, so what happens to the one already
        # there is part of the preview rather than a surprise afterwards.
        "will_replace_note": True,
        "current_note_chars": len(current_note),
        "current_note_edited": bool(result.get("summary_edited")),
        "restorable_note": bool(
            str((state.get("replaced_note") or {}).get("previous_markdown") or "").strip()
        ) if isinstance(state.get("replaced_note"), dict) else False,
    }

    if status not in ELIGIBLE_STATUSES:
        payload["reason"] = f"只有已完成的任务能重写笔记，这个任务现在是 {status or '未知状态'}"
        return payload

    media = planned_cut_media(task_id, planned_ranges) if planned_ranges else cut_media(task_id, result)
    if media is None:
        payload["reason"] = (
            _missing_recording_reason(task_id, "笔记要从原片截图") if planned_ranges
            else _cut_media_reason(task_id, result)
        )
        return payload
    payload["media"] = media.as_dict()
    payload["source_filename"] = Path(media.filename).name
    payload["frame_budget"] = claude_vision.MAX_FRAMES if media.has_video else 0
    if media.render_verified is False:
        payload["media_warnings"].append(
            "剪后的文件和剪辑表对不上，文件保留了下来但没通过自检。先听一遍再用它写笔记。"
        )
    if media.unchanged:
        state = debreath_job.debreath_state(result)
        reason = str(state.get("not_used_reason") or "").strip()
        if not reason and state.get("status") == debreath_job.STATUS_FAILED:
            error = str(state.get("error") or "").strip()
            reason = f"剪后视频没有导出成功{('（' + error + '）') if error else ''}，笔记读原片。"
        payload["media_warnings"].append(
            # Two different reasons land on the same file, and the difference matters
            # to the user: nothing worth cutting is a clean recording, while a
            # declined cut means the threshold did not suit the material.
            f"这次按原文件写笔记：{reason}"
            if reason
            else "这份材料没有找到可剪的空白，所以剪后的版本和原文件是同一份，字幕时间点也不用改。"
        )

    try:
        transcript, timeline, _segments = _transcript_for_media(task_id, result, media)
    except VisualNoteError as exc:
        payload["reason"] = str(exc)
        return payload
    payload["subtitle_timeline"] = timeline
    parts = claude_vision.transcript_parts(transcript)
    payload["transcript_chars"] = sum(len(part.text) for part in parts)
    payload["transcript_chars_dropped"] = 0
    payload["transcript_covered_until"] = ""
    payload["transcript_parts"] = len(parts)
    if len(parts) > 1:
        # Said here, in the free preview, because this is where the number that
        # changes — what the run will cost — is still actionable. It is no longer
        # a warning that content will be missing: it says the recording needs more
        # than one request and will get them.
        payload["media_warnings"].append(
            f"这段录像一次请求装不下，会分 {len(parts)} 段来写，最后合成一份笔记。"
            f"覆盖是完整的，代价是这一次要发 {len(parts)} 次请求。"
        )
    if not transcript:
        payload["reason"] = "这个任务没有带时间点的转录文字，没法写这份笔记"
        return payload
    if timeline.get("dropped_segments"):
        payload["media_warnings"].append(
            f"有 {timeline['dropped_segments']} 句字幕整句落在被剪掉的段里，已经不在剪后的音频里，笔记不会用它们。"
        )
    if active.unavailable_reason:
        payload["reason"] = active.unavailable_reason
        return payload
    if is_running(result):
        payload["reason"] = "这个任务的笔记正在重写中"
        # Said apart from "cannot": a caller that falls back to another writer
        # when the frames are out of reach must wait here instead, or two
        # rewrites race for the same note.
        payload["running"] = True
        return payload

    payload["eligible"] = True
    return payload


def _require_eligible(
    task_id: str, job: dict[str, Any], *, api_key: str | None, channel: Channel,
    planned_ranges: list[cut_timeline.KeptRange] | None = None,
) -> tuple[CutMedia, str, dict[str, Any], list[dict[str, Any]]]:
    """Refuse before anything is spent, and hand back what the run needs.

    The media and the remapped transcript come from here rather than being looked
    up again inside the run, so the run reads exactly what the preview described.
    """
    preview = describe(task_id, job, api_key=api_key, channel=channel, planned_ranges=planned_ranges)
    if not preview["eligible"]:
        raise VisualNoteError(
            str(preview["reason"]),
            # A channel that cannot run is the one case the user can fix right
            # now — by logging in, or by configuring a key.
            actionable=not channel.available,
        )
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    media = planned_cut_media(task_id, planned_ranges) if planned_ranges else cut_media(task_id, result)
    if media is None:  # pragma: no cover - describe already refused this
        raise VisualNoteError(_cut_media_reason(task_id, result))
    transcript, timeline, segments = _transcript_for_media(task_id, result, media)
    return media, transcript, timeline, segments


def _store(task_id: str, *, client_id: str | None, state: dict[str, Any],
           artifacts: dict[str, dict[str, Any]] | None = None,
           result_fields: dict[str, Any] | None = None,
           rewrite_artifacts: bool = False,
           expect_versions: dict[str, str] | None = None) -> dict[str, Any]:
    """Merge one transition into the job result and persist it.

    ``result_fields`` is how the finished note becomes the task's note. It writes
    outside the ``visual_note`` block, so it is deliberately explicit and used on
    exactly one transition; ``rewrite_artifacts`` then refreshes the downloadable
    note file so the download and the page cannot disagree.
    """
    job = get_job(task_id, client_id=client_id)
    if not job:
        raise VisualNoteError("任务不存在")
    before = copy.deepcopy(dict(job.get("result") or {}))
    result = copy.deepcopy(before)
    result["visual_note"] = {**visual_note_state(result), **state}
    if result_fields:
        result.update(result_fields)
    if rewrite_artifacts:
        # The note's own files only: the cut may be finishing beside this.
        result = _attach_result_artifacts(task_id, result, parts=("summary", "frames"))
    if artifacts:
        result["artifacts"] = {**dict(result.get("artifacts") or {}), **artifacts}
    # Only the note's fields: the cut may be rendering while the note is written.
    try:
        updated = save_result_changes(task_id, before, result, client_id=client_id,
                                      expect_versions=expect_versions)
    except VersionMoved as exc:
        raise NoteMovedError(NOTE_MOVED) from exc
    if not updated:
        raise VisualNoteError("任务不存在")
    return updated


def _promotion(
    result: dict[str, Any], markdown: str, *, media_kind: str | None = MEDIA_CUT,
    by: str = note_versions.REWRITE,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Make this note the task's note, keeping the one it displaces.

    The previous note is copied onto the record that replaced it rather than
    dropped. That is what makes this reversible: the page offers to put it back,
    and a note somebody hand-edited is never gone because a rewrite ran.
    """
    previous = str(result.get("summary_markdown") or "")
    replaced = {
        "previous_markdown": previous,
        "previous_summary_edited": bool(result.get("summary_edited")),
        # Kept so a restore can say again who wrote the note it puts back.
        "previous_summary_written_from": result.get("summary_written_from"),
        "replaced_at": _now(),
    }
    fields = {
        "summary_markdown": markdown,
        "summary_skipped": False,
        "summary_status": STATUS_COMPLETED,
        "summary_error": None,
        # Not an edit: nobody typed this. The stamp says which flow wrote it and
        # from which file, so the page can say what the note describes.
        "summary_written_from": frame_note_written_from(media_kind),
        # A freshly written note: no edits yet, and the original kept for
        # learning from edits is this one, recorded at the first edit.
        "summary_edited": False,
        "summary_original_markdown": None,
    }
    note_versions.declare(fields, by)
    return fields, replaced


# A time as the transcript sent to the model writes it: ``[mm:ss]`` or
# ``[h:mm:ss]``. Only this form is moved: a bare "10:30" in a note is as likely
# a meeting's clock time as a moment in the recording.
_CITED_TIME_RE = re.compile(r"\[(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\]")


def _clock_text(seconds: float, *, hours: bool) -> str:
    total = int(round(seconds))
    h, rest = divmod(total, 3600)
    m, sec = divmod(rest, 60)
    return f"[{h}:{m:02d}:{sec:02d}]" if hours or h else f"[{m:02d}:{sec:02d}]"


def _times_back_onto_original(markdown: str, ranges: list[cut_timeline.KeptRange]) -> str:
    def move(match: re.Match[str]) -> str:
        h, m, sec = match.group(1), match.group(2), match.group(3)
        at = int(h or 0) * 3600 + int(m) * 60 + int(sec)
        moved = cut_timeline.source_time(ranges, at)
        return match.group(0) if moved is None else _clock_text(moved, hours=h is not None)

    return _CITED_TIME_RE.sub(move, markdown)


def put_back_onto_original(task_id: str, ranges: list[cut_timeline.KeptRange], *, client_id: str | None = None) -> bool:
    """A note written while the cut rendered, for a cut that then did not come
    out: the task stays on the original, so the note's pictures and the times
    it cites go back onto the original's clock. The pictures themselves were
    taken from the original and stand. False when there was nothing to move."""
    job = get_job(task_id, client_id=client_id)
    result = dict((job or {}).get("result") or {})
    state = visual_note_state(result)
    media = state.get("media_source") if isinstance(state.get("media_source"), dict) else {}
    if not job or not media.get("pictures_from_original") or not ranges:
        return False
    if str(result.get("transcript_media") or "") == TRANSCRIPT_MEDIA_CUT:
        return False

    def frames_back(records: Any) -> Any:
        if not isinstance(records, list):
            return records
        moved = []
        for record in records:
            if isinstance(record, dict) and record.get("timestamp_seconds") is not None:
                record = {**record, "timestamp_seconds": cut_timeline.source_time(ranges, record["timestamp_seconds"])}
            moved.append(record)
        return moved

    note_state: dict[str, Any] = {
        "media_source": {
            **media, "kind": MEDIA_SOURCE_UNCHANGED, "unchanged": True, "artifact_kind": None,
            "cut_not_rendered": True,
        },
        "frames_sent": frames_back(state.get("frames_sent")),
        "frames_cited": frames_back(state.get("frames_cited")),
    }
    fields: dict[str, Any] = {}
    artifacts: dict[str, dict[str, Any]] | None = None
    if state.get("markdown"):
        note_state["markdown"] = _times_back_onto_original(str(state["markdown"]), ranges)
        artifacts = {VISUAL_NOTE_KIND: write_text_artifact(
            task_id, VISUAL_NOTE_KIND, VISUAL_NOTE_ARTIFACT_FILENAME, note_state["markdown"].rstrip() + "\n",
        )}
    if state.get("promoted") and result.get("summary_markdown"):
        fields = {
            "summary_markdown": _times_back_onto_original(str(result["summary_markdown"]), ranges),
            "summary_written_from": frame_note_written_from(MEDIA_SOURCE_UNCHANGED),
        }
        note_versions.declare(fields, note_versions.ADJUST)
    _store(
        task_id, client_id=client_id, state=note_state, artifacts=artifacts,
        result_fields=fields or None, rewrite_artifacts=bool(fields),
    )
    return True


def record_replaced_note(result: dict[str, Any], *, replaced_by: str) -> dict[str, Any]:
    """The ``visual_note`` block after another writer replaced the task's note.

    A note rewritten by the text model must be as recoverable as one rewritten
    from the frames, so the note it displaces is kept on the same record the
    frame flow keeps it on. ``restore_previous_note`` then puts it back through
    the same free switch the page already offers. A task with no note keeps its
    block unchanged: there is nothing to restore, and an earlier record of a
    real note is worth more than an empty one.
    """
    state = visual_note_state(result)
    if not str(result.get("summary_markdown") or "").strip():
        return state
    _fields, replaced = _promotion(result, "")
    state["replaced_note"] = {**replaced, "replaced_by": replaced_by}
    # The frame note, if there is one, is no longer the task's note.
    state["promoted"] = False
    return state


def _as_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _cue_seconds(segments: list[dict[str, Any]] | None) -> list[float]:
    """The moment each line starts, on the clock the caller already resolved.

    Times only. What was said is deliberately not read here — see
    ``frame_extractor.ANCHOR_SNAP_SECONDS`` for why a transcript is the wrong
    thing to let choose where this path looks.
    """
    cues: list[float] = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        try:
            start = float(segment.get("start"))
        except (TypeError, ValueError):
            continue
        if start >= 0:
            cues.append(round(start, 1))
    return sorted(set(cues))


def collect_frames(
    task_id: str,
    source: Path,
    *,
    keyframe_extractor: Callable[..., Any],
    segments: list[dict[str, Any]] | None = None,
    ranges: list[cut_timeline.KeptRange] | None = None,
) -> list[FrameInput]:
    """Sample frames where the picture changes, and register them as artifacts.

    ``ranges``: ``source`` is the original and the note is written on the clock
    of the cut these ranges describe. The cue times are moved back onto the
    original to look there, every frame found is moved onto the cut's clock,
    and a frame from a stretch the cut removes is dropped: the cut never shows
    it.

    The extraction policy is injected rather than imported, the way ``media_job``
    takes one: the local edition's policy and the hosted one are different
    modules, and picking one here would tie this module to an edition. It also
    means a runtime with extraction switched off answers through the policy's
    own ``skipped_reason``, which is turned into a sentence below.

    Extraction runs in a temporary directory and the survivors are copied into
    the task's frames/ under their own prefix, so this never deletes or renames
    frames the original screenshot pipeline left there.

    Frames ffmpeg's own measurements call blank or near-blank are dropped. That
    filter is mechanical and stays mechanical — nothing here decides whether a
    picture is *worth* citing, because that judgement needs eyes on the picture.
    """
    frames: list[FrameInput] = []
    with tempfile.TemporaryDirectory(prefix="fluentflow-visual-note-") as scratch:
        extraction = keyframe_extractor(
            str(source),
            Path(scratch),
            # Not ``segments``: that parameter grabs three frames around every
            # window it is given, which for a lecture's worth of subtitle cues is
            # thousands of grabs. The cue *times* go in as anchors instead, which
            # moves the looks this pass was already going to take onto the moments
            # somebody was speaking, and costs nothing extra.
            segments=None,
            anchor_seconds=_anchor_seconds(segments, ranges),
            scene_threshold=0.3,
            # Everything distinct the recording has, not one request's worth. A
            # channel that can open files decides for itself which of these are
            # worth a look; a channel that cannot takes the first MAX_FRAMES. The
            # extractor's own screenless budget still applies, so a talking head
            # does not produce a hundred webcam shots to choose between.
            max_scene_frames=claude_vision.FRAME_INDEX_CAP,
            min_gap_seconds=2.0,
        )
        if extraction.skipped_reason:
            raise VisualNoteError(
                f"没能从剪后的视频里抽出画面（{extraction.skipped_reason}），笔记未生成"
            )
        usable = [
            frame for frame in extraction.frames
            if isinstance(frame, dict) and frame.get("path") and frame.get("low_information") is not True
        ]
        if ranges:
            usable = _frames_onto_cut_clock(usable, ranges)
        for index, frame in enumerate(usable[: claude_vision.FRAME_INDEX_CAP], start=1):
            filename = f"{_FRAME_PREFIX}_{index:04d}.jpg"
            _write_file_artifact(task_id, "frame", f"frames/{filename}", str(frame["path"]))
            timestamp = frame.get("timestamp_seconds")
            try:
                seconds = float(timestamp) if timestamp is not None else None
            except (TypeError, ValueError):
                seconds = None
            frames.append(
                FrameInput(
                    filename=filename,
                    path=Path(str(_frame_artifact_path(task_id, filename))),
                    timestamp_seconds=seconds,
                    source=(str(frame.get("source")) if frame.get("source") else None),
                    scene_threshold=_as_float(frame.get("scene_threshold")),
                    detail=_as_float(frame.get("edge_contrast")),
                    change_percent=_as_float(frame.get("duplicate_distance")),
                )
            )
    if not frames:
        raise VisualNoteError("剪后的视频里没有抽到可用的画面，笔记未生成")
    # No text is read off these. ``frame_text`` was written so a *text index*
    # could describe each frame to a model choosing which few to open; every
    # frame is attached now, so the model looks at the pictures instead of
    # reading about them, and a minute of recognition per note would buy a column
    # nobody reads. The module and its tests stay: the API-key channel still
    # cannot attach more than twenty and still has to choose, and an index is the
    # better answer than the mechanical thinning it does today.
    return frames


def _anchor_seconds(segments: list[dict[str, Any]] | None, ranges: list[cut_timeline.KeptRange] | None) -> list[float]:
    cues = _cue_seconds(segments)
    if not ranges:
        return cues
    moved = (cut_timeline.source_time(ranges, seconds) for seconds in cues)
    return [seconds for seconds in moved if seconds is not None]


def _frames_onto_cut_clock(frames: list[dict[str, Any]], ranges: list[cut_timeline.KeptRange]) -> list[dict[str, Any]]:
    """Frames taken from the original, each at the moment it has in the cut;
    those from a removed stretch, or with no time to place them by, dropped."""
    placed = []
    for frame in frames:
        moment = cut_timeline.new_time(ranges, frame.get("timestamp_seconds"))
        if moment is not None:
            placed.append({**frame, "timestamp_seconds": moment, "source_timestamp_seconds": frame.get("timestamp_seconds")})
    return sorted(placed, key=lambda frame: frame["timestamp_seconds"])


def _frame_artifact_path(task_id: str, filename: str) -> Path:
    return _artifact_storage_dir() / task_id / "frames" / filename


def _frame_record(task_id: str, frame: FrameInput) -> dict[str, Any]:
    return {
        "filename": frame.filename,
        "timestamp_seconds": frame.timestamp_seconds,
        "source": frame.source,
        "scene_threshold": frame.scene_threshold,
        "change_percent": frame.change_percent,
        "new_text": frame.new_text,
        "detail": frame.detail,
        "url": describe_existing_artifact(task_id, "frame", f"frames/{frame.filename}")["url"],
    }


# A screenshot cited with a region: ``![图注](note_0003.jpg#crop=x0,y0,x1,y1)``,
# the region in fractions of the picture's width and height.
_CROP_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s#]+)#crop=([^)\s]*)\)")
# The file a crop is saved as, beside the frame it was cut from.
_CROP_NAME_RE = re.compile(r"^(note_\d+)_crop_[0-9a-f]{8}\.jpg$")
# A region narrower or shorter than this is a sliver nobody can read; one that
# keeps nearly all of the picture is the picture.
_CROP_MIN_SIDE = 0.1
_CROP_MAX_AREA = 0.95


def _crop_box(spec: str) -> tuple[float, float, float, float] | None:
    try:
        x0, y0, x1, y1 = (float(value) for value in spec.split(","))
    except ValueError:
        return None
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        return None
    if x1 - x0 < _CROP_MIN_SIDE or y1 - y0 < _CROP_MIN_SIDE:
        return None
    if (x1 - x0) * (y1 - y0) > _CROP_MAX_AREA:
        return None
    return x0, y0, x1, y1


class FrameNotCutError(ValueError):
    """A screenshot an edit asked to cut is not there or cannot be read."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _crop_frame(task_id: str, frame: FrameInput, box: tuple[float, float, float, float]) -> FrameInput | None:
    """The region of ``frame`` saved as its own picture, or ``None`` when it cannot be."""
    import hashlib
    import io
    import os

    try:
        # The picture's bytes are part of the name: a frame replaced under the
        # same name (a task's frames taken again, a backup put back) gets a cut
        # of what it shows now instead of the cut of the old picture. The cut
        # is made from the same bytes, so a frame replaced while it is cut
        # never leaves a cut named for one picture showing the other.
        data = Path(frame.path).read_bytes()
    except OSError:
        logger.warning("could not read %s for %s", frame.filename, task_id, exc_info=True)
        return None
    content = hashlib.sha256(data).hexdigest()
    digest = hashlib.sha1(f"{frame.filename}:{box}:{content}".encode()).hexdigest()[:8]
    name = f"{Path(frame.filename).stem}_crop_{digest}.jpg"
    target = _frame_artifact_path(task_id, name)
    if not target.is_file():
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as picture:
                width, height = picture.size
                region = picture.crop((
                    round(box[0] * width), round(box[1] * height),
                    round(box[2] * width), round(box[3] * height),
                ))
                # A cut is a JPG: a clear area shows the page's white, not
                # the colour hidden under it.
                if "A" in region.mode or "transparency" in region.info:
                    clear = region.convert("RGBA")
                    region = Image.new("RGB", clear.size, (255, 255, 255))
                    region.paste(clear, mask=clear.getchannel("A"))
                else:
                    region = region.convert("RGB")
                # Written beside the target and put in place, so a cut cut
                # short or two made together never leave half a picture that
                # the next cut would take for done.
                handle, temp = tempfile.mkstemp(dir=str(target.parent), prefix=f".{name}.", suffix=".tmp")
                os.close(handle)
                try:
                    region.save(temp, format="JPEG", quality=92)
                    os.replace(temp, target)
                finally:
                    Path(temp).unlink(missing_ok=True)
        except (ImportError, OSError, ValueError, SyntaxError):
            logger.warning("could not crop %s for %s", frame.filename, task_id, exc_info=True)
            return None
    return FrameInput(filename=name, path=target, timestamp_seconds=frame.timestamp_seconds, source=frame.source)


def apply_crops(markdown: str, task_id: str, frames: list[FrameInput]) -> tuple[str, list[FrameInput]]:
    """Turn the note's cropped citations into pictures of just those regions.

    The writer looks at the whole screen and names the part a reader needs (one
    window, one table); the saved note shows only that part, so a screenshot
    reads at the size it is printed. Returns the note with each region replaced
    by its own picture, and the frames with those pictures added. A region that
    is not a usable one keeps the whole screenshot.

    Crops cut earlier (a note handed back for an edit links them by name) are
    found again on disk, so they stay cited frames the next time it is saved.
    """
    by_name = {frame.filename: frame for frame in frames}
    added: list[FrameInput] = []

    def remember(frame: FrameInput) -> None:
        if frame.filename not in by_name:
            by_name[frame.filename] = frame
            added.append(frame)

    def replace_crop(match: re.Match[str]) -> str:
        alt, target, spec = match.group(1), match.group(2), match.group(3)
        frame = by_name.get(Path(target.split("?")[0]).name)
        box = _crop_box(spec)
        cropped = _crop_frame(task_id, frame, box) if frame is not None and box is not None else None
        if cropped is None:
            return f"![{alt}]({target})"
        remember(cropped)
        return f"![{alt}]({cropped.filename})"

    markdown = _CROP_RE.sub(replace_crop, markdown or "")
    for match in _IMAGE_RE.finditer(markdown):
        name = Path(str(match.group(1)).split("?")[0]).name
        crop = _CROP_NAME_RE.match(name)
        if name in by_name or not crop:
            continue
        path = _frame_artifact_path(task_id, name)
        base = by_name.get(f"{crop.group(1)}.jpg")
        if path.is_file():
            remember(FrameInput(
                filename=name, path=path,
                timestamp_seconds=base.timestamp_seconds if base else None,
                source=base.source if base else None,
            ))
    return markdown, [*frames, *added]


def place_named_frames(task_id: str, markdown: str, before: str = "") -> str:
    """An edit that names this task's frames by bare file name, ``note_0003.jpg``
    or ``note_0003.jpg#crop=…``, made to read as a saved note does: each region
    cut now, each name pointed at the address that serves it. A reference with
    a path or an address (``https://…/note_0003.jpg``, a served URL) is left as
    written, even when its file name is one of the task's frames, and so is a
    picture written exactly so in ``before``, the note as it was before the
    edit: the edit did not touch it, and the note may show a file name on
    purpose, as in an example in a code block (2026-12-11 extra review).

    A box that cannot be cut, because the file is not one of this task's
    screenshots or cannot be read, raises ``FrameNotCutError`` naming it:
    the edit would otherwise store an address that shows nothing.
    """
    folder = _frame_artifact_path(task_id, "x").parent

    def place(match: re.Match[str]) -> str:
        name, _, fragment = str(match.group(1)).partition("#")
        if match.group(0) in before:
            return match.group(0)
        if not name or any(mark in name for mark in "/\\:?") or name in (".", ".."):
            return match.group(0)
        box = _crop_box(fragment[len("crop="):]) if fragment.startswith("crop=") else None
        path = folder / name
        if box is not None and (not path.is_file() or _crop_frame(task_id, FrameInput(filename=name, path=path), box) is None):
            raise FrameNotCutError(name)
        if not path.is_file():
            return match.group(0)
        text, frames = apply_crops(match.group(0), task_id, [FrameInput(filename=name, path=folder / name)])
        return _rewrite_image_targets(text, task_id, frames)

    return _IMAGE_RE.sub(place, markdown or "")


def cited_frames(markdown: str, frames: list[FrameInput]) -> list[FrameInput]:
    """Which sent frames the note actually references.

    Measured from the note rather than taken from the model's own account of
    what it used, because that number is what the word "画面" in the result
    means. A reference to a name that was never sent does not count.
    """
    sent = {frame.filename: frame for frame in frames}
    seen: list[FrameInput] = []
    for match in _IMAGE_RE.finditer(markdown or ""):
        name = Path(str(match.group(1)).split("?")[0]).name
        frame = sent.get(name)
        if frame and frame not in seen:
            seen.append(frame)
    return seen


def _rewrite_image_targets(markdown: str, task_id: str, frames: list[FrameInput]) -> str:
    """Point the note's image references at the artifact URLs that serve them."""
    urls = {
        frame.filename: describe_existing_artifact(task_id, "frame", f"frames/{frame.filename}")["url"]
        for frame in frames
    }

    def replace(match: re.Match[str]) -> str:
        name = Path(str(match.group(1)).split("?")[0]).name
        url = urls.get(name)
        if not url:
            return match.group(0)
        return match.group(0).replace(match.group(1), url)

    return _IMAGE_RE.sub(replace, markdown or "")


def _checked_draft(write, part, frames, *, api_key, rules=None):
    """One part's draft, cleaned and checked before anything can store it.

    A draft far too short for its transcript is written once more; failing
    again, the run fails and the task keeps the note it had. See
    ``visual_note_check`` for what was measured.
    """
    reason = None
    for _attempt in range(2):
        draft = write(part.text, frames, api_key=api_key, part=part, rules=rules)
        markdown = visual_note_check.strip_leading_residue(draft.markdown)
        reason = visual_note_check.too_short_reason(markdown, part.text)
        if reason is None:
            return replace(draft, markdown=markdown)
        logger.warning("visual note draft refused (%s); writing it again", reason)
    raise ClaudeVisionError(f"{reason}，重写一次也一样。这份没有替换现有笔记，可以稍后再试，或交给你的 agent 重写。")


def coverage_checker(api_key: str | None = None) -> tuple[note_coverage.Chat, str] | None:
    """Who checks a written note for missing points, and their name.

    The Claude subscription when this machine opted into it (already paid
    for). Otherwise the configured text model when there is one: the check is
    a comparison, not writing, and it is the cheapest billed request this
    machine can make. Otherwise Claude through the note's own channel.
    ``None`` when none is reachable.
    """
    from backend.core import ai_summarizer, claude_text
    from backend.core.local_entry_guards import local_ai_kwargs

    # A subscription the user opted into is already paid for: it goes before
    # a key billed per token (owner, 2026-10-25).
    settings = local_ai_kwargs()
    subscribed = claude_text.subscription_first(ai_summarizer.text_model_chat(**settings))
    if subscribed is not None:
        return subscribed
    chat = ai_summarizer.text_model_chat(**settings)
    if chat is not None:
        # Which model, not only "a text model": an agent told its note was
        # checked could not say who checked it or who paid (2026-10-16).
        return chat, f"text_model:{ai_summarizer.text_model_name(**settings)}"
    return claude_text.claude_chat(api_key)


def _covered_draft(draft, part, *, checker, reviser, rules: str | None):
    """The part's draft after its coverage check, and what the check found.

    What the check finds missing is written back in by Claude (``reviser``)
    under the same note skill, so the added passages read like the rest. A
    rewrite that fails the frame note's own checks is dropped and the draft
    stands; so does a check that could not run. Either way it is recorded.
    """
    if checker is None:
        return draft, note_coverage.unchecked("本机没有可用来查漏的模型")
    skill_rules = rules if rules is not None else note_skills.load_note_skill().rules
    check = note_coverage.check_against_transcript(checker, part.text, draft.markdown, rules=skill_rules)
    if not check.missing or reviser is None:
        return draft, check.as_record()
    system = skill_rules.strip() + claude_vision.part_instruction(part)
    revised = note_coverage.revise(reviser, system, draft.markdown, check)
    if revised:
        revised = visual_note_check.strip_leading_residue(revised)
        if visual_note_check.too_short_reason(revised, part.text):
            revised = None
    if revised:
        return replace(draft, markdown=revised), check.as_record(revised=True)
    return draft, check.as_record()


def note_title(job: dict[str, Any] | None) -> str:
    """The task's title as the note's H1, from the same fields the task list shows."""
    job = job or {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    source = metadata.get("video_source") if isinstance(metadata.get("video_source"), dict) else {}
    for value in (result.get("display_title"), metadata.get("display_title"), source.get("display_title")):
        if str(value or "").strip():
            return str(value).strip()
    return display_title_for_user(
        source.get("title"), result.get("filename") or job.get("source_filename")
    ) or display_title_for_user(job.get("source_filename"))


def with_known_people(part, drafts):
    """The part, told whom the parts before it named and what they called them.

    A three-hour interview names its guest in the opening minute and never
    again; written alone, the later parts called her 「受访者」 while the first
    called her by name (2026-10-19). Earlier lines win where two parts list the
    same name, so a later part cannot rename someone.
    """
    known: dict[str, str] = {}
    for draft in drafts:
        for line in (getattr(draft, "people", "") or "").splitlines():
            line = line.strip().lstrip("-• ").strip()
            if not line:
                continue
            name = re.split(r"[：:]", line, maxsplit=1)[0].strip()
            known.setdefault(name, line)
    if not known:
        return part
    return replace(part, known_people="\n".join(known.values()))


def _joined_draft(drafts, parts, *, title: str = ""):
    """One note out of the parts, without paying a model to staple them together.

    Each part was told to write only its own stretch and to start at a second
    level heading, so joining is mechanical (``note_join``): the note gets one
    title (the first part's if it wrote one, else ``title``), section numbers run
    on across parts, and a 「存疑」 section a user's older skill still asks for goes
    to the end once.
    A stitching pass would cost another request to do what a loop can.

    The comment above each part says which stretch of the recording it covers.
    Nothing parses it; it is there for whoever reads the markdown.

    The counts reported are the whole run's, not the last part's, so "how much of
    this recording did the note actually read" stays answerable afterwards.
    """
    if not drafts:
        raise VisualNoteError("没有生成任何笔记内容")
    first = drafts[0]
    if len(drafts) == 1:
        return replace(first, markdown=note_join.number_subheadings(first.markdown or ""))
    bodies = []
    for draft, part in zip(drafts, parts):
        span = (
            f"（{part.starts_at}–{part.ends_at}）"
            if part.starts_at and part.ends_at
            else ""
        )
        bodies.append((f"<!-- 第 {part.index}/{part.total} 部分{span} -->", (draft.markdown or "").strip()))
    markdown = note_join.join_parts(bodies, title=title)
    frames_sent = [frame for draft in drafts for frame in draft.frames_sent]
    frames_opened = [name for draft in drafts for name in draft.frames_opened]
    return replace(
        first,
        markdown=markdown,
        frames_sent=frames_sent,
        frames_opened=frames_opened,
        transcript_chars=sum(draft.transcript_chars for draft in drafts),
        transcript_chars_dropped=0,
        transcript_covered_until="",
    )


def _run_visual_note(
    task_id: str,
    *,
    keyframe_extractor: Callable[..., Any],
    client_id: str | None = None,
    api_key: str | None = None,
    claimed: bool = False,
    replace_note: bool = True,
    frame_collector: Callable[..., list[FrameInput]] = collect_frames,
    writer: Callable[..., Any] | None = None,
    channel: Channel | None = None,
    on_local_work_done: Callable[[], None] | None = None,
    note_skill: note_skills.NoteSkill | None = None,
    checker: tuple[note_coverage.Chat, str] | None = None,
    note_by: str = note_versions.REWRITE,
    base_version: str | None = None,
    reviser: note_coverage.Chat | None = None,
    planned_ranges: list[cut_timeline.KeptRange] | None = None,
) -> dict[str, Any]:
    """Read the cut file, ask Claude to write from it, record what it read.

    ``planned_ranges``: the cut is still rendering; read the original as the
    cut these ranges describe (``planned_cut_media``).

    Each part is checked for missing knowledge points once written, and what is
    missing is written back in before the parts are joined (``_covered_draft``).
    ``checker``/``reviser`` override who does that, for tests; with ``writer``
    given and neither passed, no check runs.

    ``on_local_work_done`` is called once the frames are on disk and before the
    first request to Claude: everything after it is waiting on a remote model,
    and the automatic flow uses it to hand this machine to the next recording.

    Runs to completion in the calling thread; an HTTP caller should hand it to a
    background task. Every transition is persisted, so an ordinary job poll
    shows where it is.

    ``replace_note`` is what makes this the task's note rather than another one
    beside it. It defaults to on because that is the flow's purpose, and the
    caller is expected to have said so first — the page's button carries the
    sentence, and the displaced note is kept either way.

    ``writer`` still overrides everything, for tests. Left to itself, the run
    goes through whichever channel ``visual_note_channel`` resolved, and the
    name of that channel is written into the result — so "which Claude wrote
    this, and who paid" is answerable from the stored note months later, not
    only from whatever the settings happened to be at the time.
    """
    job = get_job(task_id, client_id=client_id)
    if not job:
        raise VisualNoteError("任务不存在")
    active = channel or visual_note_channel.resolve_channel(api_key)
    write = writer if writer is not None else active.write
    media, transcript, timeline, segments = _require_eligible(
        task_id, job, api_key=api_key, channel=active, planned_ranges=planned_ranges,
    )
    if not claimed:
        claim(task_id)

    is_codex = active.name == visual_note_channel.CHANNEL_CODEX
    note_progress.start(task_id, "codex" if is_codex else "claude")
    note_progress.stage(task_id, note_progress.FRAMES)
    try:
        _store(
            task_id,
            client_id=client_id,
            state={
                "status": STATUS_RUNNING,
                "stage": "extracting",
                "started_at": _now(),
                "model": active.model,
                "provider": "openai" if is_codex else "anthropic",
                "channel": active.name,
                "channel_label": active.label,
                "media_source": media.as_dict(),
                "subtitle_timeline": timeline,
                "error": None,
            },
        )
        # No picture, no frames, and no pretending otherwise. An audio task gets a
        # note written from the subtitles of the file it actually has, recorded
        # below as transcript-only because nothing looked at a screen.
        frames = (
            frame_collector(
                task_id, media.path,
                keyframe_extractor=keyframe_extractor,
                segments=segments,
                **({"ranges": list(media.planned_ranges)} if media.planned_ranges else {}),
            )
            if media.has_video
            else []
        )
        _store(
            task_id,
            client_id=client_id,
            state={
                "stage": "writing",
                "frames_sent": [_frame_record(task_id, frame) for frame in frames],
            },
        )
        if on_local_work_done is not None:
            on_local_work_done()
        # A recording is never too long to write about, only too long for one
        # request. Truncating was the old answer and it produced the worst kind
        # of wrong result: a note that stops two thirds of the way through and
        # reads like a finished one. Each part is written from its own stretch of
        # transcript and its own pictures, and the parts are joined below.
        parts = claude_vision.transcript_parts(transcript)
        # Which rules this note was written under, read before the first
        # request; the writers read the same file a moment later.
        skill = note_skill if note_skill is not None else note_skills.load_note_skill()
        if writer is None and checker is None:
            checker = coverage_checker(api_key)
        if writer is None and reviser is None:
            from backend.core import claude_text

            found = claude_text.claude_chat(api_key)
            reviser = found[0] if found else None
        check_chat, checker_name = checker if checker else (None, "")
        from backend.core import correction_notes

        rules = correction_notes.rules_for(task_id, skill.rules, client_id)
        drafts = []
        coverage_parts = []
        for part in parts:
            # Stopped (the step, or the service) between parts: no part after
            # it is written or checked. A request already out is not waited
            # for either (``model_usage.unless_stopping``).
            model_usage.stop_if_asked()
            part = with_known_people(part, drafts)
            part_frames = claude_vision.frames_for_part(frames, part)
            note_progress.part(task_id, index=part.index, total=part.total,
                               starts_at=part.starts_at or "", ends_at=part.ends_at or "")
            if len(parts) > 1:
                _store(
                    task_id,
                    client_id=client_id,
                    state={"stage": f"writing {part.index}/{part.total}"},
                )
            part_draft = _checked_draft(write, part, part_frames, api_key=api_key, rules=rules)
            if check_chat is not None:
                model_usage.stop_if_asked()
                note_progress.stage(task_id, note_progress.CHECKING)
                _store(
                    task_id,
                    client_id=client_id,
                    state={"stage": "checking" if len(parts) == 1 else f"checking {part.index}/{part.total}"},
                )
            part_draft, part_coverage = _covered_draft(
                part_draft, part, checker=check_chat, reviser=reviser, rules=rules,
            )
            drafts.append(part_draft)
            coverage_parts.append({"part": part.index, **part_coverage})
            note_progress.part_done(task_id, index=part.index, text=part_draft.markdown or "")
        # Stopped after the last answer came back: the note is not written
        # and does not replace the one the task has. The answers are kept for
        # 接着做 (``model_answers``).
        model_usage.stop_if_asked()
        draft = _joined_draft(drafts, parts, title=note_title(job))
        cropped, frames_with_crops = apply_crops(draft.markdown, task_id, frames)
        cited = cited_frames(cropped, frames_with_crops)
        markdown = _rewrite_image_targets(cropped, task_id, frames_with_crops)
        artifact = write_text_artifact(
            task_id, VISUAL_NOTE_KIND, VISUAL_NOTE_ARTIFACT_FILENAME, markdown.rstrip() + "\n"
        )
        state: dict[str, Any] = {
            "status": STATUS_COMPLETED,
            "stage": "done",
            "markdown": markdown,
            "model": draft.model,
            "channel": active.name,
            "channel_label": active.label,
            "media_source": media.as_dict(),
            "subtitle_timeline": timeline,
            # Whether this note's own transcript carried speaker labels. Read
            # from the text that was actually sent, not from the task's
            # diarization payload: those are two different questions, and only
            # this one answers "could this note have said who spoke".
            "speaker_labeled": cut_timeline.SPEAKER_LABEL_PREAMBLE in transcript,
            "basis": BASIS_BOTH if cited else BASIS_TRANSCRIPT_ONLY,
            "basis_note": draft.basis_note,
            "skill_path": str(skill.path),
            "skill_default": skill.is_default,
            "skill_version": skill.version,
            # Offered, opened, cited — three different numbers now, and the gaps
            # between them are the interesting part. Everything distinct the
            # recording had was offered; the model opened what it judged worth a
            # look, which only a channel with a file tool can do; it cited what
            # ended up carrying a sentence. A frame cited without being opened is
            # the failure this records rather than asserts against.
            "frames_sent": [_frame_record(task_id, frame) for frame in frames],
            "frames_opened": list(getattr(draft, "frames_opened", []) or []),
            "frames_cited": [_frame_record(task_id, frame) for frame in cited],
            "cited_without_opening": sorted(
                {frame.filename for frame in cited}
                - set(getattr(draft, "frames_opened", []) or [])
            ) if getattr(draft, "frames_opened", None) else [],
            "transcript_chars": draft.transcript_chars,
            # Kept on the finished note as well as in the preview: someone reading
            # this note a week later has no preview to go back to, and a note that
            # covers half a lecture must say so on its face.
            "transcript_chars_dropped": draft.transcript_chars_dropped,
            "transcript_covered_until": draft.transcript_covered_until,
            "usage": dict(draft.usage),
            # Not shown on the page: whether a note is complete is the reader's
            # call. Kept so a note that missed something can be traced to what
            # the check said. The check's and revision's tokens are not in
            # ``usage``: the text call does not report them.
            "coverage": {"checker": checker_name, "parts": coverage_parts},
            "promoted": bool(replace_note),
            # A freshly written note is the generated one again.
            "switch_back_edited": None,
            "switch_back_written_from": None,
            "finished_at": _now(),
            "error": None,
        }
        result_fields: dict[str, Any] | None = None
        if replace_note:
            current = get_job(task_id, client_id=client_id) or {}
            current_result = current.get("result") if isinstance(current.get("result"), dict) else {}
            result_fields, state["replaced_note"] = _promotion(
                current_result, markdown, media_kind=media.kind, by=note_by,
            )
        # Asked again right before the note is stored: a stop that came while
        # its pictures were cropped and its file written does not let it
        # replace the task's note either.
        model_usage.stop_if_asked()
        return _store(
            task_id,
            client_id=client_id,
            state=state,
            artifacts={VISUAL_NOTE_KIND: artifact},
            result_fields=result_fields,
            rewrite_artifacts=bool(result_fields),
            # A caller that named the note it started from: an edit made while
            # the note was written wins, and this run is recorded as refused.
            expect_versions={"note_version": base_version} if base_version and result_fields else None,
        )
    except (VisualNoteError, ClaudeVisionError) as exc:
        _store(
            task_id,
            client_id=client_id,
            state={"status": STATUS_FAILED, "stage": "done", "error": str(exc), "finished_at": _now()},
        )
        raise VisualNoteError(str(exc), actionable=getattr(exc, "actionable", False)) from exc
    except task_stop.StepStopped:
        # The user stopped the step: the note reads stopped, not running, and
        # the task keeps the note it had. The parts' answers are kept for the
        # step (``model_answers``), so 接着做 reads them back instead of paying
        # for them again.
        _store(
            task_id,
            client_id=client_id,
            state={"status": STATUS_FAILED, "stage": "done", "error": task_steps.STOPPED_NOTE, "finished_at": _now()},
        )
        raise
    except Exception as exc:  # noqa: BLE001 - the job must not be left "running"
        logger.exception("visual note failed for %s", task_id)
        _store(
            task_id,
            client_id=client_id,
            state={
                "status": STATUS_FAILED,
                "stage": "done",
                "error": f"{type(exc).__name__}: {exc}",
                "finished_at": _now(),
            },
        )
        raise
    finally:
        note_progress.finish(task_id)
        release(task_id)


def restore_previous_note(
    task_id: str, *, client_id: str | None = None, base_version: str | None = None,
) -> dict[str, Any]:
    """Put back the note this flow replaced.

    Free, and the reason the replacement is allowed to be the default. The note
    written from the cut file stays on the record, so this is a switch between
    two notes that both exist rather than an undo that loses one.
    """
    job = get_job(task_id, client_id=client_id)
    if not job:
        raise VisualNoteError("任务不存在")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    expect = check_base(result, base_version)
    state = visual_note_state(result)
    replaced = state.get("replaced_note") if isinstance(state.get("replaced_note"), dict) else {}
    previous = str(replaced.get("previous_markdown") or "")
    if not previous.strip():
        raise VisualNoteError("没有可以恢复的上一版笔记")
    switch_back: dict[str, Any] = {}
    current = str(result.get("summary_markdown") or "")
    if current.strip() and current != str(state.get("markdown") or "") and current != previous:
        # The note being put aside is not the one this flow wrote (it was
        # edited by hand, or written another way): it becomes the note to
        # switch back to, so restoring never loses it (audit, 2026-10-18).
        switch_back = {
            "markdown": current,
            "switch_back_edited": bool(result.get("summary_edited")),
            "switch_back_written_from": result.get("summary_written_from"),
        }
    return _store(
        task_id,
        client_id=client_id,
        state={
            "promoted": False,
            "replaced_note": {**replaced, "restored_at": _now()},
            **switch_back,
        },
        result_fields={
            "summary_markdown": previous,
            "summary_skipped": False,
            "summary_status": STATUS_COMPLETED,
            "summary_error": None,
            # The stamp goes back with the note: the one recorded when it was
            # replaced, so a restored note never claims to be the frame note.
            "summary_written_from": replaced.get("previous_summary_written_from") or None,
            "summary_edited": bool(replaced.get("previous_summary_edited")),
            # Which text was generated for the restored note is not known.
            "summary_original_markdown": None,
            **note_versions.declare({"summary_markdown": previous}, note_versions.RESTORE),
        },
        rewrite_artifacts=True,
        expect_versions=expect,
    )


def use_generated_note(
    task_id: str, *, client_id: str | None = None, base_version: str | None = None,
) -> dict[str, Any]:
    """Make the already-written note the task's note again, without a new run.

    Exists so changing one's mind after a restore costs nothing. Rewriting would
    spend the user's allowance to produce a note that is already sitting in the
    result.
    """
    job = get_job(task_id, client_id=client_id)
    if not job:
        raise VisualNoteError("任务不存在")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    expect = check_base(result, base_version)
    state = visual_note_state(result)
    markdown = str(state.get("markdown") or "")
    if not markdown.strip():
        raise VisualNoteError("这个任务还没有根据剪后版本写好的笔记")
    media_source = state.get("media_source") if isinstance(state.get("media_source"), dict) else {}
    fields, replaced = _promotion(result, markdown, media_kind=media_source.get("kind"), by=note_versions.SWITCH_BACK)
    if state.get("switch_back_edited") is not None:
        # The note switched back to is the one a restore put aside, edits and all.
        fields["summary_edited"] = bool(state.get("switch_back_edited"))
        if state.get("switch_back_written_from"):
            fields["summary_written_from"] = state.get("switch_back_written_from")
    previous_record = state.get("replaced_note") if isinstance(state.get("replaced_note"), dict) else {}
    if not str(replaced.get("previous_markdown") or "").strip():
        # Nothing to keep this time round, so the earlier record is the one worth
        # holding on to — losing it would make the restore button lie.
        replaced = previous_record or replaced
    return _store(
        task_id,
        client_id=client_id,
        state={"promoted": True, "replaced_note": replaced},
        result_fields=fields,
        rewrite_artifacts=True,
        expect_versions=expect,
    )


def recover_stranded_notes() -> int:
    """Fail any visual note left saying "running" by a previous process.

    The slot lives in process memory, so a service killed mid-request leaves
    ``running`` in a result nothing will ever finish — and the entry refuses a
    task in that state, so it would be dead for good. Cleared at startup for the
    same reason ``recover_stale_jobs`` clears stranded tasks.
    """
    recovered = 0
    for job in list_jobs_by_statuses(("completed",), include_result=True):
        task_id = str(job.get("task_id") or "")
        result = dict(job.get("result") or {}) if isinstance(job.get("result"), dict) else {}
        running = is_running(result)
        # Also the gap before the note job starts: the flow marks the note
        # "pending" first, and a restart there left no running note to find, so
        # the task said a note was on its way forever and agents waited on it.
        pending_unstarted = result.get("summary_status") == "pending" and not running
        if not task_id or not (running or pending_unstarted):
            continue
        if running:
            result["visual_note"] = {
                **visual_note_state(result),
                "status": STATUS_FAILED,
                "stage": "done",
                "error": "服务重启中断了这次笔记重写，剪后的文件还在，重新发起即可。",
                "finished_at": _now(),
            }
        # The automatic flow marks the note "pending" before it starts; left
        # alone, the task would say a note is on its way forever.
        if result.get("summary_status") == "pending":
            if str(result.get("summary_markdown") or "").strip():
                result["summary_status"] = "completed"
            else:
                result["summary_status"] = "failed"
                result["summary_error"] = "服务重启中断了笔记生成，重新写一次笔记即可。"
        if update_job_result(task_id, result, client_id=job.get("client_id")):
            if str(job.get("stage") or "") == "note":
                upsert_job(task_id=task_id, status="completed", stage="done",
                           summary_status=result.get("summary_status"), client_id=job.get("client_id"))
            recovered += 1
    return recovered


__all__ = [
    "BASIS_BOTH",
    "BASIS_TRANSCRIPT_ONLY",
    "ELIGIBLE_STATUSES",
    "MEDIA_CUT",
    "MEDIA_SOURCE_UNCHANGED",
    "SUMMARY_WRITTEN_FROM",
    "VISUAL_NOTE_ARTIFACT_SUFFIXES",
    "VISUAL_NOTE_KIND",
    "CutMedia",
    "VisualNoteError",
    "cited_frames",
    "claim",
    "collect_frames",
    "cut_media",
    "describe",
    "is_running",
    "recover_stranded_notes",
    "release",
    "restore_previous_note",
    "run_visual_note",
    "use_generated_note",
    "visual_note_state",
]


# ── events ────────────────────────────────────────────────────────────────────
#
# This is how most notes are written now, and before this it left no event: the
# pipeline logged "summary skipped" and the note that followed a minute later
# was visible only on the task, which is deleted with it.

@model_usage.works_for(task_steps.NOTE)
def run_visual_note(
    task_id: str,
    *,
    client_id: str | None = None,
    trigger: str = "manual",
    on_local_work_done: Callable[[], None] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Write the note (see ``_run_visual_note``), recorded however it ends.

    ``trigger`` is ``"auto"`` for the note the flow writes after transcription
    and ``"manual"`` for the button on a finished task.
    """
    started = time.perf_counter()
    local_done: dict[str, float] = {}

    def hand_off() -> None:
        local_done["at"] = time.perf_counter()
        if on_local_work_done is not None:
            on_local_work_done()

    error: BaseException | None = None
    try:
        # The note the flow writes after transcription is the task's first
        # note; the button on a finished task rewrites one.
        note_by = note_versions.GENERATED if trigger == "auto" else note_versions.REWRITE
        return _run_visual_note(
            task_id, client_id=client_id, on_local_work_done=hand_off, note_by=note_by, **kwargs,
        )
    except BaseException as exc:
        error = exc
        raise
    finally:
        _log_visual_note(task_id, client_id, trigger=trigger, started=started,
                         local_done=local_done.get("at"), error=error)


def _raw_error(error: BaseException | None) -> str | None:
    """What the model's program said, under the sentence the user was shown."""
    while error is not None:
        raw = getattr(error, "raw_error", None)
        if raw:
            return str(raw)
        error = error.__cause__
    return None


def _log_visual_note(
    task_id: str,
    client_id: str | None,
    *,
    trigger: str,
    started: float,
    local_done: float | None,
    error: BaseException | None,
) -> None:
    job = get_job(task_id, client_id=client_id) or {}
    state = visual_note_state(job.get("result"))
    if state.get("status") == STATUS_RUNNING and error is None:
        return
    # The user stopping the step is no failure of the note: an event of its
    # own, neither failed nor completed.
    stopped = isinstance(error, task_stop.StepStopped)
    # A refusal before anything started (no transcript, already running) leaves
    # no state of its own; it is still a note that did not get written.
    failed = not stopped and (error is not None or state.get("status") == STATUS_FAILED)
    usage = state.get("usage") if isinstance(state.get("usage"), dict) else {}
    markdown = str(state.get("markdown") or "")
    log_event(
        task_id=task_id,
        event_name="visual_note_stopped" if stopped else "visual_note_failed" if failed else "visual_note_completed",
        source_type=str(job.get("source_type") or "") or None,
        summary_length=len(markdown) if markdown else None,
        stage="visual_note",
        duration_seconds=round(time.perf_counter() - started, 3),
        success=None if stopped else not failed,
        error_reason=(str(error) if error is not None else state.get("error")) or None,
        metadata=event_metadata(
            trigger=trigger,
            channel=state.get("channel"),
            model=state.get("model"),
            # The local part (picking frames) apart from the wait on Claude.
            frames_seconds=round(local_done - started, 3) if local_done else None,
            frames_sent=len(state.get("frames_sent") or []) or None,
            frames_cited=len(state.get("frames_cited") or []) or None,
            raw_error=_raw_error(error),
            transcript_chars=state.get("transcript_chars"),
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        ),
    )
