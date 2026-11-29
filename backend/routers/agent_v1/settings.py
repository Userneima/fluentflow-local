"""Agent routes for FluentFlow's settings: the options a task uses when it
names none, the model Keys, the note writing rules, and what this service is.

The judgements live in ``backend/core/agent_settings.py``; these routes only
turn a request into a call and its failures into the right status. The page's
own settings routes are unchanged.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from backend.core import agent_settings, note_skills
from backend.core.local_request_scope import require_local_agent_access

router = APIRouter(prefix="/agent/v1", dependencies=[Depends(require_local_agent_access)])


def _port(request: Request) -> int:
    """The port this request reached, which is the one the service listens on."""
    return request.url.port or (443 if request.url.scheme == "https" else 80)


def _bad_setting(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/settings")
def get_settings(request: Request) -> dict[str, Any]:
    """Every option, whether each provider has a Key, the folders, the port,
    the note style's version and the app version."""
    return agent_settings.read_settings(port=_port(request))


@router.post("/settings")
def update_settings(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Save the options given and report what changed.

    Both shapes are accepted: a ``changes`` object, and options at the top
    level. When both carry options they are merged and saved together, with
    the one inside ``changes`` winning if the same name is in both; nothing is
    dropped silently.
    """
    changes = payload.get("changes")
    if isinstance(changes, dict):
        patch = {key: value for key, value in payload.items() if key != "changes"}
        patch.update(changes)
    else:
        patch = dict(payload)
    try:
        return agent_settings.update_settings(patch)
    except ValueError as exc:
        raise _bad_setting(exc) from exc


@router.post("/settings/model-key")
def set_model_key(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Save a Key from ``env:NAME`` or ``file:/path``; an explicit empty source deletes it."""
    try:
        return agent_settings.set_model_key_from_request(payload)
    except ValueError as exc:
        raise _bad_setting(exc) from exc


@router.post("/settings/model-key/check")
def check_model_key(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Whether the saved Key works."""
    try:
        return agent_settings.check_model_key(str(payload.get("provider") or ""))
    except ValueError as exc:
        raise _bad_setting(exc) from exc


@router.get("/note-style")
def get_note_style() -> dict[str, Any]:
    """The writing rules in effect, their history and where rules came from."""
    return {"ok": True, **agent_settings.note_style_view()}


@router.post("/note-style")
def save_note_style(payload: Optional[dict[str, Any]] = Body(None)) -> dict[str, Any]:
    """Save a candidate the user agreed to, as the new writing rules."""
    body = payload or {}
    try:
        return {"ok": True, **agent_settings.save_note_style(
            str(body.get("text") or ""), str(body.get("base_version") or ""),
        )}
    except note_skills.NoteSkillConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise _bad_setting(exc) from exc


@router.post("/note-style/restore")
def restore_note_style(payload: Optional[dict[str, Any]] = Body(None)) -> dict[str, Any]:
    """Put back a kept version, or the product's current default."""
    body = payload or {}
    try:
        return {"ok": True, **agent_settings.restore_note_style(
            name=str(body.get("name") or "") or None,
            use_default=body.get("use_default") is True,
            base_version=str(body.get("base_version") or ""),
        )}
    except note_skills.NoteSkillConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise _bad_setting(exc) from exc


@router.get("/service-info")
def get_service_info(request: Request) -> dict[str, Any]:
    """Version, port, install folder, running tasks and the speaker engine."""
    return agent_settings.service_info(port=_port(request))
