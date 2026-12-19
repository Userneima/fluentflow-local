"""Local-only health, version, credential, and runtime configuration routes."""

from __future__ import annotations

import os
import sys
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Body, HTTPException, Request

from backend.core.local_config import (
    LOCAL_PREFERENCE_FIELDS,
    LOCAL_SENSITIVE_FIELDS,
    PROJECT_ROOT,
    credential_status,
    load_preferences,
    resolve_secret,
    save_preferences,
    save_sensitive_settings,
)
from backend.core import claude_code_note, local_intake_flow, model_key_check, visual_note_channel
from backend.core import fake_model, model_usage, text_providers
from backend.core.ai_client import _provider_base_url
from backend.core.local_limits_config import (
    max_media_duration_seconds,
    max_queue_files,
    max_upload_mb,
)
from backend.core.local_stt_policy import allowed_stt_providers, default_stt_provider
from backend.core.result_schema import RESULT_SCHEMA_VERSION
from backend.core.schema_versions import EVENT_SCHEMA_VERSION
from backend.core.speaker_diarization import diarization_status
from backend.core.versioning import get_app_version, version_payload
from backend.core.edition_identity import identity_payload
from backend.core.local_request_scope import agent_access_status, request_port
from backend.core import speech_model_download
from backend.core.workflow_status import workflow_status
from backend.core.local_entry_guards import text_model_in_use


router = APIRouter()


def _limits() -> dict[str, Any]:
    duration = max_media_duration_seconds()
    return {
        "max_upload_mb": max_upload_mb() or None,
        "max_queue_files": max_queue_files(),
        "max_media_duration_seconds": duration or None,
    }


@router.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "app_version": get_app_version(),
        "event_schema_version": EVENT_SCHEMA_VERSION,
        # Which edition answered, and what it takes in. A client routing between
        # the two editions reads this instead of inferring from a rejection.
        **identity_payload(),
        "runtime": {"execution": "local"},
        # Where this copy's code is: the install command run without a folder
        # asks, so it updates this copy instead of putting a second one in the
        # default place (a folder the user chose, 2026-11-26).
        "install": {"code_dir": str(PROJECT_ROOT)},
        "limits": _limits(),
        # A run started for testing (decision 8.11): the fake model, the budget.
        "test_run": model_usage.test_run(),
    }


@router.get("/version")
def version() -> dict[str, Any]:
    return {
        **version_payload(component="backend-local"),
        "schemas": {
            "event": EVENT_SCHEMA_VERSION,
            "result": RESULT_SCHEMA_VERSION,
        },
    }


@router.get("/release-check")
def release_check(request: Request) -> dict[str, Any]:
    """Whether a newer release is out (``release_check``): the page offers it."""
    from backend.core import release_check as check

    return check.status(port=request_port(request))


@router.get("/credentials/status")
def get_credentials_status() -> dict[str, Any]:
    # Whether the visual note can run is not the same as whether its key is
    # filled in: a source checkout can route it through the local Claude Code
    # login instead. The start page warns "no note" from this, so it has to be
    # the channel the note would actually use, not a guess from key fields.
    channel = visual_note_channel.resolve_channel(resolve_secret(None, "anthropic_api_key"))
    return {
        **credential_status(),
        "visual_note_available": channel.available,
        # Only for the channel that runs on this machine's Claude login: an
        # expired login is the one reason worth interrupting the start page for,
        # because the user can fix it in a minute and every note fails until then.
        "visual_note_login_expired": (
            channel.name == visual_note_channel.CHANNEL_SUBSCRIPTION
            and claude_code_note.cli_available()
            and claude_code_note.login_state() is False
        ),
    }


