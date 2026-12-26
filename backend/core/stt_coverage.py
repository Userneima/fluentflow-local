"""Detect catastrophic omissions, not accuracy. Only inspect audio on sparse results."""
from __future__ import annotations

import wave
from pathlib import Path

from backend.core.local_error_diagnostics import INCOMPLETE_TRANSCRIPT
from backend.core.local_stt import TranscriptionResult, _normalize_for_repeat_filter

_WINDOW = 30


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


def suspect_windows(path: Path, result: TranscriptionResult) -> set[int]:
    duration = result.duration or 0
    if duration < 300:
        return set()
    covered = _covered(result)
    if len(covered) * _WINDOW > duration * 0.1:
        return set()
    active = _audible(path)
    if len(active) < 6 or len(covered & active) > len(active) * 0.1:
        return set()
    return active


def require_recovery(result: TranscriptionResult, active: set[int]) -> None:
    # A few extra lines after turning off VAD aren't enough. Require distributed
    # evidence plus varied text, including for a single long repeated line.
    import zlib

    text = _normalize_for_repeat_filter(result.text).encode()
    if (len(_covered(result) & active) < len(active) * 0.6
            or len(text) < len(active) * 12
            or len(text) > 3 * len(zlib.compress(text))):
        raise RuntimeError(INCOMPLETE_TRANSCRIPT)
