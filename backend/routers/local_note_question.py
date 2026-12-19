"""边看边问: questions about a recording, asked on its editor page
(``note_question``). The answer comes back as it is written, one JSON object
per line: ``{"type": "text", "text": piece}`` as it grows, then ``{"type":
"done", "turn": ...}`` with the turn kept, or ``{"type": "error", "message":
...}``. The page stops an answer by closing the request."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, AsyncIterator

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from backend.core import note_question
from backend.core.job_store import get_job
from backend.core.local_request_scope import request_client_id

router = APIRouter()


def _job(request: Request, task_id: str) -> dict[str, Any]:
    job = get_job(task_id, client_id=request_client_id(request) or "anonymous")
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


def _line(event: dict[str, Any]) -> bytes:
    return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")


@router.get("/jobs/{task_id}/ask")
def questions_asked(request: Request, task_id: str) -> dict[str, Any]:
    _job(request, task_id)
    return {"turns": note_question.history(task_id), "answered_by": note_question.answered_by()}


@router.delete("/jobs/{task_id}/ask")
def forget_questions(request: Request, task_id: str) -> dict[str, Any]:
    _job(request, task_id)
    return {"deleted": note_question.clear(task_id)}


@router.post("/jobs/{task_id}/ask")
async def ask_about_recording(request: Request, task_id: str, payload: dict[str, Any] = Body(...)) -> StreamingResponse:
    job = await run_in_threadpool(_job, request, task_id)
    try:
        asked = await run_in_threadpool(
            lambda: note_question.prepare(
                job, question=payload.get("question"), at=payload.get("at"),
                passage=payload.get("passage") or "", passage_at=payload.get("passageAt"),
            )
        )
    except note_question.NoteQuestionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if asked.stream is None:
        # No model here: the question waits for the user's own agent.
        try:
            turn = await run_in_threadpool(note_question.wait_for_agent, asked)
        except note_question.NoteQuestionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        async def waiting() -> AsyncIterator[bytes]:
            yield _line({"type": "waiting", "turn": turn})

        return StreamingResponse(waiting(), media_type="application/x-ndjson")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    stopped = threading.Event()

    def put(event: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event)

    def work() -> None:
        try:
            turn = note_question.answer(
                asked, lambda piece: put({"type": "text", "text": piece}), stopped,
                on_status=lambda words: put({"type": "status", "text": words}),
            )
            put({"type": "done", "turn": turn} if turn else {"type": "stopped"})
        except note_question.NoteQuestionError as exc:
            put({"type": "error", "message": str(exc)})
        except Exception as exc:  # noqa: BLE001 - the page is told rather than left waiting
            put({"type": "error", "message": f"没有问成：{exc}"})

    threading.Thread(target=work, name=f"ask-{task_id}", daemon=True).start()

    async def events() -> AsyncIterator[bytes]:
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    # The page closed the request: stop the answer.
                    if await request.is_disconnected():
                        return
                    continue
                yield _line(event)
                if event["type"] not in ("text", "status"):
                    return
        finally:
            stopped.set()

    return StreamingResponse(events(), media_type="application/x-ndjson")