@router.post("/credentials")
def update_credentials(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return save_sensitive_settings(
        {key: value for key, value in payload.items() if key in LOCAL_SENSITIVE_FIELDS}
    )


# The first-run note setup saves a key and then asks whether it works, so a
# wrong paste or an empty account is found now, not after an hour-long job
# finishes without a note. One small request with a short timeout: DeepSeek's
# balance lookup costs nothing and also says whether there is money on the
# account; Anthropic has no free equivalent that reports credit, so it gets a
# one-token message (a fraction of a cent) to the model the note would use.
# The key is read from what was saved, never taken in this request's body.
# Replaced in tests; the real one sends the request. The check itself, and
# what each answer means, lives in ``model_key_check`` for both the page and
# an agent.
_http_request: Callable[..., httpx.Response] = httpx.request


def _check_anthropic_key(key: str) -> dict[str, Any]:
    return model_key_check.check_key("anthropic", key, request=_http_request)


@router.get("/model-usage/outside-tasks")
def model_usage_outside_tasks() -> dict[str, Any]:
    """The model calls that belong to no task, for the settings page."""
    return model_usage.outside_tasks()


@router.post("/credentials/check")
def check_credential(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    provider = str(payload.get("provider") or "").strip().lower()
    if provider not in model_key_check.PROVIDERS:
        raise HTTPException(status_code=400, detail=f"provider must be one of {', '.join(model_key_check.PROVIDERS)}")
    entry = model_key_check.PROVIDERS[provider]
    key = resolve_secret(None, entry.write_field) or (os.environ.get(entry.env) or "").strip()
    return model_key_check.check_key(provider, key, request=_http_request)


# Which models a text provider offers, for the settings page's model field.
# Read from the provider's own list with the saved key, so a model released
# after this build is still offered; the field also takes any name typed in.
_MODEL_LIST_PROVIDERS = {
    entry.id: (entry.key_settings, entry.key_envs[0], entry.lists_model)
    for entry in text_providers.PROVIDERS.values()
}


@router.get("/models/defaults")
def model_defaults_table() -> dict[str, Any]:
    """Each provider's default model now, from the recommended-model table
    (``model_defaults``): what "default" means on the settings page."""
    from backend.core import model_defaults

    return {"providers": model_defaults.defaults()}


@router.get("/credentials/models")
def list_provider_models(provider: str) -> dict[str, Any]:
    name = (provider or "").strip().lower()
    if name not in _MODEL_LIST_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"provider must be one of {', '.join(_MODEL_LIST_PROVIDERS)}")
    secret_names, env_name, wanted = _MODEL_LIST_PROVIDERS[name]
    key = next((value for value in (resolve_secret(None, secret) for secret in secret_names) if value), None)
    key = key or (os.environ.get(env_name) or "").strip()
    if not key:
        return {"models": [], "reason": "missing"}
    if fake_model.enabled():
        return {"models": [], "reason": "fake_model"}
    try:
        response = _http_request(
            "GET", f"{_provider_base_url(name)}/models",
            headers={"Authorization": f"Bearer {key}"}, timeout=model_key_check.TIMEOUT,
        )
    except httpx.HTTPError:
        return {"models": [], "reason": "network"}
    if response.status_code != 200:
        return {"models": [], "reason": f"http_{response.status_code}"}
    try:
        items = response.json().get("data") or []
    except ValueError:
        return {"models": [], "reason": "unreadable"}
    rows = [item for item in items if isinstance(item, dict) and wanted(str(item.get("id") or ""))]
    rows.sort(key=lambda item: item.get("created") or 0, reverse=True)
    return {"models": [str(item["id"]) for item in rows], "reason": "ok"}


@router.get("/preferences")
def get_preferences() -> dict[str, Any]:
    # ``text_model``: the provider and model a task that names none will use
    # (the saved one, or the first with a key when it has none), so the page
    # shows that instead of guessing a default (decision 6.31).
    return {"preferences": load_preferences(), "text_model": text_model_in_use()}


@router.post("/preferences")
def update_preferences(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Persist remembered user choices (browser login, Feishu export route)."""
    patch = {key: value for key, value in payload.items() if key in LOCAL_PREFERENCE_FIELDS}
    if not patch:
        raise HTTPException(status_code=400, detail="No supported preference in payload")
    try:
        return {"preferences": save_preferences(patch)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runtime-config")
def runtime_config() -> dict[str, Any]:
    return {
        "auth_mode": "open",
        "execution": "local",
        "allowed_stt_providers": list(allowed_stt_providers()),
        "default_stt_provider": default_stt_provider(),
        "show_maintainer_settings": True,
        "limits": _limits(),
        # The Agent page prints MCP config and check commands from these, so
        # they name this checkout and the interpreter actually running it
        # instead of placeholders the user has to fill in.
        "repo_root": str(PROJECT_ROOT),
        "python_executable": sys.executable,
        # Wired by the local processing router: POST /jobs/{id}/retry re-runs
        # from the stored source file on the local hub.
        "features": {
            "job_retry_from_stored_source": True,
            # Whether this edition writes the note itself, from the cut media.
            # When it does, the pipeline's own note stage never runs — and the
            # settings that only steer that stage (illustrate the note, which
            # note strategy) steer nothing, so the page must not offer them.
            # Switchable by env, so the page asks rather than assuming.
            "writes_its_own_note": local_intake_flow.auto_note_enabled(),
        },
    }


# Who does each step and what needs the person (decision 6.24). The page passes
# the two choices still kept in the browser; see backend/core/workflow_status.py.
@router.get("/workflow-status")
def get_workflow_status(
    default_source: str = "",
    voice_enhance: str = "",
    skip_ai_summary: str = "",
) -> dict[str, Any]:
    return workflow_status({
        "default_source": default_source,
        "voice_enhance": voice_enhance,
        "skip_ai_summary": skip_ai_summary,
    })


# Starts (or retries) downloading the transcription model in the background:
# the start page's button and its first look at a missing model
# (backend/core/speech_model_download.py). Answers the download's state.
@router.post("/speech-model/download")
def start_speech_model_download() -> dict[str, Any]:
    return speech_model_download.start()


# Whether an agent can connect (the access token is set) and when one last did.
@router.get("/agent-access/status")
def get_agent_access_status() -> dict[str, Any]:
    return agent_access_status()


@router.get("/speaker-diarization/status")
def get_speaker_diarization_status() -> dict[str, Any]:
    return diarization_status()


@router.get("/hotword-libraries", include_in_schema=False)
def removed_hotword_libraries() -> None:
    raise HTTPException(
        status_code=410,
        detail="Built-in hotword libraries have been removed",
    )
