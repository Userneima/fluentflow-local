"""In-memory fan-out hub for live job progress events (SSE)."""

from __future__ import annotations

import asyncio
import functools
import json
from typing import Any, AsyncGenerator, Optional

from backend.core.local_error_diagnostics import diagnose_error


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def event_from_sse_chunk(chunk: str) -> dict[str, Any] | None:
    """Read one structured job event from a pipeline SSE chunk.

    The event hub is the owner of the wire format, so pipeline runners do not
    need the hosted helper barrel just to replay their own progress output.
    """
    for line in chunk.splitlines():
        if line.startswith("data: "):
            try:
                payload = json.loads(line[6:])
            except json.JSONDecodeError:
                return None
            return payload if isinstance(payload, dict) else None
    return None


class JobEventHub:
    """In-memory fan-out for live job progress events.

    Durable completion state lives in the SQLite job store. This hub only keeps
    recent live events so clients can disconnect and resubscribe without
    cancelling the underlying processing task.
    """

    def __init__(self, max_events_per_job: int = 500, keep_awake: Any = None) -> None:
        self.max_events_per_job = max_events_per_job
        # Anything with acquire()/release(), held for as long as each runner is
        # alive — queued and waiting included, since a queue that sleeps is a
        # queue that does not move.
        self._keep_awake = keep_awake
        self._events: dict[str, list[dict[str, Any]]] = {}
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Event indexes keep counting past a trim, so ``since`` from a client
        # that saw the earlier events still means the same event afterwards.
        self._next_index: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def publish(self, task_id: str, event: dict[str, Any]) -> None:
        if not task_id:
            return
        async with self._lock:
            history = self._events.setdefault(task_id, [])
            payload = dict(event)
            payload["event_index"] = self._next_index.get(task_id, len(history))
            self._next_index[task_id] = payload["event_index"] + 1
            history.append(payload)
            if self.is_terminal(payload):
                # The job is over: its progress history is of no further use
                # to anyone, but the terminal event is what a late subscriber
                # (a page reopened after the fact) needs to find out how it
                # ended. Keep that one, drop the rest. Without this an archive
                # run keeps every progress event of every job for the life of
                # the process.
                history[:] = [payload]
            elif len(history) > self.max_events_per_job:
                del history[: len(history) - self.max_events_per_job]
            subscribers = list(self._subscribers.get(task_id, set()))
        for queue in subscribers:
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def start(self, task_id: str, runner: Any) -> bool:
        """Start the runner for this task, and say whether one was created.

        A task id that is already running is left alone, and the answer is False.
        Callers that hand the runner something to release afterwards — the local
        edition's serial chain does — need to know that nothing will run it, or
        they wait on a release that can never come.
        """
        async with self._lock:
            existing = self._tasks.get(task_id)
            if existing and not existing.done():
                return False
            task = asyncio.create_task(self._held(runner))
            self._tasks[task_id] = task
            task.add_done_callback(functools.partial(self._forget_task, task_id))
            return True

    def _forget_task(self, task_id: str, task: asyncio.Task[None]) -> None:
        """Drop a finished runner so the table only ever holds live ones."""
        if self._tasks.get(task_id) is task:
            self._tasks.pop(task_id, None)

    def runner_of(self, task_id: str) -> Optional[asyncio.Task[None]]:
        """The live runner of this task, for a caller that must know when it
        ends however it ends (``task_queue``'s link); None when none runs."""
        task = self._tasks.get(task_id)
        return task if task and not task.done() else None

    def is_running(self, task_id: str) -> bool:
        """Whether a runner for this task is alive right now.

        The synchronous twin of ``has_running_task`` for callers outside the
        event loop (a plain ``def`` route run in the threadpool). A finished
        runner has already been dropped from the table, so the table itself
        answers.
        """
        task = self._tasks.get(task_id)
        return bool(task and not task.done())

    async def _held(self, runner: Any) -> None:
        if self._keep_awake is None:
            await runner()
            return
        self._keep_awake.acquire()
        try:
            await runner()
        finally:
            self._keep_awake.release()

    async def subscribe(self, task_id: str, since: int = 0) -> AsyncGenerator[str, None]:
        from backend.core.job_store import get_job

        cached = await self.cached_events(task_id)
        start = max(0, int(since or 0))
        for event in cached:
            if int(event.get("event_index") or 0) < start:
                continue
            yield _sse(event)
            if self.is_terminal(event):
                return

        job = get_job(task_id)
        if job and job.get("status") in {"completed", "failed", "cancelled"}:
            terminal = self.event_from_job(job)
            await self.publish(task_id, terminal)
            yield _sse(terminal)
            return

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        async with self._lock:
            self._subscribers.setdefault(task_id, set()).add(queue)
        try:
            while True:
                event = await queue.get()
                yield _sse(event)
                if self.is_terminal(event):
                    return
        finally:
            async with self._lock:
                subscribers = self._subscribers.get(task_id)
                if subscribers:
                    subscribers.discard(queue)
                    if not subscribers:
                        self._subscribers.pop(task_id, None)

    async def cached_events(self, task_id: str) -> list[dict[str, Any]]:
        async with self._lock:
            return list(self._events.get(task_id, []))

    async def has_running_task(self, task_id: str) -> bool:
        async with self._lock:
            task = self._tasks.get(task_id)
            return bool(task and not task.done())

    async def cancel(self, task_id: str) -> bool:
        async with self._lock:
            task = self._tasks.get(task_id)
        if not task or task.done():
            return False
        task.cancel()
        return True

    @staticmethod
    def is_terminal(event: dict[str, Any]) -> bool:
        return event.get("stage") in {"done", "error"}

    @staticmethod
    def event_from_job(job: dict[str, Any]) -> dict[str, Any]:
        status = job.get("status")
        result = job.get("result")
        if status == "completed" or result:
            return {"stage": "done", "progress": 100, "result": result or {}}
        error = job.get("error_reason") or f"Job {status or 'failed'}"
        return {
            "stage": "error",
            "progress": job.get("progress") or 0,
            "error": error,
            "diagnosis": diagnose_error(error, source_type=str(job.get("source_type") or "")),
        }
