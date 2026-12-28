"""Detect catastrophic omissions and continuous audible gaps, not accuracy.

Healthy transcripts skip WAV inspection completely. When audible coverage drops
too low or a long continuous audible stretch produces no words, this module
builds the recovery plan: full no-VAD retry when most of the recording is
missing or omissions are scattered, or targeted slice retries for localized
continuous gaps.
"""
from __future__ import annotations

import dataclasses
import os
import wave
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from backend.core.local_error_diagnostics import INCOMPLETE_TRANSCRIPT
from backend.core.local_stt import TranscriptionResult, _normalize_for_repeat_filter

_WINDOW = 30
_MIN_DURATION = 300
_MIN_ACTIVE_WINDOWS = 6
_LOW_COVERAGE_RATIO = 0.40
_FULL_RETRY_COVERAGE_RATIO = 0.15
_MIN_GAP_WINDOWS = 6
_FULL_RETRY_GAP_SHARE = 0.75
_RECOVERY_COVERAGE_RATIO = 0.60
_GAP_ACCEPT_COVERAGE_RATIO = 0.50


@dataclass(frozen=True)
class GapSpan:
    start_sec: float
    end_sec: float
    active_windows: frozenset[int]


@dataclass(frozen=True)
class RecoveryPlan:
    mode: Literal["full", "gaps"]
    active: frozenset[int]
    gaps: tuple[GapSpan, ...]


