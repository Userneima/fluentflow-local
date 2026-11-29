"""Stopping the local service from inside it, after the answer has gone out.

An agent asked to stop FluentFlow used to be able to do nothing but tell the
user where the button is; this is the operation behind ``stop_service``
(plan 2026-11-29, phase 3). Two judgements live here, each in one place:

- whether the service may stop now: nothing may be running, and whether a
  task is running is asked of ``task_activity``, the one place that judges it.
  A task waiting for the agent's cut judgement is not stopping anything: a
  restart resumes it.
- how it stops: the same signal the macOS launcher sends (SIGTERM, which
  ``task_stop.stop_on_signals`` marks the service as stopping on, then
  uvicorn exits gracefully). On Windows there is no SIGTERM for a process;
  SIGINT is raised instead, which uvicorn handles the same way.

The stop is scheduled on a thread after a short wait, so the answer reaches
the agent before the service goes: called from the request that asked for it,
stopping at once would take the answer with it.

``_terminate`` is the only thing that ends the process; tests replace it, so
no test ever stops the run that is testing.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from typing import Any

from backend.core import task_activity

# Long enough for the HTTP answer, and the MCP tool's answer after it, to be
# read before the port closes.
STOP_DELAY_SECONDS = 0.5

# How this machine is told to stop: no SIGTERM for a process on Windows (it is
# a hard terminate there), so SIGINT is raised instead and uvicorn's own
# handler runs. A module constant so a test can take both paths on any machine.
WINDOWS = os.name == "nt"


class TasksRunning(Exception):
    """The service is working on something and must not stop."""

    def __init__(self, running: list[dict[str, Any]]) -> None:
        self.running = running
        doing: list[str] = []
        for item in running:
            what = str(item.get("what") or "").strip()
            if what and what not in doing:
                doing.append(what)
        super().__init__(
            f"现在还有 {len(running)} 个任务在跑（{'、'.join(doing) or '正在处理'}），等它们做完再停；"
            "中途停会打断它们，只能等重启后从停下的那一步接着做。"
        )


def check() -> None:
    """Raise ``TasksRunning`` when the service must not stop now; return when
    nothing is being worked on."""
    running = task_activity.running_tasks()
    if running:
        raise TasksRunning(running)


def request_stop(delay: float = STOP_DELAY_SECONDS) -> None:
    """Schedule the stop and return at once: ``delay`` seconds from now the
    service ends. Called after the answer has been sent (a background task)."""
    threading.Thread(target=_after, args=(delay,), name="fluentflow-service-stop", daemon=True).start()


def _after(delay: float) -> None:
    time.sleep(max(0.0, float(delay)))
    _terminate()


def _terminate() -> None:
    """End the process the way the launcher does, so uvicorn shuts down
    gracefully (running work is stopped on the signal too, and nothing here
    was running when the stop was allowed)."""
    if WINDOWS:
        signal.raise_signal(signal.SIGINT)
        return
    os.kill(os.getpid(), signal.SIGTERM)


__all__ = ["STOP_DELAY_SECONDS", "TasksRunning", "WINDOWS", "check", "request_stop"]
