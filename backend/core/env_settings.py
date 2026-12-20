"""Where FluentFlow keeps its data and its speech models, and how an agent moves those two.

The folders in effect come from ``runtime_paths`` (the process environment
first, then the repository's ``.env``), and the shell launchers read the same
lines with the same rule. Nothing here reads a path a second way: this module
adds only the writing side — which two names may be changed, the checks a new
folder has to pass, and a ``.env`` edit that either lands whole or not at all
(a temporary file renamed over the old one, and the old file kept).

A value in ``.env`` may be written with a ``${NAME}`` reference, as a one-folder
Windows install does (``${FLUENTFLOW_HOME}\\data``): checks run on the folder it
means, and both the answer and "how to revert" give the text the file holds, so
a revert writes back the same line and is accepted by these same checks.

The port is read, never written: the launcher and the installer choose it
(``FLUENTFLOW_LOCAL_PORT``), and a different port also has to be registered
with the user's agent (the installer sets ``FLUENTFLOW_API_BASE`` when it
registers the tools), so an agent changing it here would leave the agent's own
tools pointing at nothing.

A running service keeps the folders it started with (``runtime_paths
.pin_running_paths``); a save says so, and says how to put the previous value
back. Moving the data leaves the old folder's tasks where they are — including
the ones waiting for the agent to judge a cut — and moving the models makes the
next transcription download them again; both are said with the answer rather
than done.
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
# without the other's change, and the second one's "before" would be stale.
# Every writer is this service (the page and the MCP tools both reach it over
# HTTP), so one lock in one process covers them.
_WRITE_LOCK = threading.RLock()

_PORT_CHANGE = (
    "端口只读：改端口要在安装目录里重新运行安装脚本，它会按新端口重注册 agent 工具"
    f"（.env 里的 {PORT_ENV} 决定下一次启动用哪个端口）。"
)


def _where(name: str, in_effect: Any, default: Any, in_file: str | None, means: str | None) -> dict[str, Any]:
    """A setting's value now, where it came from, and whether ``.env`` says
    something this process has not taken yet (a restart would).

    ``in_file`` is the text the file holds (a ``${NAME}`` reference stays a
    reference); ``in_env_file_resolves_to`` says which folder that text means,
    when the two differ.
    """
    pinned = name in runtime_paths.PINNED_BY_SERVICE
    if name in os.environ and not pinned:
        from_file = name in runtime_paths.FROM_ENV_FILE
        source = ".env" if from_file else "environment"
        # An environment variable outside .env wins over the file's line: a
        # restart would still not use it, so that is not a pending restart.
        restart = bool(from_file and (os.environ.get(name) or "") != (means or ""))
        overridden = bool(means) and not from_file
    else:
        # Nothing outside set it: ``.env`` names it, or the default does. A
        # value pinned at startup is the one this service fixed then, so a
        # line changed since is waiting for the next start.
        source = ".env" if means else "default"
        restart = bool(means) and (os.environ.get(name) or "") != (means or "")
        overridden = False
    entry = {
        "in_effect": in_effect,
        "source": source,
        "env": name,
        "default": default,
        "in_env_file": in_file,
        "restart_needed": restart,
        "overridden_by_environment": overridden,
    }
    if in_file is not None and means != in_file:
        entry["in_env_file_resolves_to"] = means
    return entry


def _port_setting(port: int | None, in_file: str | None, meant: str | None) -> dict[str, Any]:
    """The port this service answers on, and whether ``.env`` asks for another.

    Judged by the port really in use, not by a variable: a launcher may start
    the service with ``--port`` while ``FLUENTFLOW_LOCAL_PORT`` is absent, and
    a later ``load_project_env`` (``workflow_status`` runs it on every request)
    fills the variable in from ``.env`` without anything listening there. What
    is compared is therefore the request's port against the file's line; when
    they differ, the line applies at the next start.
    """
    known = (meant or "").strip()
    if known.isdigit():
        if port is not None and str(port) == known:
            source, restart = ".env", False
        else:
            # Started on another port (a flag, a launcher's own default):
            # .env's line waits for the next start.
            source, restart = "command", port is not None
    elif port is not None and port != DEFAULT_PORT:
        source, restart = "command", False
    else:
        source, restart = "default", False
    return {
        "in_use": port,
        "in_effect": port,
        "source": source,
        "env": PORT_ENV,
        "default": DEFAULT_PORT,
        "in_env_file": in_file,
        "restart_needed": restart,
        "change_with": _PORT_CHANGE,
    }


def read_environment(*, port: int | None = None) -> dict[str, Any]:
    """The data folder, the model folder, the port and the install folder, each
    with where its value comes from."""
    env_file = runtime_paths.project_env_file()
    written = runtime_paths.read_env_file(env_file, expand=False)
    stated = runtime_paths.read_env_file(env_file)

    def where(name: str, in_effect: Any, default: Any) -> dict[str, Any]:
        return _where(name, in_effect, default, written.get(name) or None, stated.get(name) or None)

    model_dir = where(
        "HF_HOME", str(runtime_paths.huggingface_home()), str(runtime_paths.default_huggingface_home()))
    # ``HF_HUB_CACHE`` wins over HF_HOME/hub: reported with the models so a
    # wrong "the models are here" is not said, and never changed by this tool.
    model_dir["hub_cache"] = where(
        "HF_HUB_CACHE", str(runtime_paths.huggingface_cache_root()),
        str(runtime_paths.default_huggingface_home() / "hub"))
    folder, source = release_check.install_location()
    return {
        "ok": True,
        "env_file": str(env_file),
        "install_folder": str(folder),
        "install_folder_source": source,
        "data_dir": where(
            "FLUENTFLOW_DATA_DIR", str(runtime_paths.app_data_root()), str(runtime_paths.default_app_data_root())),
        "model_dir": model_dir,
        "port": _port_setting(port, written.get(PORT_ENV) or None, stated.get(PORT_ENV) or None),
        "changeable": sorted(CHANGEABLE),
    }


def update_environment(changes: dict[str, Any]) -> dict[str, Any]:
    """Save ``data_dir`` and/or ``model_dir`` into ``.env``; a running service
    uses them after a restart.

    An explicit empty string removes the line, which puts the product's default
    back. Anything else is refused before a byte is written: a third name, the
    port, a folder the service could not use, a folder inside the code folder
    (an update replaces that), the two folders inside one another, or one that
    cannot be made.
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

    # Everything that reads the file or judges the folders happens under the
    # write lock: two saves at once must both be judged against the file the
    # other one left, or each could accept a half of a pair that overlaps.
    with _WRITE_LOCK:
        env_file = runtime_paths.project_env_file()
        stated = runtime_paths.read_env_file(env_file)
        written = runtime_paths.read_env_file(env_file, expand=False)
        # A folder chosen by the process environment (a shell export, the
        # launcher's own environment) wins over .env at start, and the relaunched
        # service inherits it again: saving .env would change nothing while the
        # answer promised the new folder after a restart. Say so instead.
        for key in changes:
            name = CHANGEABLE[key]
            if name in os.environ and name not in runtime_paths.FROM_ENV_FILE:
                raise ValueError(
                    f"{key}（{name}）是启动时的环境变量定的，改 .env 重启后仍会用环境变量里的 "
                    f"{os.environ.get(name) or '空值'}。请改启动环境（或去掉这个变量再启动）之后再来改，"
                    "或者用安装脚本换位置。"
                )
        requested: dict[str, str] = {}
        planned: dict[str, tuple[str, Path]] = {}
        for key, raw in changes.items():
            if raw is None:
                raise ValueError(f"{key} 要给一个绝对路径；要去掉这一项、回到默认目录，传空字符串。")
            if not isinstance(raw, str):
                raise ValueError(f"{key} 要是字符串（绝对路径）。")
            text = raw.strip()
            requested[key] = text
            if text:
                planned[key] = (text, _checked_folder(text, key, stated))
        _refuse_overlap(_resulting_locations(requested, planned, stated))

        pending = {CHANGEABLE[key]: text for key, text in requested.items()}
        pending = {name: text for name, text in pending.items() if (written.get(name) or "") != text}
        if not pending:
            return _nothing_to_do()

        made: list[Path] = []
        try:
            for key, (_text, folder) in planned.items():
                if CHANGEABLE[key] in pending:
                    made += _make_folder(folder)
            backup = _backup(env_file)
            try:
                _write_env(env_file, pending)
            except (OSError, ValueError) as exc:
                if backup is not None:
                    backup.unlink(missing_ok=True)
                raise ValueError(f"写 {env_file} 失败（{exc}），原来的文件没动。") from exc
        except BaseException:
            for folder in reversed(made):
                try:
                    folder.rmdir()
                except OSError:
                    break
            raise
        after = runtime_paths.read_env_file(env_file, expand=False)

    defaults = {
        "FLUENTFLOW_DATA_DIR": str(runtime_paths.default_app_data_root()),
        "HF_HOME": str(runtime_paths.default_huggingface_home()),
    }
    changed = {}
    for key, name in CHANGEABLE.items():
        if name not in pending:
            continue
        entry = {"env": name, "from": written.get(name) or None, "to": after.get(name) or None}
        meant = str(planned[key][1]) if key in planned else None
        if meant and meant != entry["to"]:
            entry["to_resolved"] = meant
        changed[key] = entry

    revert = {}
    for key, name in CHANGEABLE.items():
        if name not in pending:
            continue
        old = written.get(name) or None
        if old:
            resolves = stated.get(name) or None
            if resolves and _unsafe_revert(resolves):
                revert[key] = {"argument": None, "says": "旧位置受保护或无法确认，不能直接改回。请保留备份并选择专用子目录。"}
                continue
            note = f"（也就是 {resolves}）" if resolves and resolves != old else ""
            revert[key] = {
                "argument": old,
                "says": f"再调用 update_environment，{key} 传 {old}{note}",
            }
        else:
            revert[key] = {
                "argument": "",
                "says": f"再调用 update_environment，{key} 传空字符串，去掉这一行，回到 {defaults[name]}",
            }

    notes = [
        "已经写进 .env，但这个服务还在用原来的目录：重启 FluentFlow 之后才用新目录。",
    ]
    if "FLUENTFLOW_DATA_DIR" in pending:
        notes.append(
            f"旧目录（{runtime_paths.app_data_root()}）里的任务记录、原片和笔记没有搬：重启后 FluentFlow 只看新目录，"
            "要接着用原来的任务，把旧目录里的文件搬到新目录（这个工具不搬）。"
        )
        waiting = _waiting_tasks()
        if waiting:
            notes.append(
                f"另外还有 {len(waiting)} 个任务在等 agent 判断剪辑（{'、'.join(item['task_id'] for item in waiting)}），"
                "它们留在旧目录，重启后 agent 就找不到它们了：先把这几处判断完再重启。"
            )
        if not after.get("FLUENTFLOW_DATA_DIR"):
            notes.append(f"已经去掉数据目录那一行：重启后数据目录是产品默认的 {defaults['FLUENTFLOW_DATA_DIR']}。")
    if "HF_HOME" in pending:
        notes.append(
            "转录模型不跟着搬：重启后第一次转录会在新目录重新下载（约 1.5 到 3 GB），"
            "或者把旧模型目录里的文件搬过去。"
        )
        hub_cache = (os.environ.get("HF_HUB_CACHE") or "").strip()
        if hub_cache and "HF_HUB_CACHE" not in runtime_paths.PINNED_BY_SERVICE:
            notes.append(
                f"另外设置了 HF_HUB_CACHE（{hub_cache}），转录模型实际放在那里：要让模型跟着 HF_HOME 走，"
                "还要去掉这一项（这个工具不碰它）。"
            )
    if backup is not None:
        notes.append(f"改动之前的 .env 备份在 {backup}：里面有访问令牌，和 .env 一样留在这台电脑上。")

    return {
        "ok": True,
        "env_file": str(env_file),
        "backup": None if backup is None else str(backup),
        "changed": changed,
        "restart_required": True,
        "in_effect_now": {
            key: (str(runtime_paths.app_data_root()) if key == "data_dir" else str(runtime_paths.huggingface_home()))
            for key in CHANGEABLE if CHANGEABLE[key] in pending
        },
        "after_restart": {
            key: (str(planned[key][1]) if key in planned else defaults[name])
            for key, name in CHANGEABLE.items() if name in pending
        },
        "how_to_revert": revert,
        "notes": notes,
    }


