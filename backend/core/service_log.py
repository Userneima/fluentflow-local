"""The time at the start of every line the service writes to its log.

The launchers send the service's output to ``local.log``. Uvicorn's request
lines and FluentFlow's own warnings carried no time, so a slow step could not
be lined up with what else ran on the machine then (decision 8.38). Uvicorn
sets up its logging before it loads the app, so ``stamp_times`` runs first
thing when ``backend.local_main`` is loaded and wraps whatever formatters are
there. Every line of a record gets the time, a traceback's too.
"""

from __future__ import annotations

import logging

_STAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


class _Stamped(logging.Formatter):
    """The wrapped formatter's lines, each with the local time in front."""

    def __init__(self, inner: logging.Formatter | None) -> None:
        super().__init__()
        self.inner = inner or logging.Formatter("%(levelname)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        stamp = self.formatTime(record, _STAMP_FORMAT)
        return "\n".join(f"{stamp} {line}" for line in self.inner.format(record).split("\n"))


def _stamp(handler: logging.Handler) -> None:
    if not isinstance(handler.formatter, _Stamped):
        handler.setFormatter(_Stamped(handler.formatter))


def stamp_times() -> None:
    """Put the time in front of uvicorn's lines and of the warnings that
    reach Python's last-resort handler (FluentFlow's own loggers have none)."""
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            _stamp(handler)
    if logging.lastResort is not None:
        _stamp(logging.lastResort)
