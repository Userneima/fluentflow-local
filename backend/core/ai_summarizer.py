"""Summarize Whisper transcripts with OpenAI-compatible chat providers."""

from __future__ import annotations

import os
import re
import json
import time
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Final

from dotenv import load_dotenv
from openai import OpenAI

from backend.core.ai_config import (
    DEEPSEEK_BASE_URL,
    OPENAI_BASE_URL,
    QWEN_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_QWEN_MODEL,
    DEFAULT_QWEN_VISION_MODEL,
    DEFAULT_MODEL,
    SUPPORTED_NOTE_MODES,
    CHAPTER_COVERAGE_VERSION,
    DIRECT_MODE_MAX_CHARS,
    HIGH_FIDELITY_NOTICE_CHARS,
)

# Full system prompt: FluentFlow 知识架构师（飞书云文档 Markdown）
from backend.core.ai_prompts import (
    _NOTE_OUTPUT_GUARDRAILS,
    _NOTE_SPEAKER_ATTRIBUTION,
    _EVIDENCE_SPEAKER_ATTRIBUTION,
    _NOTE_OUTPUT_LANGUAGE,
    _VISUAL_REQUEST_PLANNER_SYSTEM,
    _VISUAL_FRAME_SELECTOR_SYSTEM,
    _BATCH_CONDENSE_SYSTEM,
    _EVIDENCE_SYSTEM,
    _EVIDENCE_CONDENSE_SYSTEM,
    _CHAPTER_EVIDENCE_SYSTEM,
    _CHAPTER_OUTLINE_SYSTEM,
    _CHAPTER_NOTE_SYSTEM,
    _CHAPTER_STYLE_SYSTEM,
    _HIGH_FIDELITY_FINAL_WRAPPER,
    _BILINGUAL_SEGMENT_SYSTEM,
)
from backend.core import model_usage, note_coverage, note_progress, task_steps
from backend.core.ai_client import (
    _normalize_provider,
    _normalize_model,
    _get_client,
    _chat,
    _vision_chat,
    can_use_multimodal,
)

logger = logging.getLogger(__name__)

_PROMPT_SECTION_HEADING_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?(?:\*\*)?(提示词|系统提示词|prompt|system prompt)(?:\*\*)?\s*[:：]?\s*$",
    re.IGNORECASE,
)
_PROMPT_META_LINE_RE = re.compile(
    r"^\s{0,3}(?:[-*]\s*)?(?:\*\*)?"
    r"(角色|任务|输出要求|语言风格|writing style|output structure|constraints|role|task)"
    r"(?:\*\*)?\s*[:：]",
    re.IGNORECASE,
)
_ASSISTANT_PREFACE_RE = re.compile(
    r"^\s*(好的，?)?根据.*?(提示词|字幕|转录|语音转文字).*?(生成|整理|产出).*?(笔记|提示词).*?$"
)

# Internal evidence IDs (E001, E003、E055 …) are a chapter-coverage pipeline
# artifact and must never appear in the finished note. The model copies them
# inline in several shapes — parenthesized, bracketed, or bare, sometimes as
# 、/逗号 lists. IDs are always "E"+>=3 digits (see _normalize_evidence_items),
# so matching that shape leaves ordinary text (e.g. "E5", "H100") untouched.
_EVIDENCE_BRACKET_RE = re.compile(
    r"[ \t]*[（(【\[]\s*E\d{3,}(?:\s*[、,，]\s*E?\d{2,})*\s*[)）】\]][ \t]*"
)
_EVIDENCE_BARE_RE = re.compile(
    r"[ \t]*(?<![A-Za-z0-9])E\d{3,}(?:\s*[、,，]\s*E?\d{2,})*[ \t]*"
)
_EMPTY_BRACKETS_RE = re.compile(r"[（(【\[]\s*[)）】\]]")


def _strip_evidence_ids(text: str) -> str:
    text = _EVIDENCE_BRACKET_RE.sub("", text)
    text = _EVIDENCE_BARE_RE.sub("", text)
    text = _EMPTY_BRACKETS_RE.sub("", text)  # tidy any bracket left empty
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([，。、；：！？）】\]])", r"\1", text)  # drop space before punctuation
    return text


@dataclass(frozen=True)
class SummaryResult:
    markdown: str
    requested_mode: str
    resolved_mode: str
    transcript_length: int
    chunk_count: int
    coverage_checked: bool = False
    coverage_revision_used: bool = False
    segment_count: int | None = None
    evidence_count: int | None = None
    chapter_count: int | None = None
    important_evidence_count: int | None = None
    covered_important_evidence_count: int | None = None
    coverage_missing_count: int | None = None
    chapter_coverage: dict[str, Any] | None = None
    # What the coverage check found in the finished note (``note_coverage``):
    # how many points it listed, which the note did not say, whether they were
    # written back in. ``None`` only for an empty transcript.
    coverage: dict[str, Any] | None = None
    # The overall time limit passed after a draft existed: the note is that
    # draft, and the stages after it (style, coverage revision) did not run.
    deadline_hit: bool = False
    deadline_stage: str | None = None


@dataclass(frozen=True)
class VisualRequestPlanResult:
    requests: list[dict[str, Any]]
    raw_response: str
    provider: str
    model: str
    # How far into the recording the planner was shown. ``None`` when the whole
    # transcript fit; otherwise the end of the last segment it read, so the task
    # record can say why the later part of a long video has no frames.
    covered_until_seconds: float | None = None
    transcript_truncated: bool = False


@dataclass(frozen=True)
class VisualFrameSelectionResult:
    selections: list[dict[str, Any]]
    provider: str
    model: str


@dataclass(frozen=True)
class BilingualSegmentResult:
    segments: list[dict[str, Any]]
    translated_count: int
    chunk_count: int




class NoteDeadlineExceeded(RuntimeError):
    """Note writing ran past the overall time limit. The message is for the user."""


# The whole note, every stage included. Each request already has its own
# timeout; this is the ceiling on their sum, so a note that keeps making slow
# progress still ends instead of holding the queue for the rest of the day.
DEFAULT_NOTE_DEADLINE_SECONDS = 3600.0


def note_deadline_seconds() -> float:
    raw = (os.environ.get("FLUENTFLOW_NOTE_DEADLINE_SECONDS") or "").strip()
    try:
        value = float(raw) if raw else DEFAULT_NOTE_DEADLINE_SECONDS
    except ValueError:
        return DEFAULT_NOTE_DEADLINE_SECONDS
    return value if value >= 0 else DEFAULT_NOTE_DEADLINE_SECONDS


class _NoteDeadline:
    """Checked between stages, never inside one: a request in flight finishes or
    times out on its own, and the next stage is what does not start."""

    def __init__(self, limit_seconds: float | None = None) -> None:
        self.limit = note_deadline_seconds() if limit_seconds is None else float(limit_seconds)
        self.started = time.monotonic()

    def check(self, stage: str) -> None:
        elapsed = time.monotonic() - self.started
        if elapsed > self.limit:
            raise NoteDeadlineExceeded(
                f"写笔记超过了时间上限（{int(self.limit)} 秒，已用 {int(elapsed)} 秒，"
                f"停在「{stage}」这一步），这次没有生成笔记。可以重试，或换一个响应更快的模型。"
            )

    def out_of_time(self, stage: str, draft: str) -> bool:
        """Whether to stop polishing and keep ``draft`` as the note.

        Past the limit with a draft in hand, the draft is the note: the stages
        after it only polish, and throwing away a finished draft because the
        polish ran late left the user with no note at all. Past the limit with
        no draft yet there is nothing to keep, so that still raises.
        """
        if time.monotonic() - self.started <= self.limit:
            return False
        if not (draft or "").strip():
            self.check(stage)
        logger.warning("note deadline passed at %s; keeping the draft (%d chars)", stage, len(draft))
        return True