def _nothing_to_do() -> dict[str, Any]:
    return {
        "ok": True,
        "env_file": str(runtime_paths.project_env_file()),
        "changed": {},
        "restart_required": False,
        "notes": [".env 里已经是这些值，什么都没有写。"],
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


def _waiting_tasks() -> list[dict[str, Any]]:
    """Tasks waiting for the user's agent to judge their cut: not busy, but an
    agent finds them through an address that names the task in this data
    folder, so a moved data folder hides them."""
    waiting = []
    for job in list_job_states():
        if task_activity.activity(job).waiting_for_agent:
            waiting.append({"task_id": job.get("task_id")})
    return waiting


def _inside(folder: Path, root: Path) -> bool:
    """``folder`` is ``root`` or under it; compared without case, since the
    Mac and Windows disks usually ignore it (a refusal is the safe side)."""
    target = str(folder).lower()
    base = str(root).lower()
    return target == base or target.startswith(base.rstrip(os.sep) + os.sep)


def _location(text: str, stated: dict[str, str]) -> Path | None:
    """The folder a ``.env`` value means, or None when it names none the
    service could use (an unresolved ``$``, or a relative path)."""
    meant = runtime_paths.expand_env_value(text, stated)
    if "$" in meant:
        return None
    path = Path(meant).expanduser()
    if not path.is_absolute():
        return None
    return path.resolve()


def _protected_root(folder: Path) -> bool:
    """Reject shared roots themselves, not dedicated folders beneath them."""
    if folder.parent == folder or os.path.ismount(folder):
        return True
    home = Path.home().resolve()
    roots = [home, home.parent]
    if os.name == "nt":
        for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA"):
            if value := os.environ.get(name):
                roots.append(Path(value))
        roots.append(home / "AppData")
    else:
        roots.extend(Path(name) for name in (
            "/System", "/Library", "/Applications", "/Users", "/Volumes", "/home",
            "/bin", "/sbin", "/etc", "/usr", "/usr/local", "/opt", "/var", "/tmp", "/root",
        ))
        roots.extend([home / "Library", home / "Library" / "Application Support"])
    return any(str(folder).casefold() == str(root.resolve()).casefold() for root in roots)


def _unsafe_revert(value: str) -> bool:
    try:
        folder = Path(value).expanduser()
        return folder.is_absolute() and _protected_root(folder.resolve())
    except (RuntimeError, OSError, ValueError):
        # An unreadable old location must not turn a successful save into a failure.
        return True


def _checked_folder(text: str, key: str, stated: dict[str, str]) -> Path:
    """The folder a setting's value means, or a refusal; nothing is made here."""
    folder = _location(text, stated)
    if folder is None:
        meant = runtime_paths.expand_env_value(text, stated)
        if "$" in meant:
            raise ValueError(
                f"{key}（{text}）里有这个服务读不出来的 $ 引用：只能用 ${{NAME}} 这样进程里有的名字，"
                "或者直接写完整路径。"
            )
        raise ValueError(f"{key} 要给绝对路径（可以以 ~/ 开头），{text} 不是。")
    if _protected_root(folder):
        raise ValueError(f"{key} 不能直接使用磁盘根目录、用户主目录或系统公共目录（{folder}）。"
                         "请在可写位置下选一个专用子目录。")
    code = Path(runtime_paths.PROJECT_ROOT).resolve()
    if _inside(folder, code):
        raise ValueError(
            f"{key} 不能放在代码目录里面（{folder}）：更新和卸载会换掉那个目录，里面的东西会跟着丢。"
            f"（安装目录下代码以外的文件夹可以用，比如一个文件夹安装里的 data、models。）"
        )
    if folder.exists() and not folder.is_dir():
        raise ValueError(f"{key}（{folder}）是一个文件，不是文件夹。")
    return folder


def _default_folder(key: str) -> Path:
    default = (
        runtime_paths.default_app_data_root() if key == "data_dir"
        else runtime_paths.default_huggingface_home()
    )
    return Path(default).expanduser().resolve()


def _current_folder(key: str) -> Path:
    current = runtime_paths.app_data_root() if key == "data_dir" else runtime_paths.huggingface_home()
    return Path(current).expanduser().resolve()


def _resulting_locations(
    requested: dict[str, str], planned: dict[str, tuple[str, Path]], stated: dict[str, str],
) -> dict[str, set[Path]]:
    """Every folder each of the two names means after this save: the new one,
    the default when its line is removed, what ``.env`` already says for a name
    this save leaves alone, and the one in effect now.

    All of them are judged together, inside the write lock: two saves at once
    (one moving the data folder, one the models, both into the same place) must
    not each pass on its own and leave the pair overlapping.
    """
    locations: dict[str, set[Path]] = {}
    for key, name in CHANGEABLE.items():
        found: set[Path] = set()
        if key in planned:
            found.add(planned[key][1])
        elif key in requested:
            found.add(_default_folder(key))
        else:
            in_file = stated.get(name)
            existing = _location(in_file, stated) if in_file else None
            if existing is not None:
                found.add(existing)
        found.add(_current_folder(key))
        locations[key] = found
    return locations


def _refuse_overlap(locations: dict[str, set[Path]]) -> None:
    """The data folder and the model folder may not end up as one folder, or
    one inside the other: the data folder is offered for removal as a whole,
    and the Windows uninstaller removes the model folder by itself."""
    for data in sorted(locations["data_dir"]):
        for models in sorted(locations["model_dir"]):
            if _inside(data, models) or _inside(models, data):
                raise ValueError(
                    f"数据目录（{data}）和模型目录（{models}）不能是同一个目录，也不能一个在另一个里面："
                    "删掉整个数据目录时会把另一边一起删掉。换一个。"
                )


def _make_folder(folder: Path) -> list[Path]:
    """Make ``folder`` and say which folders this call made, deepest last.

    Made only once every check has passed, so a refused save leaves no empty
    folder behind.
    """
    if not folder.exists():
        missing = []
        probe = folder
        while not probe.exists() and probe != probe.parent:
            missing.append(probe)
            probe = probe.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"建不了 {folder}：{exc}。换一个能建的目录。") from exc
        made = list(reversed(missing))
    else:
        made = []
    try:
        handle, probe_file = tempfile.mkstemp(prefix=".fluentflow-write-check-", dir=str(folder))
        os.close(handle)
        os.unlink(probe_file)
    except OSError as exc:
        for created in reversed(made):
            try:
                created.rmdir()
            except OSError:
                break
        raise ValueError(f"{folder} 不能写入：{exc}。换一个能写的目录。") from exc
    return made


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
        # A copy that stopped half-way is not a copy of anything: leaving it
        # would look like a backup that could be trusted.
        target.unlink(missing_ok=True)
        raise ValueError(f"备份 {env_file} 失败（{exc}），没有改动任何东西。") from exc
    return target


