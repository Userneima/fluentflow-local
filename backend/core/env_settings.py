"""Where FluentFlow keeps its data and its speech models, and how an agent moves those two.

The folders in effect come from ``runtime_paths`` (the process environment
first, then the repository's ``.env``), and the shell launchers read the same
lines with the same rule. Nothing here reads a path a second way: this module
adds only the writing side — which two names may be changed, the checks a new
folder has to pass, and a ``.env`` edit that either lands whole or not at all
(a temporary file renamed over the old one, and the old file kept).

The port is read, never written: the launcher and the installer choose it
(``FLUENTFLOW_LOCAL_PORT``), and a different port also has to be registered
with the user's agent (the installer sets ``FLUENTFLOW_API_BASE`` when it
registers the tools), so an agent changing it here would leave the agent's own
tools pointing at nothing.

A running service keeps the folders it started with: a save says so, and says
how to put the previous value back. Moving the data leaves the old folder's
tasks where they are, and moving the models makes the next transcription
download them again; both are said with the answer rather than done.
"""

from __future__ import annotations

import codecs
import os
import shutil
import stat
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.core import release_check, runtime_paths, task_activity, test_copy
from backend.core.job_store import list_job_states

# The two settings an agent may move, in the words the answers use, and the
# names in ``.env`` that ``runtime_paths`` reads.
CHANGEABLE = {"data_dir": "FLUENTFLOW_DATA_DIR", "model_dir": "HF_HOME"}
PORT_ENV = "FLUENTFLOW_LOCAL_PORT"
DEFAULT_PORT = 8000

# One save at a time: two agents writing at once would each write the file
# without the other's change. Every writer is this service (the page and the
# MCP tools both reach it over HTTP).
_WRITE_LOCK = threading.RLock()

_PORT_CHANGE = (
    "端口只读：改端口要在安装目录里重新运行安装脚本，它会按新端口重注册 agent 工具"
    f"（.env 里的 {PORT_ENV} 决定下一次启动用哪个端口）。"
)


def _where(name: str, in_effect: Any, default: Any, stated: dict[str, str]) -> dict[str, Any]:
    """A setting's value now, where it came from, and whether ``.env`` says
    something this process has not taken yet (a restart would)."""
    in_file = stated.get(name) or None
    if name in os.environ:
        from_file = name in runtime_paths.FROM_ENV_FILE
        source = ".env" if from_file else "environment"
        # An environment variable outside .env wins over the file's line: a
        # restart would still not use it, so that is not a pending restart.
        restart = bool(from_file and (os.environ.get(name) or "") != (in_file or ""))
        overridden = bool(in_file) and not from_file
    else:
        source = ".env" if in_file else "default"
        restart = bool(in_file)
        overridden = False
    return {
        "in_effect": in_effect,
        "source": source,
        "env": name,
        "default": default,
        "in_env_file": in_file,
        "restart_needed": restart,
        "overridden_by_environment": overridden,
    }


def read_environment(*, port: int | None = None) -> dict[str, Any]:
    """The data folder, the model folder, the port and the install folder, each
    with where its value comes from."""
    env_file = runtime_paths.project_env_file()
    stated = runtime_paths.read_env_file(env_file)
    data_dir = _where(
        "FLUENTFLOW_DATA_DIR", str(runtime_paths.app_data_root()), str(runtime_paths.default_app_data_root()), stated,
    )
    model_dir = _where(
        "HF_HOME", str(runtime_paths.huggingface_home()), str(runtime_paths.default_huggingface_home()), stated,
    )
    # ``HF_HUB_CACHE`` wins over HF_HOME/hub: reported with the models so a
    # wrong "the models are here" is not said, and never changed by this tool.
    model_dir["hub_cache"] = _where(
        "HF_HUB_CACHE", str(runtime_paths.huggingface_cache_root()),
        str(runtime_paths.default_huggingface_home() / "hub"), stated,
    )
    port_setting = _where(PORT_ENV, port, DEFAULT_PORT, stated)
    port_setting["change_with"] = _PORT_CHANGE
    return {
        "ok": True,
        "env_file": str(env_file),
        "install_folder": str(release_check.install_folder()),
        "data_dir": data_dir,
        "model_dir": model_dir,
        "port": port_setting,
        "changeable": sorted(CHANGEABLE),
    }


