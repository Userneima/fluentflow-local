"""The page's export to Obsidian: the vaults to pick from, and writing a
task's note into one (``backend/core/obsidian_export.py`` does the work).

Notion has no route of the page's own: FluentFlow holds no Notion login, so
the editor's 「Notion」 hands the export to the user's agent
(``backend/core/notion_export.py``)."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request

from backend.core import obsidian_export
from backend.core.local_config import get_preference
from backend.core.local_request_scope import request_client_id
from backend.routers.agent_v1.common import _page_url

router = APIRouter()


@router.get("/obsidian/vaults")
async def obsidian_vaults() -> dict[str, Any]:
    listed = await asyncio.get_running_loop().run_in_executor(None, obsidian_export.vaults)
    return {"vaults": listed, "chosen": str(get_preference(obsidian_export.PREFERENCE) or "")}


@router.post("/jobs/{task_id}/export-obsidian")
async def export_obsidian(
    request: Request, task_id: str, payload: Optional[dict[str, Any]] = Body(None),
) -> dict[str, Any]:
    client_id = request_client_id(request) or "anonymous"
    vault = str((payload or {}).get("vault") or "").strip() or None
    try:
        return await asyncio.get_running_loop().run_in_executor(
            None, lambda: obsidian_export.export(
                task_id, client_id=client_id, vault=vault, page_url=_page_url(request, task_id)),
        )
    except obsidian_export.ObsidianExportError as exc:
        status = 404 if exc.code == "not_found" else 409
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc), **exc.details}) from exc