def _with_changes(text: str, values: dict[str, str]) -> str:
    """Keep untouched entries byte for byte, replacing only the last assignment
    of each changed key and removing its earlier duplicates."""
    entries = list(runtime_paths.env_entries(text, writing=True))
    last = {key: i for i, (key, _, _) in enumerate(entries) if key in values}
    kept = []
    for i, (key, _, source) in enumerate(entries):
        if key not in values:
            kept.append(source)
        elif i == last[key] and values[key]:
            ending = source[len(source.rstrip("\r\n")):]
            kept.append(runtime_paths.env_line(key, values[key]) + ending)
    body = "".join(kept)
    added = [runtime_paths.env_line(k, v) for k, v in values.items() if v and k not in last]
    if added:
        newline = "\r\n" if "\r\n" in text else ("\r" if "\r" in text else "\n")
        if body and not body.endswith(("\n", "\r")):
            body += newline
        body += newline.join(added)
        if not text or text.endswith(("\n", "\r")):
            body += newline
    return body


def _write_env(env_file: Path, values: dict[str, str]) -> None:
    """Replace ``.env`` with this one change, whole or not at all."""
    try:
        raw = env_file.read_bytes() if env_file.is_file() else b""
    except OSError as exc:
        raise ValueError(f"读不了 {env_file}：{exc}，没有改动任何东西。") from exc
    has_bom = raw.startswith(codecs.BOM_UTF8)
    text = raw.decode("utf-8-sig") if raw else ""
    content = _with_changes(text, values)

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
