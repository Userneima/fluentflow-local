"""What an agent may read and change in FluentFlow's settings, and how.

One file holds the agent's side of four judgements: which options exist (the
same ``LOCAL_PREFERENCE_FIELDS`` the page saves), which model providers have a
Key, how a Key is taken from an environment variable or a file (never from the
conversation), and what this service is. Values themselves are read and saved
by ``local_config``; a Key check is ``model_key_check``; the note writing rules
are ``note_skills``.

No function here returns a Key, or any part of one.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from backend.core import (
    device_profile,
    model_key_check,
    note_feedback,
    note_skills,
    release_check,
    speaker_diarization,
    task_activity,
    versioning,
)
from backend.core.job_store import list_job_states
from backend.core.local_config import (
    LOCAL_PREFERENCE_FIELDS,
    LOCAL_SENSITIVE_FIELDS,
    get_sensitive_setting,
    load_preferences,
    save_preferences,
    save_secret_patch,
    secret_origin,
)
from backend.core.local_entry_guards import text_model_in_use
from backend.core.runtime_paths import (
    app_data_root,
    default_diarization_model_dir,
    default_pyannote_model_dir,
)

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _preferences_view() -> dict[str, Any]:
    saved = load_preferences()
    return {name: saved.get(name) for name in sorted(LOCAL_PREFERENCE_FIELDS)}


def _in_effect() -> dict[str, Any]:
    """The choices a task that names none really gets, where a default can
    stand in for a value that was never saved."""
    return {
        "cpu_usage": device_profile.cpu_usage(),
        "processing_preset": device_profile.preset(),
        "text_model": text_model_in_use(),
    }


def _key_origin(provider: str) -> dict[str, Any]:
    """Whether this provider has a Key at all, and where the one in use is.

    ``local_config.secret_origin`` makes that judgement, in the same tables
    the value lookup reads. No value is read here.
    """
    secret_name, _, _ = model_key_check.PROVIDERS[provider]
    return secret_origin(secret_name)


def _note_style_view() -> dict[str, Any]:
    skill = note_skills.load_note_skill()
    return {
        "skill": {"text": skill.text, "version": skill.version, "is_default": skill.is_default},
        "history": note_skills.history_entries(),
        "rules_log": note_feedback.rules_log(),
    }


def read_settings(*, port: int | None = None) -> dict[str, Any]:
    skill = note_skills.load_note_skill()
    return {
        "ok": True,
        "preferences": _preferences_view(),
        "in_effect": _in_effect(),
        # Only whether each provider has one: never the Key itself.
        "keys_configured": {
            provider: _key_origin(provider)["configured"] for provider in model_key_check.PROVIDERS
        },
        "paths": {
            "data_dir": str(app_data_root()),
            "speech_models": str(
                Path(os.environ.get("HF_HOME") or (Path.home() / ".cache" / "huggingface")).expanduser()
            ),
            "speaker_models": str(default_diarization_model_dir()),
            "pyannote_models": str(default_pyannote_model_dir()),
        },
        "port": port,
        "install_folder": str(release_check.install_folder()),
        "note_style": {
            "version": skill.version,
            "is_default": skill.is_default,
        },
        "version": versioning.get_app_version(),
    }


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Save a whole patch and say what changed, before and after.

    An unknown name is an error rather than being ignored: an agent that
    mistyped ``ai_provider`` must hear it instead of believing it saved.
    """
    if not isinstance(patch, dict) or not patch:
        raise ValueError("没有要改的选项。")
    unknown = sorted(set(patch) - LOCAL_PREFERENCE_FIELDS)
    if unknown:
        raise ValueError(f"这些不是能改的选项：{', '.join(unknown)}。")
    before = _preferences_view()
    after_saved = save_preferences(patch)
    after = {name: after_saved.get(name) for name in sorted(LOCAL_PREFERENCE_FIELDS)}
    changed = {
        name: {"from": before.get(name), "to": after.get(name)}
        for name in after
        if before.get(name) != after.get(name)
    }
    return {
        "ok": True,
        "changed": changed,
        "before": before,
        "after": after,
        "in_effect": _in_effect(),
    }


