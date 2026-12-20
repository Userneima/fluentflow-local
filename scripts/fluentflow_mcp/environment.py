"""Tools for where FluentFlow keeps its data and its speech models: reading
both folders (with where each value comes from) and moving them by writing the
repository's ``.env``. The port is read only; changing it is the installer's.
"""
from __future__ import annotations

from typing import Any

from . import core
from .core import tool


@tool(
    description=("Where FluentFlow keeps its files right now. data_dir: the 数据目录 (task records, recordings, "
        "notes). model_dir: the 模型目录, i.e. HF_HOME, with hub_cache beside it (HF_HUB_CACHE, where the "
        "speech models really are; normally model_dir/hub). port: in_use is the port this service answers "
        "on; source is .env when the file names that port, command when the service was started with another "
        "(a restart would use the file's), default when the file names none; change_with says how to change "
        "it. install_folder: where the product is installed. install_folder_source: .fluentflow-home for a marked "
        "one-folder install, project_root otherwise. env_file: the .env an update_environment writes. "
        "For each setting: source is environment, .env or default (the value the product chose), command on "
        "the port, default is that default, in_env_file is what .env holds now, restart_needed means .env "
        "already differs from what this service uses so a restart applies it, overridden_by_environment means "
        "a variable outside .env wins over the line there. Use it when the user asks where the data or the "
        "models are, before update_environment, and when they are unexpectedly somewhere else."),
    input_schema={"type": "object", "properties": {"api_base": {"type": "string"}}},
)
def get_environment(api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request("GET", "/agent/v1/environment", api_base=api_base, client_id=client_id)


@tool(
    description=("Move the 数据目录 (data_dir, written to .env as FLUENTFLOW_DATA_DIR) or the 模型目录 "
        "(model_dir, written as HF_HOME). Exactly those two names: the port is not changeable here, because a "
        "new port also has to be registered with the user's agent and only the install script does that — to "
        "change it, have the user run the install script again in the install folder. "
        "Ask the user before calling: the change takes effect the next time FluentFlow starts (this tool never "
        "restarts the service), existing tasks are not moved to the new data folder (FluentFlow then reads only "
        "the new one, so the old folder's tasks disappear from the list unless its files are copied over), and "
        "the transcription models are downloaded again into a new model folder (about 1.5-3 GB). "
        "Checks before anything is written: an absolute path (~ allowed), writable, outside the code folder. Use a dedicated "
        "subfolder, never a volume root, home or shared system directory. Missing folders are created. Refused while a "
        "task is being worked on, and on a test copy. An explicit empty string removes the line and goes back to "
        "the default folder. Answer: changed (from/to per name), restart_required, in_effect_now, after_restart, "
        "how_to_revert (only reuse a non-null argument; protected locations cannot be restored), backup (the .env as it was), and notes worth telling the user. "
        "Read the from/to and how_to_revert back to them afterwards."),
    input_schema={
        "type": "object",
        "properties": {
            "data_dir": {
                "type": "string",
                "description": "The 数据目录 for tasks, recordings and notes, as an absolute path; \"\" for the default.",
            },
            "model_dir": {
                "type": "string",
                "description": "The 模型目录 (HF_HOME) for the speech models, as an absolute path; \"\" for the default.",
            },
            "api_base": {"type": "string"},
        },
    },
)
def update_environment(data_dir: str | None = None, model_dir: str | None = None,
                       api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    for name, value in (("data_dir", data_dir), ("model_dir", model_dir)):
        if value is not None:
            changes[name] = value
    return core._agent_request(
        "POST", "/agent/v1/environment", api_base=api_base, client_id=client_id, payload={"changes": changes},
    )