def update_environment(changes: dict[str, Any]) -> dict[str, Any]:
    """Save ``data_dir`` and/or ``model_dir`` into ``.env``; a running service
    uses them after a restart.

    An explicit empty string removes the line, which puts the default back.
    Anything else is refused before a byte is written: a third name, the port,
    a folder a task would be cut off from, or a target that cannot be made.
    """
    if not isinstance(changes, dict) or not changes:
        raise ValueError("没有要改的目录。给 data_dir（数据目录）或 model_dir（模型目录）中的一个。")
    unknown = sorted(set(changes) - set(CHANGEABLE))
    if unknown:
        raise ValueError(
            f"这些不能改：{'、'.join(unknown)}。只收 data_dir（{CHANGEABLE['data_dir']}）和 "
            f"model_dir（{CHANGEABLE['model_dir']}）；{_PORT_CHANGE}"
        )
    running = _running_tasks()
    if running:
        raise ValueError(
            f"还有 {len(running)} 个任务在处理（{running[0]['what']}），等它们做完再改目录。"
        )
    if test_copy.enabled():
        raise ValueError("这是测试副本：改 .env 会改到真正装的那一份，测试副本不放行。")

    wanted: dict[str, str] = {}
    for key, raw in changes.items():
        if raw is None:
            raise ValueError(f"{key} 要给一个绝对路径；要去掉这一项、回到默认目录，传空字符串。")
        if not isinstance(raw, str):
            raise ValueError(f"{key} 要是字符串（绝对路径）。")
        text = raw.strip()
        wanted[CHANGEABLE[key]] = _checked_folder(text, key) if text else ""

    env_file = runtime_paths.project_env_file()
    stated = runtime_paths.read_env_file(env_file)
    before = {name: (stated.get(name) or None) for name in wanted}
    in_effect_now = {
        "data_dir": str(runtime_paths.app_data_root()),
        "model_dir": str(runtime_paths.huggingface_home()),
    }
    pending = {name: value for name, value in wanted.items() if (before[name] or "") != value}
    if not pending:
        return {
            "ok": True,
            "env_file": str(env_file),
            "changed": {},
            "restart_required": False,
            "notes": [".env 里已经是这些值，什么都没有写。"],
        }

    with _WRITE_LOCK:
        backup = _backup(env_file)
        try:
            _write_env(env_file, pending)
        except Exception as exc:
            if backup is not None:
                backup.unlink(missing_ok=True)
            if isinstance(exc, (OSError, ValueError)):
                raise ValueError(f"写 {env_file} 失败（{exc}），原来的文件没动。") from exc
            raise
        after = runtime_paths.read_env_file(env_file)
    defaults = {
        "FLUENTFLOW_DATA_DIR": str(runtime_paths.default_app_data_root()),
        "HF_HOME": str(runtime_paths.default_huggingface_home()),
    }
    changed = {
        key: {"env": name, "from": before[name], "to": after.get(name) or None}
        for key, name in CHANGEABLE.items()
        if name in pending
    }
    revert = {}
    for key, name in CHANGEABLE.items():
        if name not in pending:
            continue
        old = before[name]
        revert[key] = {
            "argument": old or "",
            "says": (f"再调用 update_environment，{key} 传 {old}" if old
                     else f"再调用 update_environment，{key} 传空字符串，去掉这一行，回到默认目录 {defaults[name]}"),
        }

    notes = [
        "已经写进 .env，但这个服务还在用原来的目录：重启 FluentFlow 之后才用新目录。",
    ]
    if "FLUENTFLOW_DATA_DIR" in pending:
        notes.append(
            f"旧目录（{in_effect_now['data_dir']}）里的任务记录、原片和笔记没有搬：重启后 FluentFlow 只看新目录，"
            "要接着用原来的任务，把旧目录里的文件搬到新目录（这个工具不搬）。"
        )
    if "HF_HOME" in pending:
        notes.append(
            "转录模型不跟着搬：重启后第一次转录会在新目录重新下载（约 1.5 到 3 GB），"
            "或者把旧模型目录里的文件搬过去。"
        )
        hub_cache = (os.environ.get("HF_HUB_CACHE") or stated.get("HF_HUB_CACHE") or "").strip()
        if hub_cache:
            notes.append(
                f"另外设置了 HF_HUB_CACHE（{hub_cache}），转录模型实际放在那里：要让模型跟着 HF_HOME 走，"
                "还要去掉这一项（这个工具不碰它）。"
            )
    if backup is not None:
        notes.append(f"改动之前的 .env 备份在 {backup}。")

    return {
        "ok": True,
        "env_file": str(env_file),
        "backup": None if backup is None else str(backup),
        "changed": changed,
        "restart_required": True,
        "in_effect_now": {key: in_effect_now[key] for key in ("data_dir", "model_dir") if CHANGEABLE[key] in pending},
        "after_restart": {
            key: (wanted[name] or defaults[name]) for key, name in CHANGEABLE.items() if name in pending
        },
        "how_to_revert": revert,
        "notes": notes,
    }