def _read_key_source(source: str) -> tuple[str, str]:
    """``env:NAME`` or ``file:/path``: where a Key is taken from, and its value."""
    text = (source or "").strip()
    prefix, _, argument = text.partition(":")
    prefix = prefix.strip().lower()
    argument = argument.strip()
    if prefix == "env":
        if not _ENV_NAME.fullmatch(argument):
            raise ValueError("环境变量名要像 DEEPSEEK_API_KEY 这样，只含字母、数字和下划线。")
        value = (os.environ.get(argument) or "").strip()
        if not value:
            raise ValueError(f"环境变量 {argument} 是空的，没有写入任何 Key。")
        return f"env:{argument}", value
    if prefix == "file":
        path = Path(argument).expanduser()
        if not argument or not path.is_absolute():
            raise ValueError("文件要写绝对路径，例如 file:/Users/you/key.txt。")
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"读不了 {path}：{exc}") from exc
        if not value:
            raise ValueError(f"{path} 是空的，没有写入任何 Key。")
        if "\n" in value or "\r" in value:
            raise ValueError(f"{path} 里不止一行，Key 应该只有一行。")
        return f"file:{path}", value
    raise ValueError("Key 只能从环境变量或本机文件读：env:变量名 或 file:/路径。要删除就让 source 留空。")


def set_model_key(provider: str, source: str | None) -> dict[str, Any]:
    """Save a provider's Key from a variable or a file; an empty source deletes it.

    The conversation never carries the Key: only where to read it.
    """
    name = (provider or "").strip().lower()
    if name not in model_key_check.PROVIDERS:
        raise ValueError(f"不支持的服务商：{provider}。可选：{', '.join(model_key_check.PROVIDERS)}。")
    secret_name, _, label = model_key_check.PROVIDERS[name]
    given = (source or "").strip()
    if given:
        used, value = _read_key_source(given)
        save_secret_patch({secret_name: value}, allowed_fields=LOCAL_SENSITIVE_FIELDS)
        action = "saved"
    else:
        used = ""
        save_secret_patch({secret_name: ""}, allowed_fields=LOCAL_SENSITIVE_FIELDS)
        action = "removed"
    origin = _key_origin(name)
    return {
        "ok": True,
        "provider": name,
        "label": label,
        "action": action,
        "source": used,
        **origin,
    }


def check_model_key(provider: str) -> dict[str, Any]:
    """Whether the saved Key of ``provider`` works, in the page's own words."""
    name = (provider or "").strip().lower()
    if name not in model_key_check.PROVIDERS:
        raise ValueError(f"不支持的服务商：{provider}。可选：{', '.join(model_key_check.PROVIDERS)}。")
    secret_name, _, label = model_key_check.PROVIDERS[name]
    checked = model_key_check.check_key(name, get_sensitive_setting(secret_name) or "")
    return {"provider": name, "label": label, **checked}


def note_style_view() -> dict[str, Any]:
    return _note_style_view()


def save_note_style(text: str, base_version: str) -> dict[str, Any]:
    """Save a candidate the user agreed to, replacing the current writing rules.

    A version is required, so a candidate written from an older read cannot
    quietly overwrite a change made meanwhile.
    """
    if not str(base_version or "").strip():
        raise note_skills.NoteSkillConflict("请先读取当前笔记写法，再带上版本号保存。")
    note_skills.save_user_skill(text, base_version=str(base_version).strip())
    return _note_style_view()


def restore_note_style(
    *, name: str | None = None, use_default: bool = False, base_version: str,
) -> dict[str, Any]:
    note_skills.restore_user_skill(name=name or None, use_default=use_default is True, base_version=base_version)
    return _note_style_view()


def service_info(*, port: int | None = None) -> dict[str, Any]:
    running = []
    for job in list_job_states():
        current = task_activity.activity(job)
        if not current.busy:
            continue
        running.append({
            "task_id": job.get("task_id"),
            "what": current.label,
            "step": current.current_step,
        })
    return {
        "ok": True,
        "version": versioning.get_app_version(),
        "port": port,
        "install_folder": str(release_check.install_folder()),
        "running": running,
        "busy": bool(running),
        "speaker": speaker_diarization.diarization_status(),
    }


__all__ = [
    "check_model_key",
    "note_style_view",
    "read_settings",
    "restore_note_style",
    "save_note_style",
    "service_info",
    "set_model_key",
    "update_settings",
]
