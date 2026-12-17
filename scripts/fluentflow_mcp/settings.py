"""Tools for FluentFlow's settings an agent may read and change: the options a
task uses when it names none, model Keys (never through the conversation), the
note writing rules, and what this service is.
"""
from __future__ import annotations

from typing import Any

from . import core
from .core import tool

_PROVIDERS = ["deepseek", "openai", "qwen", "kimi", "mimo", "anthropic"]


@tool(
    description=("Every setting FluentFlow holds that a task can use, and what this service is. "
        "preferences: the saved value of each option, null when never saved. in_effect: what a task "
        "that names none really gets (cpu_usage, processing_preset, text_model with provider/model/"
        "saved_provider/saved_model) — the text model may have been filled in from the first provider "
        "that has a Key. keys_configured: per provider, whether a Key is available at all (true/false; "
        "the Key itself is never returned). paths: data folder, where the speech models and the "
        "speaker/pyannote models live. port, install_folder, version, and note_style (the writing "
        "rules' version and whether they are the product's default). Use it before changing a setting, "
        "to tell the user what it is now; use get_service_info only for what is running."),
    input_schema={"type": "object", "properties": {"api_base": {"type": "string"}}},
)
def get_settings(api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request("GET", "/agent/v1/settings", api_base=api_base, client_id=client_id)


@tool(
    description=("Change saved settings. Only the fields in changes are touched; every value goes "
        "through the same checks the settings page uses. Unknown field names are an error, not ignored. "
        "Fields: cpu_usage light/balanced/full (电脑占用：省着用/留出余量/不限制), processing_preset "
        "quality/size (处理偏好：画质优先/省空间), ai_provider deepseek/openai/qwen/kimi/mimo, ai_model "
        "(empty = the provider's default), speaker_diarization true/false (说话人区分), export_to_lark "
        "true/false (处理完成后自动导出到飞书), align_note_sections true/false (笔记跟随播放：给笔记各节标出录像时间段；agent 写的笔记交付前要自己对上), video_cookies_browser (a browser name, empty = none), "
        "youtube_auto_open true/false (open the video in a browser for YouTube bot checks, off by default), "
        "lark_export_route auto/local_cli/openapi (飞书导出路线), lark_folder_token (飞书文件夹链接), obsidian_vault (the Obsidian vault folder notes are exported "
        "into; empty = the only vault, or ask at the first export). "
        "This changes cost and results: before calling, say what you are about to change and why; after, "
        "read changed's from/to back to the user and say how to put the old value back."),
    input_schema={
        "type": "object",
        "properties": {
            "changes": {
                "type": "object",
                "description": "Only the settings to change.",
                "properties": {
                    "cpu_usage": {"type": "string", "enum": ["light", "balanced", "full"]},
                    "processing_preset": {"type": "string", "enum": ["quality", "size"]},
                    "ai_provider": {"type": "string", "enum": ["deepseek", "openai", "qwen", "kimi", "mimo"]},
                    "ai_model": {"type": "string"},
                    "speaker_diarization": {"type": "boolean"},
                    "export_to_lark": {"type": "boolean"},
                    "align_note_sections": {"type": "boolean"},
                    "youtube_auto_open": {"type": "boolean"},
                    "video_cookies_browser": {"type": "string"},
                    "lark_export_route": {"type": "string", "enum": ["auto", "local_cli", "openapi"]},
                    "lark_folder_token": {"type": "string"},
                    "obsidian_vault": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "api_base": {"type": "string"},
        },
        "required": ["changes"],
    },
)
def update_settings(changes: dict[str, Any], api_base: str | None = None,
                    client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request(
        "POST", "/agent/v1/settings", api_base=api_base, client_id=client_id, payload={"changes": changes},
    )


@tool(
    description=("Save a provider's model Key, or delete it. Never ask the user to paste the Key into "
        "the conversation: it would stay in the transcript. The reliable way is a file FluentFlow owns: "
        "have them save the Key in the file the answer names (get_settings' key_files, one per provider: "
        "<data folder>/keys/<provider>.key), then pass source=\"file:<that path>\". Any other file is "
        "refused, so no unrelated secret can be turned into a provider Key. An environment variable "
        "works only if it is this provider's own (DEEPSEEK_API_KEY and the like) and the service can "
        "read it — one exported in their own terminal is not visible to FluentFlow; put it in the "
        "repository's .env or the environment FluentFlow starts with, then source=\"env:NAME\". "
        "Changing a variable .env already had takes a service restart; a new name added to .env is "
        "picked up now. source is required: an explicit \"\" deletes the saved Key (a "
        "variable or .env key that still holds one keeps working; from_environment says so), while "
        "leaving source out is refused and deletes nothing. The request accepts only provider and "
        "source; any other field is refused, so never send a Key or secret in it. The Key is never "
        "returned. provider is the same id update_settings uses for "
        "ai_provider, plus anthropic for the visual-note Key. Ask before overwriting a Key that is "
        "already saved (get_settings' keys_configured)."),
    input_schema={
        "type": "object",
        "properties": {
            "provider": {"type": "string", "enum": _PROVIDERS},
            "source": {
                "type": "string",
                "description": "file:<the provider's key file under the data folder>/keys (preferred) or env:the provider's own variable; an explicit empty string deletes the saved Key.",
            },
            "api_base": {"type": "string"},
        },
        "required": ["provider", "source"],
    },
)
def set_model_key(provider: str, source: str, api_base: str | None = None,
                  client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request(
        "POST", "/agent/v1/settings/model-key", api_base=api_base, client_id=client_id,
        payload={"provider": provider, "source": source},
    )


@tool(
    description=("Whether a provider's saved Key really works, in plain Chinese: ok, reason and message "
        "say a wrong key, an empty account or an unreachable server apart. Reads the saved Key only — "
        "the Key is not an argument and is not returned. DeepSeek is checked by its balance lookup "
        "(free); other providers by listing their models (free); Anthropic by one-token request to the "
        "note model (a fraction of a cent). With the fake model on, nothing is sent and the answer says so. "
        "Use it after set_model_key, and when notes fail with a key or balance error."),
    input_schema={
        "type": "object",
        "properties": {
            "provider": {"type": "string", "enum": _PROVIDERS},
            "api_base": {"type": "string"},
        },
        "required": ["provider"],
    },
)
def check_model_key(provider: str, api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request(
        "POST", "/agent/v1/settings/model-key/check", api_base=api_base, client_id=client_id,
        payload={"provider": provider},
    )


@tool(
    description=("How notes are written, and how to change it with the user's agreement. action=read "
        "(default): the current rules (skill.text, version, is_default), every earlier version "
        "(history: name, saved_at) and the rules that came from feedback (rules_log). action=save: "
        "save the complete new rules as skill.text with the base_version you read; they replace the "
        "current ones, and the replaced version is kept. action=restore: put back history's name, or "
        "the product's current default with use_default=true, with the base_version you read. "
        "A candidate is yours to write: from the user's edits or examples, show them the proposed rules "
        "and from what; save only after they agree. Discarding a candidate means nothing is saved. "
        "A stale base_version comes back 409: read again, merge, and retry. Saving affects future "
        "notes only, never ones already written."),
    input_schema={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["read", "save", "restore"], "default": "read"},
            "text": {"type": "string", "description": "action=save: the complete new rules."},
            "name": {"type": "string", "description": "action=restore: a name from history."},
            "use_default": {"type": "boolean", "description": "action=restore: follow the product's default."},
            "base_version": {
                "type": "string",
                "description": "The skill.version you read; required for save and restore.",
            },
            "api_base": {"type": "string"},
        },
    },
)
def note_style(action: str = "read", text: str | None = None, name: str | None = None,
               use_default: bool = False, base_version: str | None = None,
               api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    if action == "save":
        payload = {key: value for key, value in (("text", text), ("base_version", base_version)) if value is not None}
        return core._agent_request("POST", "/agent/v1/note-style", api_base=api_base, client_id=client_id,
                                   payload=payload)
    if action == "restore":
        payload: dict[str, Any] = {"use_default": use_default is True}
        for key, value in (("name", name), ("base_version", base_version)):
            if value:
                payload[key] = value
        return core._agent_request("POST", "/agent/v1/note-style/restore", api_base=api_base,
                                   client_id=client_id, payload=payload)
    return core._agent_request("GET", "/agent/v1/note-style", api_base=api_base, client_id=client_id)


@tool(
    description=("What this FluentFlow is: version, port, install_folder, whether any task is being "
        "worked on right now (busy, and running: task_id, what it is doing, its step), and the speaker "
        "engine (speaker.available, backend, requested_backend, fallback_reason, dependency_installed, "
        "models_local, model_dir). Use it when the user asks whether FluentFlow is running, whether it "
        "is busy, or why 说话人区分 is not available; use get_settings for what can be changed. A task "
        "waiting for the agent to judge its cut is not busy."),
    input_schema={"type": "object", "properties": {"api_base": {"type": "string"}}},
)
def get_service_info(api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request("GET", "/agent/v1/service-info", api_base=api_base, client_id=client_id)