def _covered(result: TranscriptionResult) -> set[int]:
    # Count a line only once: repeated hallucinations must not buy coverage.
    seen = set()
    windows = set()
    for segment in result.segments:
        key = _normalize_for_repeat_filter(segment.text)
        if key and key not in seen:
            windows.add(int(segment.start // _WINDOW))
            seen.add(key)
    return windows


def _audible(path: Path) -> set[int]:
    """The worker receives mono 16-bit PCM. Don't count pauses as lost speech."""
    import numpy as np

    active = set()
    with wave.open(str(path), "rb") as src:
        index = 0
        while data := src.readframes(src.getframerate() * _WINDOW):
            samples = np.frombuffer(data, dtype="<i2").astype(np.float32)
            # About -50 dBFS. Energy is a reason to check, not proof of speech.
            if np.mean(samples * samples) > 11000:
                active.add(index)
            index += 1
    return active


def _audible_gaps(
    active: set[int],
    covered: set[int],
    duration: float,
    segments: Sequence[object] = (),
) -> tuple[GapSpan, ...]:
    if not active:
        return ()

    def _to_gap(windows: list[int]) -> GapSpan | None:
        raw_start = float(min(windows) * _WINDOW)
        end_sec = float(min(duration, (max(windows) + 1) * _WINDOW))
        prior_end = max((s.end for s in segments if s.start < raw_start), default=raw_start)
        start_sec = min(end_sec, max(raw_start, prior_end))
        remaining = frozenset(w for w in windows if (w + 1) * _WINDOW > start_sec)
        if len(remaining) < _MIN_GAP_WINDOWS or end_sec <= start_sec:
            return None
        return GapSpan(start_sec=start_sec, end_sec=end_sec, active_windows=remaining)

    gaps: list[GapSpan] = []
    current: list[int] = []
    for window in range(max(active) + 1):
        # Silence resets the run: separate audible stretches must not bridge across it.
        if window in active and window not in covered:
            current.append(window)
        else:
            if len(current) >= _MIN_GAP_WINDOWS:
                gap = _to_gap(current)
                if gap is not None:
                    gaps.append(gap)
            current = []
    if len(current) >= _MIN_GAP_WINDOWS:
        gap = _to_gap(current)
        if gap is not None:
            gaps.append(gap)
    return tuple(gaps)


def plan_recovery(path: Path, result: TranscriptionResult) -> RecoveryPlan | None:
    duration = result.duration or 0
    if duration < _MIN_DURATION:
        return None
    covered = _covered(result)
    total_windows = max(1, int(duration // _WINDOW))
    covered_in_range = {w for w in covered if 0 <= w < total_windows}
    max_uncovered_run = 0
    current_run = 0
    for window in range(total_windows):
        if window in covered_in_range:
            current_run = 0
        else:
            current_run += 1
            if current_run > max_uncovered_run:
                max_uncovered_run = current_run
    if len(covered_in_range) >= total_windows * _LOW_COVERAGE_RATIO and max_uncovered_run < _MIN_GAP_WINDOWS:
        return None

    active = _audible(path)
    if len(active) < _MIN_ACTIVE_WINDOWS:
        return None
    covered_active = len(covered & active)
    coverage = covered_active / len(active)
    gaps = _audible_gaps(active, covered, duration, result.segments)
    if coverage >= _LOW_COVERAGE_RATIO and not gaps:
        return None

    gap_active_total = sum(len(gap.active_windows) for gap in gaps)
    # Only pick targeted gap retry when filling those gaps can clear the final bar.
    if (
        coverage <= _FULL_RETRY_COVERAGE_RATIO
        or not gaps
        or gap_active_total >= len(active) * _FULL_RETRY_GAP_SHARE
        or covered_active + gap_active_total < len(active) * _RECOVERY_COVERAGE_RATIO
    ):
        return RecoveryPlan(mode="full", active=frozenset(active), gaps=gaps)
    return RecoveryPlan(mode="gaps", active=frozenset(active), gaps=gaps)


def suspect_windows(path: Path, result: TranscriptionResult) -> set[int]:
    plan = plan_recovery(path, result)
    return set(plan.active) if plan else set()


def _has_usable_coverage(
    result: TranscriptionResult,
    windows: set[int] | frozenset[int],
    min_ratio: float,
) -> bool:
    if not windows:
        return False
    text = _normalize_for_repeat_filter(result.text).encode()
    return (
        len(_covered(result) & windows) >= len(windows) * min_ratio
        and len(text) >= len(windows) * 12
        and len(text) <= 3 * len(zlib.compress(text))
    )


def require_recovery(result: TranscriptionResult, active: set[int] | frozenset[int]) -> None:
    # A few extra lines after turning off VAD aren't enough. Require distributed
    # evidence plus varied text, including for a single long repeated line.
    if not _has_usable_coverage(result, active, _RECOVERY_COVERAGE_RATIO):
        raise RuntimeError(INCOMPLETE_TRANSCRIPT)


def gap_recovered(result: TranscriptionResult, gap_active: frozenset[int]) -> bool:
    return _has_usable_coverage(result, gap_active, _GAP_ACCEPT_COVERAGE_RATIO)


def slice_wav(src_path: Path, dst_path: Path, start_sec: float, end_sec: float) -> bool:
    with wave.open(str(src_path), "rb") as src:
        params = src.getparams()
        rate = src.getframerate()
        total_frames = src.getnframes()
        start_frame = max(0, min(total_frames, int(start_sec * rate)))
        end_frame = max(0, min(total_frames, int(end_sec * rate)))
        if end_frame <= start_frame:
            return False
        src.setpos(start_frame)
        frames = src.readframes(end_frame - start_frame)
    fd = os.open(dst_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as raw, wave.open(raw, "wb") as dst:
        dst.setparams(params)
        dst.writeframes(frames)
    return True


def shift_result(result: TranscriptionResult, offset_sec: float) -> TranscriptionResult:
    shifted = []
    for segment in result.segments:
        words = None
        if segment.words:
            words = tuple(
                {
                    **word,
                    "start": round(float(word["start"]) + offset_sec, 3),
                    "end": round(float(word["end"]) + offset_sec, 3),
                }
                for word in segment.words
            )
        shifted.append(
            dataclasses.replace(
                segment,
                start=round(segment.start + offset_sec, 3),
                end=round(segment.end + offset_sec, 3),
                words=words,
            )
        )
    return dataclasses.replace(result, segments=tuple(shifted))


def merge_gap_results(
    base: TranscriptionResult,
    accepted: list[tuple[GapSpan, TranscriptionResult]],
    active: frozenset[int],
) -> TranscriptionResult:
    if accepted:
        ranges = [(gap.start_sec, gap.end_sec) for gap, _ in accepted]
        kept_base = [
            segment
            for segment in base.segments
            if not any(start <= segment.start < end for start, end in ranges)
        ]
        accepted_kept = []
        for gap, gap_result in accepted:
            gap_segs = [
                segment
                for segment in gap_result.segments
                if not any(segment.start < kept.end and segment.end > kept.start for kept in kept_base)
            ]
            accepted_kept.append((gap, gap_segs, gap_result.language))
        merged = list(kept_base)
        for _, gap_segs, _ in accepted_kept:
            merged.extend(gap_segs)
        merged.sort(key=lambda segment: (segment.start, segment.end))

        lang_seconds: dict[str, float] = {}
        if base.language:
            base_sec = sum(max(0.0, s.end - s.start) for s in kept_base)
            if base_sec > 0:
                lang_seconds[base.language] = base_sec
        for _, gap_segs, gap_lang in accepted_kept:
            if gap_lang:
                gap_sec = sum(max(0.0, s.end - s.start) for s in gap_segs)
                if gap_sec > 0:
                    lang_seconds[gap_lang] = lang_seconds.get(gap_lang, 0.0) + gap_sec
        chosen_language = (
            max(lang_seconds, key=lang_seconds.get)
            if lang_seconds
            else base.language or next((res.language for _, res in accepted if res.language), None)
        )
        chosen_prob = (
            base.language_probability
            if chosen_language == base.language and len(lang_seconds) <= 1
            else None
        )

        merged_result = dataclasses.replace(
            base,
            text=" ".join(segment.text for segment in merged),
            segments=tuple(merged),
            language=chosen_language,
            language_probability=chosen_prob,
            vad_filter=False,
            speech_seconds=None,
        )
    else:
        merged_result = base

    if len(_covered(merged_result) & active) < len(active) * _RECOVERY_COVERAGE_RATIO:
        raise RuntimeError(INCOMPLETE_TRANSCRIPT)
    return merged_result
