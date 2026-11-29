"""Agent routes for where FluentFlow keeps its data and its speech models.

The judgements live in ``backend/core/env_settings.py``, which reads the paths
with ``runtime_paths``'s rule and writes ``.env``; these routes only turn a
request into a call. The port is reported and never changed here (it is the
installer's, which also registers the agent tools for it).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from backend.core import env_settings
from backend.core.local_request_scope import require_local_agent_access
from backend.routers.agent_v1 import common

router = APIRouter(prefix="/agent/v1", dependencies=[Depends(require_local_agent_access)])


@router.get("/environment")
def get_environment(request: Request) -> dict[str, Any]:
    """The data folder, the model folder, the port and the install folder,
    each with where its value comes from."""
    return env_settings.read_environment(port=common._port(request))


@router.post("/environment")
def update_environment(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Save ``data_dir`` and/or ``model_dir`` into ``.env``; both take effect
    after a restart, and the answer says how to put the old value back.

    Both shapes are accepted, ``{"changes": {...}}`` and the names at the top
    level; only those two names are taken.
    """
    try:
        return env_settings.update_environment(common._changes_from_payload(payload))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
