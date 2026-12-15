"""A short recording (15 minutes or less) takes the light way through, and a
recording of 30 minutes or less is not cut.

Owner, 2026-12-11: a few-minute clip went through everything a three-hour
lesson does (the cut judged, rendered and put to him, a long-lesson note with
numbered sections, a recap and a coverage pass), which costs more than the clip
is worth. Its transcript is short enough to hand to the writer whole.

So, once the transcript says how long the recording is:

- at 30 minutes or less it is not cut, unless the submission asked for a cut
  (``cut=true``): it is recorded as ``metadata.cut = False`` and the rest of
  the flow treats it as an agent's ``cut=false`` (``agent_cut.cut_declined``),
  with ``metadata.too_short_to_cut`` saying why;
- at 15 minutes or less every note writer is also told its length, and writes
  by the note skill's 「短录像」section (``note_line``).

Owner, 2026-12-15, on the cut: measured over about 330 cut tasks, the cut
removed a median 1.5% under 3 minutes, 3% at 3-10, 6% at 10-30 (under a
minute), 16% at 30-60 and 22% over an hour. Under 30 minutes it saves little
and the original has to be kept as well, so the cut starts above 30
(``CUT_ABOVE_SECONDS``); the note's light writing stays at 15.

15 minutes is where the records page's length filter puts its first band
(decision 6.119). Length is measured, not guessed: unlike the intent guesses
6.116 turned down, it is what the cost of each step grows with. A short but
dense clip that wants the full treatment is submitted with ``cut=true``.
"""

from __future__ import annotations

from typing import Any

from backend.core import agent_cut, job_store

SHORT_SECONDS = 15 * 60
CUT_ABOVE_SECONDS = 30 * 60


def length_seconds(job: dict[str, Any] | None) -> float | None:
    """The recording's length as the transcript measured it, or ``None``."""
    result = (job or {}).get("result")
    if not isinstance(result, dict):
        return None
    try:
        seconds = float(result.get("audio_duration_seconds") or 0)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def is_short(seconds: float | None) -> bool:
    return seconds is not None and 0 < seconds <= SHORT_SECONDS


def too_short_to_cut(seconds: float | None) -> bool:
    return seconds is not None and 0 < seconds <= CUT_ABOVE_SECONDS


def skip_cut_if_short(task_id: str, seconds: float | None) -> bool:
    """Record that a recording of 30 minutes or less is not cut, unless a cut
    was asked for.

    Called once the transcript is in and before anything is cut. Returns
    whether it marked the task."""
    if not too_short_to_cut(seconds):
        return False
    if agent_cut.cut_asked(job_store.get_job(task_id) or {}):
        return False
    job_store.update_job_metadata(task_id, {"cut": False, "too_short_to_cut": True})
    return True


def note_line(task_id: str | None, client_id: str | None = None) -> str:
    """What a note writer is told after the rules when the recording is short."""
    if not task_id:
        return ""
    seconds = length_seconds(job_store.get_job(task_id, client_id=client_id))
    if not is_short(seconds):
        return ""
    minutes = max(1, int(seconds / 60 + 0.5))
    return f"\n\n## 这一篇的长度\n\n这段录像约 {minutes} 分钟，按上面「短录像」一节写。"


__all__ = ["CUT_ABOVE_SECONDS", "SHORT_SECONDS", "is_short", "length_seconds", "note_line", "skip_cut_if_short", "too_short_to_cut"]