def _running_tasks() -> list[dict[str, Any]]:
    """Tasks waiting or being worked on, asked of ``task_activity`` (the one
    judge of whether a task is busy)."""
    running = []
    for job in list_job_states():
        current = task_activity.activity(job)
        if current.busy:
            running.append({"task_id": job.get("task_id"), "what": current.label})
    return running


def _inside(folder: Path, root: Path) -> bool:
    """``folder`` is ``root`` or under it; compared without case, since the
    Mac and Windows disks usually ignore it (a refusal is the safe side)."""
    target = str(folder).lower()
    base = str(root).lower()
    return target == base or target.startswith(base.rstrip(os.sep) + os.sep)


def _checked_folder(text: str, key: str) -> str:
    """The folder a setting may point at, made if it is missing, or a refusal."""
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{key} 要给绝对路径（可以以 ~/ 开头），{text} 不是。")
    if any(char in text for char in "\n\r\t") or "$" in text:
        raise ValueError(f"{key}（{text}）里有换行、制表符或 $，写进 .env 后会被读成别的东西：换一个目录名。")
    folder = path.resolve()
    for root, what in (
        (Path(runtime_paths.PROJECT_ROOT).resolve(), "代码目录"),
        (release_check.install_folder().resolve(), "安装目录"),
    ):
        if _inside(folder, root):
            raise ValueError(
                f"{key} 不能放在{what}里面（{folder}）：更新和卸载会换掉那个目录，里面的东西会跟着丢。"
            )
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"建不了 {folder}：{exc}。换一个能建的目录。") from exc
    if not folder.is_dir():
        raise ValueError(f"{folder} 不是文件夹。")
    try:
        handle, probe = tempfile.mkstemp(prefix=".fluentflow-write-check-", dir=str(folder))
        os.close(handle)
        os.unlink(probe)
    except OSError as exc:
        raise ValueError(f"{folder} 不能写入：{exc}。换一个能写的目录。") from exc
    return str(folder)


def _backup(env_file: Path) -> Path | None:
    """A copy of ``.env`` as it was, before it is replaced."""
    if not env_file.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = env_file.with_name(f"{env_file.name}.bak-{stamp}")
    kept = 1
    while target.exists():
        target = env_file.with_name(f"{env_file.name}.bak-{stamp}-{kept}")
        kept += 1
    try:
        shutil.copy2(env_file, target)
    except OSError as exc:
        raise ValueError(f"备份 {env_file} 失败（{exc}），没有改动任何东西。") from exc
    return target


def _with_changes(lines: list[str], values: dict[str, str]) -> list[str]:
    """Every other line as it was; each changed name ends up as one line.

    Duplicates of a changed name are dropped, not left beside the new one: the
    last line wins when the file is read, and a second line saying another
    folder would be read by a human as the setting.
    """
    for name, value in values.items():
        new_line = None if value == "" else runtime_paths.env_line(name, value)
        places = [index for index, line in enumerate(lines) if runtime_paths.env_line_key(line) == name]
        if not places:
            if new_line is not None:
                lines.append(new_line)
            continue
        last = places[-1]
        kept = []
        for index, line in enumerate(lines):
            if index == last:
                if new_line is not None:
                    kept.append(new_line)
            elif index in places:
                continue
            else:
                kept.append(line)
        lines = kept
    return lines


def _write_env(env_file: Path, values: dict[str, str]) -> None:
    """Replace ``.env`` with this one change, whole or not at all."""
    try:
        raw = env_file.read_bytes() if env_file.is_file() else b""
    except OSError as exc:
        raise ValueError(f"读不了 {env_file}：{exc}，没有改动任何东西。") from exc
    has_bom = raw.startswith(codecs.BOM_UTF8)
    text = raw.decode("utf-8-sig") if raw else ""
    ended_with_newline = not text or text.endswith(("\n", "\r"))
    body = "\n".join(_with_changes(text.splitlines(), values))
    content = body + ("\n" if body and ended_with_newline else "")

    env_file.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o600
    if env_file.exists():
        try:
            mode = stat.S_IMODE(env_file.stat().st_mode)
        except OSError:
            pass
    handle, temporary = tempfile.mkstemp(prefix=f".{env_file.name}.", suffix=".tmp", dir=str(env_file.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            if has_bom:
                stream.write("\ufeff")
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary, mode)
        except OSError:
            pass
        os.replace(temporary, env_file)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    if os.name == "posix":
        # The rename itself reaches the disk only with the folder's entry.
        try:
            folder = os.open(str(env_file.parent), os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        except OSError:
            pass


__all__ = ["CHANGEABLE", "read_environment", "update_environment"]
