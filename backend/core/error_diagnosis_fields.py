"""The diagnosis the page shows beside a failure, carried on what the service
sends instead of being worked out again in the browser.

``local_error_diagnostics.diagnose_error`` decides what a failure means; this
module only puts its answer where the page reads it: a job's
``error_diagnosis`` (the card under a failed task), its result's
``summary_error_diagnosis`` (why the note was not written), and the
``diagnosis`` of an error response (a request the page made that failed).
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.core.local_error_diagnostics import diagnose_error


def _text(value: Any) -> str:
    return str(value or "").strip()


def _job_context(job: dict[str, Any], result: dict[str, Any]) -> dict[str, str]:
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    queue_options = metadata.get("queue_options") if isinstance(metadata.get("queue_options"), dict) else {}
    return {
        "provider": _text(queue_options.get("ai_provider") or metadata.get("ai_provider")
                          or result.get("ai_provider") or job.get("ai_provider")),
        "source_type": _text(job.get("source_type") or result.get("source")),
    }


def with_error_diagnoses(job: dict[str, Any]) -> dict[str, Any]:
    """``job`` with the diagnoses of its failure and of its note's failure."""
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    raw = _text(job.get("error_reason") or result.get("summary_error"))
    summary_error = _text(result.get("summary_error") or result.get("error_reason"))
    if not raw and not summary_error:
        return job
    out = dict(job)
    if raw:
        out["error_diagnosis"] = diagnose_error(raw, **_job_context(job, result))
    if summary_error:
        out["result"] = {**result, "summary_error_diagnosis": diagnose_error(
            summary_error, provider=_text(result.get("ai_provider")), source_type=_text(result.get("source")))}
    return out


async def http_error_with_diagnosis(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """An error response whose ``detail`` is a sentence also carries its
    diagnosis, in both languages; other errors answer as FastAPI would."""
    if exc.status_code < 400 or not isinstance(exc.detail, str) or not exc.detail.strip():
        return await http_exception_handler(request, exc)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "diagnosis": diagnose_error(exc.detail)},
        headers=getattr(exc, "headers", None),
    )