# A revision shorter than this share of what it was revising is a lost note, not
# a tighter one: a model that answers the revision prompt with nothing, a
# refusal, or a fragment used to replace the whole draft with that.
MIN_REVISION_RATIO = 0.4


def _accept_revision(draft: str, revised: str, *, stage: str) -> str:
    """The revision when it is a plausible rewrite of the draft, else the draft."""
    candidate = (revised or "").strip()
    if not candidate:
        logger.warning("%s returned an empty note; keeping the draft (%d chars)", stage, len(draft))
        return draft
    if len(candidate) < len(draft) * MIN_REVISION_RATIO:
        logger.warning(
            "%s returned %d chars for a %d-char draft; keeping the draft",
            stage, len(candidate), len(draft),
        )
        return draft
    return candidate


def _fill_gaps(
    client: OpenAI,
    model: str,
    prompt: str,
    note: str,
    check: note_coverage.CoverageCheck,
    deadline: _NoteDeadline,
    progress_id: str | None = None,
) -> tuple[str, bool, str | None]:
    """The note with what ``check`` found missing written back in by the same
    model under the same prompt. Returns the note, whether a revision was
    attempted, and the stage name when the time limit stopped it first. An
    unusable revision (empty, or much shorter than the note) keeps the note."""
    if not check.missing:
        return note, False, None
    if deadline.out_of_time("覆盖率审查", note):
        return note, False, "覆盖率审查"
    note_progress.stage(progress_id, note_progress.REVISING)
    revised = note_coverage.revise(
        lambda system, user: _strip_prompt_leakage(_chat(client, model, system, user, temperature=0.2)),
        prompt, note, check,
    )
    return (revised or note), True, None


def _text_checker(client: OpenAI, model: str) -> note_coverage.Chat:
    return lambda system, user: _chat(client, model, system, user, temperature=0.1)


def text_model_chat(
    *, provider: str | None = None, api_key: str | None = None, model: str | None = None, **_unused: Any,
) -> note_coverage.Chat | None:
    """A ``(system, user) -> text`` call on the configured text model, or
    ``None`` when no key for it is set. Accepts ``local_ai_kwargs()`` as is."""
    load_dotenv()
    try:
        provider_name = _normalize_provider(provider)
        client = _get_client(provider=provider_name, api_key=api_key)
    except Exception:  # noqa: BLE001 - no usable key is an answer, not an error
        return None
    return _text_checker(client, _normalize_model(provider_name, model))


def text_model_stream(
    *, provider: str | None = None, api_key: str | None = None, model: str | None = None, **_unused: Any,
) -> Callable[..., str] | None:
    """``text_model_chat`` written out as it answers: ``(system, user,
    on_text, stopped) -> answer``, ``on_text`` getting each new piece (the
    shape of ``claude_text.Stream``). ``None`` when no key is set."""
    load_dotenv()
    try:
        provider_name = _normalize_provider(provider)
        client = _get_client(provider=provider_name, api_key=api_key)
    except Exception:  # noqa: BLE001 - no usable key is an answer, not an error
        return None
    name = _normalize_model(provider_name, model)

    def stream(system: str, user: str, on_text: Callable[[str], None], stopped: Any) -> str:
        shown = [0]

        def grew(text: str) -> None:
            # shortcut: a stop only stops showing the answer; the request runs to its end and is billed, until the provider's stream can be closed from here
            if stopped.is_set():
                return
            piece = text[shown[0]:]
            shown[0] = len(text)
            if piece:
                on_text(piece)

        return _chat(client, name, system, user, temperature=0.3, on_text=grew)

    return stream


def text_model_name(*, provider: str | None = None, model: str | None = None, **_unused: Any) -> str:
    """``provider/model`` of the configured text model, as ``text_model_chat``
    resolves it. Accepts ``local_ai_kwargs()`` as is."""
    try:
        provider_name = _normalize_provider(provider)
        return f"{provider_name}/{_normalize_model(provider_name, model)}"
    except Exception:  # noqa: BLE001 - a name is a label, never a reason to fail
        return str(provider or "")


def _compose_note_system_prompt(
    system_prompt: str | None,
    *,
    speaker_labeled: bool = False,
    task_id: str | None = None,
    client_id: str | None = None,
) -> str:
    """The note skill Claude and the agent write with, plus the text-only part
    and the task's correction documents (``note_prompt``); ``system_prompt``
    is what was asked for this one note, after them. Then the guards against
    the prompt leaking into the note, and the speaker rule when the lines carry
    labels."""
    from backend.core import note_prompt

    base = note_prompt.for_text_model(task_id, client_id, extra=system_prompt)
    return (
        f"{base.rstrip()}"
        f"{_NOTE_OUTPUT_LANGUAGE}"
        f"{_NOTE_OUTPUT_GUARDRAILS}"
        f"{_NOTE_SPEAKER_ATTRIBUTION if speaker_labeled else ''}"
    )


def _looks_like_real_note_heading(line: str) -> bool:
    stripped = line.strip().lstrip("#").strip()
    if not stripped:
        return False
    blocked = {
        "提示词",
        "系统提示词",
        "prompt",
        "system prompt",
        "角色",
        "任务",
        "输出要求",
        "语言风格",
    }
    lowered = stripped.rstrip(":：").lower()
    return lowered not in blocked and not _PROMPT_META_LINE_RE.match(stripped)


def _strip_prompt_leakage(markdown: str) -> str:
    """Remove obvious prompt-template leakage while keeping the generated note."""
    lines = (markdown or "").strip().splitlines()
    if not lines:
        return ""

    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and _ASSISTANT_PREFACE_RE.match(lines[0].strip()):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)

    cleaned: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _PROMPT_SECTION_HEADING_RE.match(line):
            i += 1
            while i < len(lines):
                candidate = lines[i]
                stripped = candidate.strip()
                if stripped in {"---", "***", "___"}:
                    i += 1
                    break
                if stripped.startswith("#") and _looks_like_real_note_heading(stripped):
                    break
                i += 1
            continue
        if _PROMPT_META_LINE_RE.match(line):
            i += 1
            continue
        cleaned.append(line)
        i += 1

    return _strip_evidence_ids("\n".join(cleaned)).strip()


# Independent per-chunk / per-chapter model calls are I/O-bound and order-safe,
# so they can run concurrently instead of one-after-another. Cap concurrency to
# stay well under provider rate limits.
_MAX_PARALLEL_CALLS: Final[int] = 6


def _parallel_map(fn: Callable[[Any], Any], items: list[Any]) -> list[Any]:
    """Run fn over items concurrently, preserving input order. Exceptions
    propagate (first failure surfaces), matching the previous serial behavior."""
    if len(items) <= 1:
        return [fn(item) for item in items]
    workers = min(_MAX_PARALLEL_CALLS, len(items))
    with model_usage.CarryingExecutor(max_workers=workers) as executor:
        return list(executor.map(fn, items))


