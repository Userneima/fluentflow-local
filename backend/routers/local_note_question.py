"""边看边问: a question about a recording, asked on its editor page
(``note_question``). Writes nothing; the answer goes back to the page."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from backend.core import note_question
from backend.core.job_store import get_job
from backend.core.local_request_scope import request_client_id

router = APIRouter()


@router.post("/jobs/{task_id}/ask")
def ask_about_recording(request: Request, task_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    job = get_job(task_id, client_id=request_client_id(request) or "anonymous")
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        return note_question.ask(
            job, question=payload.get("question"), at=payload.get("at"),
            note=payload.get("note") or "", history=payload.get("history"),
        )
    except note_question.NoteQuestionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
