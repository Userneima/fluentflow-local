"""Retention settings owned by local processing."""

from __future__ import annotations

import os


def source_retention_days() -> int:
    """Days a finished task stays unchanged before its recording before the
    cut, the uncut playback audio and its unused screenshots go; 0 keeps them.

    The owner's rule since 2026-12-15 (decision 6.135): 7 by default, so a cut
    can still be checked against the original for a week (``history_retention``).
    A test copy never cleans up: the copies it would delete are the owner's
    real ones (``test_copy``).
    """
    from backend.core import test_copy

    if test_copy.enabled():
        return 0
    try:
        return max(int(os.environ.get("FLUENTFLOW_SOURCE_RETENTION_DAYS", "7")), 0)
    except ValueError:
        return 7