def _chunk_text(text: str, max_chars: int, overlap: int) -> list[str]:
    """按长度分段，优先在换行处断开；段间带 overlap 以减少句首截断。"""
    t = text.strip()
    if not t:
        return []
    if len(t) <= max_chars:
        return [t]

    chunks: list[str] = []
    i = 0
    n = len(t)
    while i < n:
        j = min(i + max_chars, n)
        if j < n:
            br = t.rfind("\n", i + max_chars // 2, j)
            if br != -1:
                j = br + 1
        piece = t[i:j].strip()
        if piece:
            chunks.append(piece)
        if j >= n:
            break
        i = max(i + 1, j - max(0, overlap))
    return chunks


def _chunk_indexed_segments(segments: list[dict[str, Any]], max_chars: int) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_len = 0
    for index, segment in enumerate(segments):
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        item = {"index": index, "text": text}
        item_len = len(text) + 32
        if current and current_len + item_len > max_chars:
            chunks.append(current)
            current = [item]
            current_len = item_len
        else:
            current.append(item)
            current_len += item_len
    if current:
        chunks.append(current)
    return chunks


def _extract_json_array(text: str) -> list[Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("[")
        end = raw.rfind("]")
        if start == -1 or end == -1 or end <= start:
            raise
        parsed = json.loads(raw[start : end + 1])
    if not isinstance(parsed, list):
        raise ValueError("Translation response is not a JSON array")
    return parsed


def _chat_json_array(
    client: OpenAI,
    model: str,
    system: str,
    user: str,
    *,
    temperature: float,
    retries: int = 1,
) -> list[Any]:
    """_chat + parse a JSON array, retrying on malformed model output. Models
    occasionally emit invalid JSON; a retry with slightly higher temperature
    usually breaks out of the bad pattern. Raises ValueError if all attempts
    fail so callers can decide whether to skip or abort."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        temp = temperature if attempt == 0 else min(0.6, temperature + 0.3)
        try:
            return _extract_json_array(_chat(client, model, system, user, temperature=temp))
        except ValueError as exc:  # json.JSONDecodeError is a ValueError subclass
            last_exc = exc
    raise last_exc if last_exc else ValueError("empty JSON array response")


def _extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise
        parsed = json.loads(raw[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Response is not a JSON object")
    return parsed


def _normalize_note_mode(mode: str | None) -> str:
    value = (mode or os.environ.get("FLUENTFLOW_NOTE_MODE") or "auto").strip().lower()
    if value not in SUPPORTED_NOTE_MODES:
        raise ValueError(f"Unsupported note generation mode: {mode}")
    return "direct" if value == "fast" else value




def _seconds(value: Any, fallback: float = 0.0) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return fallback


@dataclass(frozen=True)
class CompactedSegments:
    """The segments that fit the planner's input, and how far into the
    recording they reach."""

    items: list[dict[str, Any]]
    covered_until_seconds: float | None
    truncated: bool


def _compact_timestamped_segments(
    segments: list[dict[str, Any]],
    *,
    max_chars: int = 45_000,
) -> CompactedSegments:
    """Trim the transcript to what one planner request can carry.

    The budget is a prompt-size limit, so a long recording is cut off rather
    than sampled. That is a real loss: nothing past the cut can be asked for a
    screenshot. It is reported, not hidden — the result says where the planner
    stopped reading, so a note with no frames in its second half has a reason
    on record instead of looking like the model found nothing there.
    """
    compacted: list[dict[str, Any]] = []
    total_chars = 0
    truncated = False
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            continue
        text = str(segment.get("text_zh") or segment.get("text") or "").strip()
        if not text:
            continue
        start = _seconds(segment.get("start"))
        end = _seconds(segment.get("end"), start)
        item = {
            "index": index,
            "start_seconds": round(start, 1),
            "end_seconds": round(max(start, end), 1),
            "text": text[:260],
        }
        item_len = len(item["text"]) + 48
        if compacted and total_chars + item_len > max_chars:
            truncated = True
            break
        compacted.append(item)
        total_chars += item_len
    covered_until = compacted[-1]["end_seconds"] if compacted else None
    if truncated:
        logger.warning(
            "visual plan reads the transcript only up to %.0fs (%d of %d segments fit the %d-char budget)",
            covered_until or 0.0, len(compacted), len(segments), max_chars,
        )
    return CompactedSegments(items=compacted, covered_until_seconds=covered_until, truncated=truncated)


def _segment_bounds(segments: list[dict[str, Any]]) -> tuple[float, float]:
    starts: list[float] = []
    ends: list[float] = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        starts.append(_seconds(segment.get("start")))
        ends.append(_seconds(segment.get("end"), starts[-1]))
    return (min(starts) if starts else 0.0, max(ends) if ends else 0.0)


def _coerce_visual_requests(
    payload: dict[str, Any],
    segments: list[dict[str, Any]],
    *,
    max_requests: int,
) -> list[dict[str, Any]]:
    raw_items = payload.get("requests") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        return []
    min_bound, max_bound = _segment_bounds(segments)
    requests: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        note_section = str(item.get("note_section") or item.get("section") or "").strip()
        reason = str(item.get("reason") or "").strip()
        query = str(item.get("query") or reason).strip()
        if not reason or not query:
            continue
        start = _seconds(item.get("start_seconds") or item.get("start"))
        end = _seconds(item.get("end_seconds") or item.get("end"), start + 8.0)
        if max_bound > 0:
            start = min(max(start, min_bound), max_bound)
            end = min(max(end, start + 1.0), max_bound)
        if end <= start:
            end = start + 8.0
        if end - start > 60.0:
            midpoint = start + (end - start) / 2
            start = max(0.0, midpoint - 20.0)
            end = midpoint + 20.0
        priority = str(item.get("priority") or "medium").strip().lower()
        if priority not in {"high", "medium", "low"}:
            priority = "medium"
        purpose = str(item.get("purpose") or item.get("visual_purpose") or "").strip().lower()
        if purpose not in {"inline_evidence", "key_moment"}:
            purpose = "inline_evidence" if priority == "high" else "key_moment"
        try:
            max_images = min(max(int(item.get("max_images") or 1), 0), 2)
        except (TypeError, ValueError):
            max_images = 1
        if max_images <= 0:
            continue
        requests.append({
            "id": f"vr_{len(requests) + 1:03d}",
            "note_section": note_section[:120],
            "start_seconds": round(start, 1),
            "end_seconds": round(end, 1),
            "reason": reason[:240],
            "query": query[:240],
            "purpose": purpose,
            "priority": priority,
            "max_images": max_images,
        })
        if len(requests) >= max_requests:
            break
    return requests


def visual_requests_to_frame_segments(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert semantic screenshot requests into mechanical frame extraction windows."""
    segments: list[dict[str, Any]] = []
    for request in requests:
        if not isinstance(request, dict):
            continue
        segments.append({
            "start": request.get("start_seconds"),
            "end": request.get("end_seconds"),
            "text": request.get("query") or request.get("reason") or "",
            "visual_request_id": request.get("id"),
            "note_section": request.get("note_section"),
            "query": request.get("query"),
            "reason": request.get("reason"),
            "purpose": request.get("purpose"),
        })
    return segments


# How much of the note the planner is shown beside the transcript. A prompt-size
# limit, like the segment budget above, and reported the same way when it bites.
VISUAL_PLAN_SUMMARY_CHARS = 35_000


@model_usage.part_of(task_steps.NOTE, "挑截图")
def plan_visual_evidence_requests(
    summary_markdown: str,
    transcript_segments: list[dict[str, Any]],
    *,
    api_key: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    max_requests: int = 8,
) -> VisualRequestPlanResult:
    """Ask the text model where screenshots would materially improve the note."""
    provider_name = _normalize_provider(provider)
    client = _get_client(provider=provider_name, api_key=api_key)
    m = _normalize_model(provider_name, model)
    compacted = _compact_timestamped_segments(transcript_segments)
    if not summary_markdown.strip() or not compacted.items:
        return VisualRequestPlanResult(requests=[], raw_response="", provider=provider_name, model=m)
    if len(summary_markdown) > VISUAL_PLAN_SUMMARY_CHARS:
        logger.warning(
            "visual plan reads only the first %d of %d note chars",
            VISUAL_PLAN_SUMMARY_CHARS, len(summary_markdown),
        )
    user = json.dumps(
        {
            "summary_markdown": summary_markdown[:VISUAL_PLAN_SUMMARY_CHARS],
            "timestamped_segments": compacted.items,
        },
        ensure_ascii=False,
    )
    raw = _chat(client, m, _VISUAL_REQUEST_PLANNER_SYSTEM, user, temperature=0.1)
    payload = _extract_json_object(raw)
    return VisualRequestPlanResult(
        requests=_coerce_visual_requests(payload, transcript_segments, max_requests=max_requests),
        raw_response=raw,
        provider=provider_name,
        model=m,
        covered_until_seconds=compacted.covered_until_seconds if compacted.truncated else None,
        transcript_truncated=compacted.truncated,
    )


def _candidate_frames_for_request(
    request: dict[str, Any],
    frame_metadata: list[dict[str, Any]],
    *,
    max_frames: int = 8,
) -> list[dict[str, Any]]:
    request_id = str(request.get("id") or "")
    start = _seconds(request.get("start_seconds"))
    end = _seconds(request.get("end_seconds"), start)
    candidates: list[dict[str, Any]] = []
    for frame in frame_metadata:
        if not isinstance(frame, dict) or not frame.get("path"):
            continue
        frame_request_id = str(frame.get("visual_request_id") or "")
        timestamp = _seconds(frame.get("timestamp_seconds"))
        if frame_request_id and request_id and frame_request_id == request_id:
            candidates.append(frame)
        elif start <= timestamp <= max(start, end):
            candidates.append(frame)
    candidates = sorted(candidates, key=lambda item: _seconds(item.get("timestamp_seconds")))
    if len(candidates) <= max_frames:
        return candidates
    indices = [round(i * (len(candidates) - 1) / (max_frames - 1)) for i in range(max_frames)]
    return [candidates[index] for index in indices]


def _coerce_visual_frame_selection(
    payload: dict[str, Any],
    request: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    raw_items = payload.get("selected") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        return []
    filenames = {Path(str(frame.get("path"))).name: frame for frame in candidates}
    selections: list[dict[str, Any]] = []
    max_images = int(request.get("max_images") or 1)
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        filename = Path(str(item.get("filename") or "")).name
        frame = filenames.get(filename)
        if not frame:
            continue
        caption = str(item.get("caption") or item.get("reason") or request.get("reason") or "").strip()
        if not caption:
            continue
        confidence = str(item.get("confidence") or "medium").strip().lower()
        if confidence not in {"high", "medium", "low"}:
            confidence = "medium"
        if confidence == "low":
            continue
        purpose = str(item.get("purpose") or item.get("visual_purpose") or request.get("purpose") or "").strip().lower()
        if purpose not in {"inline_evidence", "key_moment"}:
            purpose = "inline_evidence" if confidence == "high" else "key_moment"
        if purpose == "inline_evidence" and confidence != "high":
            purpose = "key_moment"
        selections.append({
            "request_id": request.get("id"),
            "note_section": request.get("note_section") or "",
            "filename": filename,
            "caption": caption[:140],
            "reason": str(item.get("reason") or request.get("reason") or caption).strip()[:240],
            "confidence": confidence,
            "purpose": purpose,
            "timestamp_seconds": frame.get("timestamp_seconds"),
        })
        if len(selections) >= max_images:
            break
    return selections


@model_usage.part_of(task_steps.NOTE, "挑截图")
def select_visual_evidence_frames(
    visual_requests: list[dict[str, Any]],
    frame_metadata: list[dict[str, Any]],
    *,
    api_key: str | None = None,
    model: str | None = None,
    provider: str | None = "qwen",
    max_total_images: int = 8,
) -> VisualFrameSelectionResult:
    """Ask the vision model to choose frames inside each requested time window."""
    provider_name = _normalize_provider(provider)
    if not can_use_multimodal(provider_name):
        raise ValueError(f"Provider {provider_name} does not support multimodal")
    client = _get_client(provider=provider_name, api_key=api_key)
    # Default to a vision-capable model; the provider's plain default is text-only.
    from backend.core import model_defaults

    m = _normalize_model(
        provider_name,
        model or os.environ.get("QWEN_VISION_MODEL") or model_defaults.default_model("qwen", "vision")
        or DEFAULT_QWEN_VISION_MODEL,
    )
    selections: list[dict[str, Any]] = []
    for request in visual_requests:
        if len(selections) >= max_total_images:
            break
        candidates = _candidate_frames_for_request(request, frame_metadata)
        image_paths = [str(frame["path"]) for frame in candidates if frame.get("path")]
        if not image_paths:
            continue
        user = json.dumps(
            {
                "request": request,
                "candidate_frames": [
                    {
                        "filename": Path(str(frame.get("path"))).name,
                        "timestamp_seconds": frame.get("timestamp_seconds"),
                    }
                    for frame in candidates
                ],
            },
            ensure_ascii=False,
        )
        raw = _vision_chat(client, m, _VISUAL_FRAME_SELECTOR_SYSTEM, user, image_paths, temperature=0.1)
        payload = _extract_json_object(raw)
        selections.extend(_coerce_visual_frame_selection(payload, request, candidates))
    return VisualFrameSelectionResult(
        selections=selections[:max_total_images],
        provider=provider_name,
        model=m,
    )


def _resolve_note_mode(mode: str, transcript_length: int) -> str:
    if mode != "auto":
        return mode
    # Long-note default is chapter_coverage: on real transcripts it gave the best
    # important-point coverage with the fewest hallucinations, and after
    # parallelization it is no slower than high_fidelity (2026-07-09 evaluation,
    # see docs/note_pipeline_evaluation.md). high_fidelity stays available as an
    # explicit choice.
    return "direct" if transcript_length <= DIRECT_MODE_MAX_CHARS else "chapter_coverage"


def _chapter_segments(text: str, max_chars: int) -> list[dict[str, Any]]:
    t = text.strip()
    if not t:
        return []
    segments: list[dict[str, Any]] = []
    i = 0
    n = len(t)
    while i < n:
        j = min(i + max_chars, n)
        if j < n:
            br = t.rfind("\n", i + max_chars // 2, j)
            if br != -1:
                j = br + 1
        raw_piece = t[i:j]
        piece = raw_piece.strip()
        if piece:
            leading = len(raw_piece) - len(raw_piece.lstrip())
            trailing = len(raw_piece) - len(raw_piece.rstrip())
            segments.append({
                "segment_id": f"S{len(segments) + 1:03d}",
                "order": len(segments) + 1,
                "char_start": i + leading,
                "char_end": j - trailing,
                "text": piece,
            })
        if j >= n:
            break
        i = max(i + 1, j)
    return segments


def _coerce_importance(value: Any) -> int:
    try:
        return min(max(int(value), 1), 5)
    except (TypeError, ValueError):
        return 3


def _normalize_string_list(value: Any, *, limit: int = 12) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()][:limit]
    if isinstance(value, str) and value.strip():
        return [value.strip()[:240]]
    return []


def _normalize_evidence_items(
    raw_items: list[Any],
    valid_segment_ids: set[str],
    *,
    start_index: int = 0,
) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    allowed_types = {"concept", "argument", "method", "example", "metric", "action", "detail"}
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        segment_ids = [
            segment_id
            for segment_id in _normalize_string_list(item.get("source_segment_ids") or item.get("sourceSegmentIds"))
            if segment_id in valid_segment_ids
        ]
        evidence_type = str(item.get("type") or "detail").strip()
        if evidence_type not in allowed_types:
            evidence_type = "detail"
        evidence.append({
            "evidence_id": f"E{start_index + len(evidence) + 1:03d}",
            "source_segment_ids": segment_ids,
            "type": evidence_type,
            "text": text[:1200],
            "importance": _coerce_importance(item.get("importance")),
            "keywords": _normalize_string_list(item.get("keywords"), limit=8),
            "quote": str(item.get("quote") or "").strip()[:500],
        })
    return evidence


def _compact_evidence_view(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "evidence_id": item["evidence_id"],
            "order": idx + 1,
            "type": item.get("type"),
            "importance": item.get("importance"),
            "text": item.get("text"),
            "keywords": item.get("keywords") or [],
        }
        for idx, item in enumerate(evidence)
    ]


def _normalize_chapters(raw_items: list[Any], evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    valid_ids = {str(item.get("evidence_id")) for item in evidence}
    chapters: list[dict[str, Any]] = []
    assigned: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        used_ids = [
            evidence_id
            for evidence_id in _normalize_string_list(item.get("used_evidence_ids") or item.get("usedEvidenceIds"), limit=200)
            if evidence_id in valid_ids
        ]
        if not used_ids:
            continue
        chapter_id = f"CH{len(chapters) + 1:02d}"
        chapters.append({
            "chapter_id": chapter_id,
            "title": title[:80],
            "purpose": str(item.get("purpose") or "").strip()[:240],
            "used_evidence_ids": used_ids,
        })
        assigned.update(used_ids)

    missing = [item["evidence_id"] for item in evidence if item["evidence_id"] not in assigned]
    if chapters and missing:
        chapters[-1]["used_evidence_ids"] = [*chapters[-1]["used_evidence_ids"], *missing]
    if chapters:
        return chapters

    return [{
        "chapter_id": "CH01",
        "title": "完整覆盖笔记",
        "purpose": "按原文顺序整理全部重要证据。",
        "used_evidence_ids": [item["evidence_id"] for item in evidence],
    }]


def _range_from_source_segments(source_segment_ids: list[str], segments_by_id: dict[str, dict[str, Any]]) -> dict[str, int | None]:
    starts: list[int] = []
    ends: list[int] = []
    for segment_id in source_segment_ids:
        segment = segments_by_id.get(segment_id)
        if not segment:
            continue
        if isinstance(segment.get("char_start"), int):
            starts.append(segment["char_start"])
        if isinstance(segment.get("char_end"), int):
            ends.append(segment["char_end"])
    return {
        "char_start": min(starts) if starts else None,
        "char_end": max(ends) if ends else None,
    }


def _build_chapter_coverage_table(
    *,
    segments: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    chapters: list[dict[str, Any]],
    in_note_ids: set[str],
    important_ids: set[str],
    uncovered_important: list[str],
    coverage_checked: bool,
    coverage_revision_used: bool,
    coverage_missing_count: int | None,
) -> dict[str, Any]:
    """``in_note_ids`` is what the coverage check found in the written note,
    before any revision added the rest; ``covered_by_chapter_ids`` is only the
    plan, which chapter each piece was handed to."""
    segments_by_id = {str(segment.get("segment_id")): segment for segment in segments}
    chapter_ids_by_evidence: dict[str, list[str]] = {}
    for chapter in chapters:
        chapter_id = str(chapter.get("chapter_id") or "")
        for evidence_id in chapter.get("used_evidence_ids") or []:
            chapter_ids_by_evidence.setdefault(str(evidence_id), []).append(chapter_id)

    segment_table = [
        {
            "segment_id": segment.get("segment_id"),
            "order": segment.get("order"),
            "char_start": segment.get("char_start"),
            "char_end": segment.get("char_end"),
            "char_count": len(str(segment.get("text") or "")),
            "text_preview": str(segment.get("text") or "").strip()[:240],
        }
        for segment in segments
    ]

    evidence_table: list[dict[str, Any]] = []
    evidence_by_id = {str(item.get("evidence_id")): item for item in evidence}
    for order, item in enumerate(evidence, 1):
        evidence_id = str(item.get("evidence_id") or f"E{order:03d}")
        source_ids = [str(value) for value in item.get("source_segment_ids") or [] if str(value)]
        source_range = _range_from_source_segments(source_ids, segments_by_id)
        evidence_table.append({
            "evidence_id": evidence_id,
            "order": order,
            "type": item.get("type") or "detail",
            "importance": _coerce_importance(item.get("importance")),
            "text": str(item.get("text") or "").strip(),
            "keywords": item.get("keywords") or [],
            "quote": str(item.get("quote") or "").strip(),
            "source_segment_ids": source_ids,
            "char_start": source_range["char_start"],
            "char_end": source_range["char_end"],
            "covered": evidence_id in in_note_ids if coverage_checked else None,
            "covered_by_chapter_ids": chapter_ids_by_evidence.get(evidence_id, []),
        })

    chapter_table: list[dict[str, Any]] = []
    for order, chapter in enumerate(chapters, 1):
        used_ids = [str(value) for value in chapter.get("used_evidence_ids") or [] if str(value) in evidence_by_id]
        source_ids: list[str] = []
        for evidence_id in used_ids:
            source_ids.extend(str(value) for value in evidence_by_id[evidence_id].get("source_segment_ids") or [] if str(value))
        source_ids = list(dict.fromkeys(source_ids))
        source_range = _range_from_source_segments(source_ids, segments_by_id)
        important_count = sum(1 for evidence_id in used_ids if evidence_id in important_ids)
        chapter_table.append({
            "chapter_id": chapter.get("chapter_id") or f"CH{order:02d}",
            "order": order,
            "title": str(chapter.get("title") or "").strip(),
            "purpose": str(chapter.get("purpose") or "").strip(),
            "evidence_ids": used_ids,
            "evidence_count": len(used_ids),
            "important_evidence_count": important_count,
            "source_segment_ids": source_ids,
            "char_start": source_range["char_start"],
            "char_end": source_range["char_end"],
        })

    return {
        "chapter_coverage_version": CHAPTER_COVERAGE_VERSION,
        "summary": {
            "segment_count": len(segments),
            "evidence_count": len(evidence),
            "chapter_count": len(chapters),
            "important_evidence_count": len(important_ids),
            "covered_important_evidence_count": (
                len(important_ids) - len(uncovered_important) if coverage_checked else None
            ),
            "coverage_missing_count": coverage_missing_count,
            "coverage_checked": coverage_checked,
            "coverage_revision_used": coverage_revision_used,
        },
        "segments": segment_table,
        "evidence": evidence_table,
        "chapters": chapter_table,
        "missing_important_evidence_ids": uncovered_important,
    }


_CN_DIGITS: Final[str] = "零一二三四五六七八九"

# Only strips a leading heading NUMBER prefix (一、/ 第一、/ 3. / 3.1), never a
# title that merely starts with a number word like "十亿美金".
_LEADING_HEADING_NUMBER_RE = re.compile(
    r"^\s*(?:"
    r"第?\s*[一二三四五六七八九十百零]+\s*[、.．)）]\s*"
    r"|\d+(?:[.．]\d+)+\s*"
    r"|\d+\s*[、.．)）]\s*"
    r")"
)


def _cn_number(n: int) -> str:
    if n <= 0:
        return str(n)
    if n < 10:
        return _CN_DIGITS[n]
    if n < 20:
        return "十" + (_CN_DIGITS[n - 10] if n > 10 else "")
    tens, ones = divmod(n, 10)
    return _CN_DIGITS[tens] + "十" + (_CN_DIGITS[ones] if ones else "")


def _renumber_chapter_headings(markdown: str) -> str:
    """Give chapter-coverage notes one consistent numbered hierarchy: top-level
    chapters become '## 一、…', their sub-sections '### x.y …'. The mode builds
    chapters independently, so it otherwise loses unified numbering (uses bare
    '#' per chapter with no numbers). Deterministic, so it never depends on the
    model getting numbering right."""
    lines = markdown.splitlines()
    depths = [len(m.group(1)) for line in lines if (m := re.match(r"^(#{1,6})\s+\S", line))]
    if not depths:
        return markdown
    top = min(depths)
    # A single top-level heading above deeper ones is the document title, not a
    # chapter — keep it as '#' and treat the next level as the chapters.
    has_deeper = any(d > top for d in depths)
    title_depth = top if (depths.count(top) == 1 and has_deeper) else None
    section_depth = min((d for d in depths if d > top), default=top) if title_depth else top
    sec = 0
    sub = 0
    out: list[str] = []
    for line in lines:
        m = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        if not m:
            out.append(line)
            continue
        depth = len(m.group(1))
        title = _LEADING_HEADING_NUMBER_RE.sub("", m.group(2)).strip()
        if title_depth is not None and depth == title_depth:
            out.append(f"# {title}")
        elif depth <= section_depth:
            sec += 1
            sub = 0
            out.append(f"## {_cn_number(sec)}、{title}")
        else:
            if sec == 0:
                sec = 1
            sub += 1
            # Numbered （一）（二） with every other note (number_subheadings).
            out.append(f"### {title}")
    return "\n".join(out)


def _run_chapter_coverage_mode(
    client: OpenAI,
    model: str,
    prompt: str,
    transcript_text: str,
    *,
    segment_chars: int,
    max_final_input_chars: int,
    speaker_labeled: bool = False,
    deadline: _NoteDeadline | None = None,
    progress_id: str | None = None,
) -> SummaryResult:
    """``prompt`` is the whole note prompt (``_compose_note_system_prompt``):
    each chapter and the stitching read it after their own short task, so a
    long recording is written by the same rules as a short one."""
    deadline = deadline or _NoteDeadline()
    segments = _chapter_segments(transcript_text, segment_chars)
    valid_segment_ids = {segment["segment_id"] for segment in segments}
    # Attribution has to survive every hop: evidence extraction reads the
    # prefixed lines, chapter writing reads only the extracted evidence, and the
    # style pass rewrites the whole draft. A rule on just one of them loses it.
    evidence_system = _CHAPTER_EVIDENCE_SYSTEM + (_EVIDENCE_SPEAKER_ATTRIBUTION if speaker_labeled else "")
    chapter_note_system = _CHAPTER_NOTE_SYSTEM + "\n\n# 写法\n\n" + prompt
    chapter_style_system = _CHAPTER_STYLE_SYSTEM + "\n\n# 写法\n\n" + prompt

    note_progress.reading(progress_id, total=len(segments))

    def _extract_segment_evidence(batch: dict[str, Any]) -> list[Any]:
        payload = json.dumps([batch], ensure_ascii=False)
        try:
            return _chat_json_array(client, model, evidence_system, payload, temperature=0.1)
        except ValueError:
            # One malformed chunk must not sink the whole note — skip it and keep
            # the rest. Logged (not silent) so lost coverage is visible.
            logger.warning(
                "Chapter-coverage evidence extraction returned unparseable JSON for "
                "segment %s; skipping it.", batch.get("segment_id"),
            )
            return []
        finally:
            note_progress.reading(progress_id, done_one=True)

    # Extract each segment's evidence concurrently, then assign stable sequential
    # IDs in the original order so downstream references stay deterministic.
    raw_batches = _parallel_map(_extract_segment_evidence, segments)
    evidence: list[dict[str, Any]] = []
    for raw_items in raw_batches:
        evidence.extend(_normalize_evidence_items(raw_items, valid_segment_ids, start_index=len(evidence)))

    if not evidence:
        raise ValueError("Chapter coverage evidence extraction returned no usable evidence")
    deadline.check("提取证据")

    note_progress.stage(progress_id, note_progress.PLANNING)
    outline_payload = json.dumps(_compact_evidence_view(evidence), ensure_ascii=False)
    raw_chapters = _chat_json_array(client, model, _CHAPTER_OUTLINE_SYSTEM, outline_payload, temperature=0.1)
    chapters = _normalize_chapters(raw_chapters, evidence)
    evidence_by_id = {item["evidence_id"]: item for item in evidence}

    def _chapter_evidence_for(chapter: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            evidence_by_id[evidence_id]
            for evidence_id in chapter["used_evidence_ids"]
            if evidence_id in evidence_by_id
        ]

    def _write_chapter(indexed: tuple[int, dict[str, Any]]) -> str:
        index, chapter = indexed
        user = json.dumps({
            "chapter_id": chapter["chapter_id"],
            "title": chapter["title"],
            "purpose": chapter.get("purpose") or "",
            "evidence": _chapter_evidence_for(chapter),
        }, ensure_ascii=False)
        with note_progress.showing(progress_id, f"chapter:{index}"):
            written = _strip_prompt_leakage(_chat(client, model, chapter_note_system, user, temperature=0.2))
        note_progress.text(progress_id, f"chapter:{index}", written)
        note_progress.chapter_done(progress_id, index)
        return written

    deadline.check("规划章节")
    note_progress.chapters(progress_id, [str(chapter.get("title") or "") for chapter in chapters])
    # Each chapter is written independently from its own evidence; run concurrently, keep order.
    chapter_notes: list[str] = _parallel_map(_write_chapter, list(enumerate(chapters)))

    draft = "\n\n".join(note for note in chapter_notes if note.strip())
    deadline_stage: str | None = None
    if deadline.out_of_time("写各章", draft):
        deadline_stage = "写各章"
        final_note = draft
    else:
        note_progress.stage(progress_id, note_progress.UNIFYING)
        final_note = _accept_revision(
            draft,
            _strip_prompt_leakage(_chat(client, model, chapter_style_system, draft, temperature=0.2)),
            stage="style unification",
        )
        if deadline.out_of_time("统一文风", final_note):
            deadline_stage = "统一文风"

    important_ids = {item["evidence_id"] for item in evidence if int(item.get("importance") or 0) >= 4}
    # Every piece of evidence is checked against the note as it now reads, not
    # against the chapter plan: a point assigned to a chapter whose writer left
    # it out is missing from the note, and only the final text can say so.
    coverage_check = note_coverage.CoverageCheck(checked=False, point_count=len(evidence))
    coverage_revision_used = False
    if deadline_stage is None:
        note_progress.stage(progress_id, note_progress.CHECKING)
        coverage_check = note_coverage.check_against_points(
            _text_checker(client, model),
            [{"id": item["evidence_id"], "text": item["text"], "source": item.get("quote") or ""} for item in evidence],
            final_note,
            rules=prompt,
        )
        revised_note, coverage_revision_used, deadline_stage = _fill_gaps(
            client, model, prompt, final_note, coverage_check, deadline, progress_id,
        )
        coverage_record = coverage_check.as_record(revised=revised_note != final_note)
        final_note = revised_note
    else:
        coverage_record = note_coverage.unchecked(f"时间上限在「{deadline_stage}」用完")
    coverage_checked = coverage_check.checked
    missing_ids = {item["id"] for item in coverage_check.missing}
    in_note_ids = (
        {item["evidence_id"] for item in evidence} - missing_ids - set(coverage_check.unchecked_ids)
        if coverage_checked else set()
    )
    uncovered_important = sorted(important_ids - in_note_ids)
    missing_count = len(missing_ids) if coverage_checked else None

    # Chapters are written independently, so normalize the assembled note into
    # one consistent numbered hierarchy (## 一、, then ### （一） at the end).
    final_note = _renumber_chapter_headings(final_note)

    chapter_coverage = _build_chapter_coverage_table(
        segments=segments,
        evidence=evidence,
        chapters=chapters,
        in_note_ids=in_note_ids,
        important_ids=important_ids,
        uncovered_important=uncovered_important,
        coverage_checked=coverage_checked,
        coverage_revision_used=coverage_revision_used,
        coverage_missing_count=missing_count,
    )

    return SummaryResult(
        markdown=final_note,
        requested_mode="chapter_coverage",
        resolved_mode="chapter_coverage",
        transcript_length=len(transcript_text),
        chunk_count=len(segments),
        coverage_checked=coverage_checked,
        coverage_revision_used=coverage_revision_used,
        segment_count=len(segments),
        evidence_count=len(evidence),
        chapter_count=len(chapters),
        important_evidence_count=len(important_ids),
        covered_important_evidence_count=(len(important_ids) - len(uncovered_important)) if coverage_checked else None,
        coverage_missing_count=missing_count,
        chapter_coverage=chapter_coverage,
        coverage=coverage_record,
        deadline_hit=deadline_stage is not None,
        deadline_stage=deadline_stage,
    )


def _condense_interim_drafts(
    client: OpenAI,
    model: str,
    drafts: list[str],
    *,
    max_batch_chars: int,
) -> str:
    """当中间稿总长过大时，分批压缩为一份合并要点，再交给终稿系统提示。"""
    if not drafts:
        return ""
    if len(drafts) == 1:
        return drafts[0]

    batches: list[str] = []
    buf: list[str] = []
    size = 0
    sep = "\n\n---\n\n"
    for d in drafts:
        add = len(d) + (len(sep) if buf else 0)
        if buf and size + add > max_batch_chars:
            batches.append(sep.join(buf))
            buf = [d]
            size = len(d)
        else:
            buf.append(d)
            size += add
    if buf:
        batches.append(sep.join(buf))

    condensed = [_chat(client, model, _BATCH_CONDENSE_SYSTEM, b) for b in batches]
    if len(condensed) == 1:
        return condensed[0]
    joined = "\n\n===\n\n".join(condensed)
    if len(joined) <= max_batch_chars:
        return _chat(client, model, _BATCH_CONDENSE_SYSTEM, joined)
    # 最后一层：再压一次
    return _chat(client, model, _BATCH_CONDENSE_SYSTEM, joined[: max_batch_chars])


def _condense_evidence(
    client: OpenAI,
    model: str,
    evidence_items: list[str],
    *,
    max_batch_chars: int,
) -> str:
    if not evidence_items:
        return ""
    joined = "\n\n---\n\n".join(evidence_items)
    if len(joined) <= max_batch_chars:
        return joined
    condensed = _condense_interim_drafts(
        client,
        model,
        evidence_items,
        max_batch_chars=max_batch_chars,
    )
    return _chat(client, model, _EVIDENCE_CONDENSE_SYSTEM, condensed)


@model_usage.part_of(task_steps.NOTE, "写正文")
def summarize_transcript_with_metadata(transcript: str, **kwargs: Any) -> SummaryResult:
    """Generate a note and return mode/chunk metadata for product analysis.
    Third level headings come out numbered （一）（二） within each chapter,
    whichever mode wrote the note (owner, 2026-10-21)."""
    from dataclasses import replace

    from backend.core.note_join import number_subheadings

    # Which task's note this is, for the page's progress: the caller's task,
    # else the task the call is made for. Not passed on as ``task_id``, which
    # also brings that task's correction documents into the rules.
    progress_id = str(kwargs.get("task_id") or model_usage.current().task_id or "") or None
    with note_progress.tracking(progress_id, "text"):
        result = _summarize_transcript_with_metadata(transcript, progress_id=progress_id, **kwargs)
    return replace(result, markdown=number_subheadings(result.markdown or ""))


def _summarize_transcript_with_metadata(
    transcript: str,
    *,
    api_key: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    system_prompt: str | None = None,
    note_mode: str | None = None,
    max_final_input_chars: int = 55_000,
    interim_batch_cap: int = 28_000,
    evidence_chunk_chars: int = 8_000,
    evidence_overlap: int = 300,
    speaker_labeled: bool = False,
    task_id: str | None = None,
    client_id: str | None = None,
    progress_id: str | None = None,
) -> SummaryResult:
    """Generate a note and return mode/chunk metadata for product analysis.

    ``task_id`` brings the task's correction documents into the rules.
    Set ``speaker_labeled`` when ``transcript`` carries「说话人 A：」line prefixes:
    every prompt in the chain then gets the attribution rule, so the labels
    survive evidence extraction instead of being dropped mid-pipeline.
    """
    load_dotenv()
    deadline = _NoteDeadline()
    provider_name = _normalize_provider(provider)
    client = _get_client(provider=provider_name, api_key=api_key)
    m = _normalize_model(provider_name, model)
    prompt = _compose_note_system_prompt(system_prompt, speaker_labeled=speaker_labeled, task_id=task_id, client_id=client_id)
    normalized_mode = _normalize_note_mode(note_mode)
    transcript_text = transcript.strip()
    transcript_length = len(transcript_text)
    resolved_mode = _resolve_note_mode(normalized_mode, transcript_length)
    if not transcript_text:
        return SummaryResult(
            markdown="",
            requested_mode=normalized_mode,
            resolved_mode=resolved_mode,
            transcript_length=0,
            chunk_count=0,
        )

    if resolved_mode == "direct":
        note_progress.stage(progress_id, note_progress.WRITING)
        with note_progress.showing(progress_id, "draft"):
            draft = _strip_prompt_leakage(_chat(client, m, prompt, transcript_text))
        if not draft.strip() or deadline.out_of_time("写笔记", draft):
            return SummaryResult(
                markdown=draft,
                requested_mode=normalized_mode,
                resolved_mode=resolved_mode,
                transcript_length=transcript_length,
                chunk_count=1,
                coverage=note_coverage.unchecked("没有笔记可查" if not draft.strip() else "时间上限在「写笔记」用完"),
                deadline_hit=bool(draft.strip()),
                deadline_stage="写笔记" if draft.strip() else None,
            )
        note_progress.stage(progress_id, note_progress.CHECKING)
        check = note_coverage.check_against_transcript(_text_checker(client, m), transcript_text, draft, rules=prompt)
        final_note, revision_used, deadline_stage = _fill_gaps(client, m, prompt, draft, check, deadline, progress_id)
        return SummaryResult(
            markdown=final_note,
            requested_mode=normalized_mode,
            resolved_mode=resolved_mode,
            transcript_length=transcript_length,
            chunk_count=1,
            coverage_checked=check.checked,
            coverage_revision_used=revision_used,
            coverage_missing_count=check.missing_count if check.checked else None,
            coverage=check.as_record(revised=final_note != draft),
            deadline_hit=deadline_stage is not None,
            deadline_stage=deadline_stage,
        )

    if resolved_mode == "chapter_coverage":
        return _run_chapter_coverage_mode(
            client,
            m,
            prompt,
            transcript_text,
            segment_chars=evidence_chunk_chars,
            max_final_input_chars=max_final_input_chars,
            speaker_labeled=speaker_labeled,
            deadline=deadline,
            progress_id=progress_id,
        )

    chunks = _chunk_text(transcript_text, evidence_chunk_chars, evidence_overlap)
    total = len(chunks)

    evidence_system = _EVIDENCE_SYSTEM + (_EVIDENCE_SPEAKER_ATTRIBUTION if speaker_labeled else "")

    note_progress.reading(progress_id, total=total)

    def _extract_evidence(indexed_chunk: tuple[int, str]) -> str:
        idx, chunk = indexed_chunk
        user = f"这是整段转录的第 {idx + 1}/{total} 部分，请提取证据。\n\n{chunk}"
        try:
            return _chat(client, m, evidence_system, user, temperature=0.2)
        finally:
            note_progress.reading(progress_id, done_one=True)

    # Each chunk's extraction is independent; run them concurrently but keep order.
    evidence_items: list[str] = _parallel_map(_extract_evidence, list(enumerate(chunks)))
    deadline.check("提取证据")

    evidence = "\n\n---\n\n".join(
        f"## 片段 {idx + 1}/{total}\n{item}" for idx, item in enumerate(evidence_items)
    )
    if len(_HIGH_FIDELITY_FINAL_WRAPPER + evidence) > max_final_input_chars:
        evidence = _condense_evidence(
            client,
            m,
            evidence_items,
            max_batch_chars=interim_batch_cap,
        )

    deadline.check("整理证据")
    note_progress.stage(progress_id, note_progress.WRITING)
    with note_progress.showing(progress_id, "draft"):
        draft = _strip_prompt_leakage(_chat(client, m, prompt, _HIGH_FIDELITY_FINAL_WRAPPER + evidence))
    deadline_stage: str | None = "写初稿" if deadline.out_of_time("写初稿", draft) else None
    # Checked against the transcript itself, not the condensed evidence: the
    # condensing is where a long recording's details are most likely lost.
    coverage_revision_used = False
    final_note = draft
    if deadline_stage is None:
        note_progress.stage(progress_id, note_progress.CHECKING)
        check = note_coverage.check_against_transcript(_text_checker(client, m), transcript_text, draft, rules=prompt)
        final_note, coverage_revision_used, deadline_stage = _fill_gaps(
            client, m, prompt, draft, check, deadline, progress_id,
        )
        coverage_checked = check.checked
        coverage_record = check.as_record(revised=final_note != draft)
        missing_count = check.missing_count if check.checked else None
    else:
        coverage_checked = False
        coverage_record = note_coverage.unchecked(f"时间上限在「{deadline_stage}」用完")
        missing_count = None

    return SummaryResult(
        markdown=final_note,
        requested_mode=normalized_mode,
        resolved_mode=resolved_mode,
        transcript_length=transcript_length,
        chunk_count=total,
        coverage_checked=coverage_checked,
        coverage_revision_used=coverage_revision_used,
        coverage_missing_count=missing_count,
        coverage=coverage_record,
        deadline_hit=deadline_stage is not None,
        deadline_stage=deadline_stage,
    )


def _int_from_any(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@model_usage.part_of(task_steps.CORRECT, "翻译")
def generate_bilingual_segments_zh(
    segments: list[dict[str, Any]],
    *,
    api_key: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    max_chunk_chars: int = 8_000,
    chat: Callable[[str, str], str] | None = None,
) -> BilingualSegmentResult:
    """Merge adjacent English fragments into readable bilingual subtitle segments.

    ``chat`` replaces the text model with another ``(system, user) -> text``
    writer, which is how Claude translates when no text-model key is set.
    """
    load_dotenv()
    source_segments = [dict(segment) for segment in segments if isinstance(segment, dict)]
    if not source_segments:
        return BilingualSegmentResult(segments=[], translated_count=0, chunk_count=0)

    if chat is None:
        provider_name = _normalize_provider(provider)
        client = _get_client(provider=provider_name, api_key=api_key)
        m = _normalize_model(provider_name, model)

        def chat(system: str, user: str) -> str:
            return _chat(client, m, system, user, temperature=0.1)
    chunks = _chunk_indexed_segments(source_segments, max_chunk_chars)
    merged_segments: list[dict[str, Any]] = []
    consumed_until = -1

    # How many chunks have answered, so the card measures the wait from the
    # last answer, not from the start of the step (``model_usage.MODEL_BATCHES``).
    model_usage.record_batches("translation", 0, len(chunks), answered=False)
    for number, chunk in enumerate(chunks, start=1):
        payload = json.dumps(chunk, ensure_ascii=False)
        generated = _extract_json_array(chat(_BILINGUAL_SEGMENT_SYSTEM, payload))
        model_usage.record_batches("translation", number, len(chunks))
        chunk_indices = [int(item["index"]) for item in chunk if "index" in item]
        if not chunk_indices:
            continue
        chunk_start = min(chunk_indices)
        chunk_end = max(chunk_indices)
        for item in generated:
            if not isinstance(item, dict):
                continue
            start_index = _int_from_any(
                item.get("start_index")
                if item.get("start_index") is not None
                else item.get("startIndex")
            )
            end_index = _int_from_any(
                item.get("end_index")
                if item.get("end_index") is not None
                else item.get("endIndex")
            )
            if start_index is None:
                continue
            if end_index is None:
                end_index = start_index
            start_index = max(chunk_start, start_index)
            end_index = min(chunk_end, end_index)
            if end_index < start_index or start_index <= consumed_until:
                continue
            source_slice = source_segments[start_index : end_index + 1]
            if not source_slice:
                continue
            text_en = str(item.get("text_en") or item.get("text") or "").strip()
            text_zh = str(item.get("text_zh") or item.get("zh") or "").strip()
            if not text_en:
                text_en = " ".join(str(segment.get("text") or "").strip() for segment in source_slice).strip()
            if not text_en or not text_zh:
                continue
            segment: dict[str, Any] = {
                "start": source_slice[0].get("start"),
                "end": source_slice[-1].get("end"),
                "text": text_en,
                "text_zh": text_zh,
                "source_start_index": start_index,
                "source_end_index": end_index,
            }
            speakers = [str(s.get("speaker")) for s in source_slice if s.get("speaker")]
            if speakers and len(set(speakers)) == 1:
                segment["speaker"] = speakers[0]
            merged_segments.append(segment)
            consumed_until = end_index

    return BilingualSegmentResult(
        segments=merged_segments,
        translated_count=len(merged_segments),
        chunk_count=len(chunks),
    )


__all__ = [
    "DEEPSEEK_BASE_URL",
    "OPENAI_BASE_URL",
    "QWEN_BASE_URL",
    "DEFAULT_MODEL",
    "DEFAULT_DEEPSEEK_MODEL",
    "DEFAULT_OPENAI_MODEL",
    "DEFAULT_QWEN_MODEL",
    "DIRECT_MODE_MAX_CHARS",
    "HIGH_FIDELITY_NOTICE_CHARS",
    "SummaryResult",
    "VisualRequestPlanResult",
    "VisualFrameSelectionResult",
    "NoteDeadlineExceeded",
    "BilingualSegmentResult",
    "can_use_multimodal",
    "generate_bilingual_segments_zh",
    "plan_visual_evidence_requests",
    "select_visual_evidence_frames",
    "summarize_transcript_with_metadata",
    "visual_requests_to_frame_segments",
]
