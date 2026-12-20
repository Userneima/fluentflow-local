"""Local-edition video-link routes. The intake itself (resolve, download,
then the local pipeline) is ``backend/core/link_submission``, which the Agent
API calls as well."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from backend.core import local_config, link_note_writer, visual_note_channel
from backend.core.local_request_scope import request_is_localhost
from backend.core.link_submission import (
    _ALLOWED_COOKIE_BROWSERS,
    allow_duplicate_requested,
    list_link_jobs,
    submit_video_source_job,
)
from backend.core.request_scope import local_client_scope
from backend.core.video_source import check_browser_cookies

router = APIRouter()


@router.post("/video-sources/cookie-check")
async def video_source_cookie_check(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    browser = str(payload.get("browser") or "").strip().lower()
    if browser not in _ALLOWED_COOKIE_BROWSERS:
        raise HTTPException(status_code=400, detail="不支持的浏览器")
    return await asyncio.to_thread(check_browser_cookies, browser)


@router.get("/video-sources/note-writer")
def link_writer_status(request: Request):
    return {"can_bind": request_is_localhost(request),
            "writer": local_config.get_preference("link_note_writer") or "",
            "claude": visual_note_channel.preferred_channel() == visual_note_channel.CHANNEL_SUBSCRIPTION}


@router.put("/video-sources/note-writer")
def bind_link_writer(request: Request, payload: dict[str, Any] = Body(...)):
    if not request_is_localhost(request):
        raise HTTPException(status_code=403, detail="请在本机设置链接笔记。")
    name = payload.get("writer")
    if name not in ("configured", "transcript"):
        reason = link_note_writer.readiness(name)
        if reason:
            raise HTTPException(status_code=409, detail=reason)
    local_config.save_preferences({"link_note_writer": name})
    return link_writer_status(request)


@router.post("/video-sources/jobs")
async def create_video_source_job(
    request: Request, payload: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    options = dict(payload["options"]) if isinstance(payload.get("options"), dict) else {}
    options.pop("link_note_writer", None)
    bound_writer = None
    writer = local_config.get_preference("link_note_writer") or ""
    if not any(str(options.get(k)).lower() in ("true", "1", "on", "yes") for k in ("download_only", "skip_summary")):
        if "writer" in payload and (payload["writer"] or "configured") != (writer or "configured"):
            raise HTTPException(status_code=409, detail="写作者已变化，未提交。请在设置中切回原写作者，或从开始处理页按新设置提交。")
        if writer in ("codex", "claude"):
            bound_writer = writer
        elif writer == "transcript":
            options["skip_summary"] = "true"
    job = await submit_video_source_job(
        input_text=str(payload.get("input") or "").strip(),
        title=str(payload.get("title") or "").strip(),
        raw_options=options,
        bound_writer=bound_writer,
        client_id=local_client_scope(request),
        allow_duplicate=allow_duplicate_requested(payload),
    )
    response: dict[str, Any] = {
        "ok": True,
        "job": job,
        "extra_urls_ignored": job.get("extra_urls_ignored", False),
        "duplicate_of_active": bool(job.get("duplicate_of_active")),
    }
    if job.get("warning"):
        response["warning"] = job["warning"]
    return response


@router.get("/video-sources/jobs")
def list_video_source_jobs(request: Request, limit: int = 50) -> dict[str, Any]:
    return {"jobs": list_link_jobs(limit=limit, client_id=local_client_scope(request))}
