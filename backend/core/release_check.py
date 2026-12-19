"""Whether a newer FluentFlow Local release exists, for the page to say so.

A friend updated twice by hand and never heard from the product that a new
version was out (2026-11). The latest version is read at most once a day, in
the background, from npmmirror (reachable in China) and else from GitHub's
releases/latest redirect; the call itself never waits on the network.
Nothing about the user is sent. Updating is the install command run again
(install.ps1 / install.sh update an existing install in place); a git checkout
is updated with ``git pull`` and the setup script instead.

What a check that could not reach either host does (2026-11-26): the attempt
time is not counted as the day's check, so the next launch tries again; a
failing network therefore no longer hides a new version for 24 hours. Repeated
attempts while offline are at most one every few minutes.

``FLUENTFLOW_RELEASE_CHECK=0`` turns the check off for a user who does not want
the product to contact anything on its own.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from backend.core.local_config import PROJECT_ROOT
from backend.core.versioning import get_app_version

REFRESH_SECONDS = 24 * 3600
# A check that failed (offline, both hosts unreachable) is tried again this soon
# rather than being taken as the day's answer.
RETRY_SECONDS = 15 * 60
TIMEOUT = httpx.Timeout(5.0, connect=4.0)
NPM_URL = "https://registry.npmmirror.com/fluentflow-local/latest"
GITHUB_URL = "https://github.com/Userneima/fluentflow-local/releases/latest"

_lock = threading.Lock()
_state: dict[str, Any] = {"latest": None, "checked_at": 0.0, "failed": False}


def _parse(version: str) -> tuple[int, ...] | None:
    match = re.match(r"^v?(\d+(?:\.\d+)*)$", (version or "").strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def is_newer(latest: str | None, current: str | None) -> bool:
    newer, mine = _parse(latest or ""), _parse(current or "")
    return bool(newer and mine and newer > mine)


def enabled() -> bool:
    """Whether the product may look for a new release on its own."""
    value = (os.environ.get("FLUENTFLOW_RELEASE_CHECK") or "").strip().lower()
    return value not in ("0", "false", "no", "off")


def is_git_checkout() -> bool:
    """A developer's checkout: updated with git, not with the install command."""
    return (Path(PROJECT_ROOT) / ".git").exists()


def install_location() -> tuple[Path, str]:
    """The folder the user installed into.

    A Windows one-folder install keeps the code in ``<folder>\\app`` with the
    installer's marker beside it; every other install is the code folder itself.
    The update command has to name this folder: given the code folder of a
    one-folder install, the installer takes it for the older layout and skips
    the checks that layout needs (2026-11-27).
    """
    root = Path(PROJECT_ROOT)
    if (root.parent / ".fluentflow-home").exists():
        return root.parent, ".fluentflow-home"
    return root, "project_root"


def install_folder() -> Path:
    return install_location()[0]


def shell_literal(value: str) -> str:
    """One shell word, single-quoted: nothing inside it is expanded or run.

    A folder is the user's, and it can hold ``$()``, a backtick or a quote: in
    double quotes the copied command would run part of it (2026-11-27).
    """
    return "'" + str(value).replace("'", "'\\''") + "'"


def powershell_literal(value: str) -> str:
    """One PowerShell literal string, single-quoted, ``'`` written twice."""
    return "'" + str(value).replace("'", "''") + "'"


def update_command(*, port: int = 8000) -> str | None:
    """The command that updates this copy, written out with its folder.

    The install command run without a folder installs into the default place;
    on a machine where the install lives in a folder the user chose, that made
    a second copy beside the first (2026-11-26). The page and agents get the
    command with this install's folder in it, quoted so the folder is taken as
    it is however it is named.
    """
    folder = str(install_folder())
    if is_git_checkout():
        if os.name == "nt":
            return ('cd {0}; git pull; powershell -NoProfile -ExecutionPolicy Bypass '
                    '-File ".\\launchers\\windows\\setup-local.ps1"').format(powershell_literal(folder))
        return 'cd {0} && git pull && bash launchers/macos/setup-local.sh'.format(shell_literal(folder))
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Invalid service port")
    if os.name == "nt":
        return _windows_update(folder, port, Path(PROJECT_ROOT) != install_folder())
    # Only a failed download falls back. Never run a second installer when
    # setup itself failed. The bundled script already selects npmmirror.
    command = (
        'if script=$(curl -fsSL --max-time 20 https://raw.githubusercontent.com/Userneima/fluentflow-local/main/install.sh) '
        '&& [ -n "$script" ]; then exec bash -c "$script"; '
        'else exec bash "$FLUENTFLOW_INSTALL_DIR/install.sh"; fi'
    )
    return f"FLUENTFLOW_LOCAL_PORT={port} FLUENTFLOW_INSTALL_DIR={shell_literal(folder)} bash -c {shell_literal(command)}"


def _windows_update(folder: str, port: int, one_folder: bool) -> str:
    bundled = "app/install.ps1" if one_folder else "install.ps1"
    command = (
        "try { $s = Invoke-RestMethod -UseBasicParsing -TimeoutSec 20 -ErrorAction Stop "
        "https://raw.githubusercontent.com/Userneima/fluentflow-local/main/install.ps1 } catch { $s = $null }; "
        "if (-not $s) { $s = Get-Content -Raw -Encoding UTF8 -ErrorAction Stop "
        f"-LiteralPath (Join-Path $env:FLUENTFLOW_INSTALL_DIR {bundled}) }}; Invoke-Expression $s"
    )
    return (f"$env:FLUENTFLOW_INSTALL_DIR = {powershell_literal(folder)}; $env:FLUENTFLOW_LOCAL_PORT = '{port}'; "
            f"powershell -NoProfile -ExecutionPolicy Bypass -Command {powershell_literal(command)}")


def _fetch_latest() -> str | None:
    """The newer of npmmirror's and GitHub's answers: the mirror can lag (a
    release published while npm publishing was off), GitHub can be unreachable."""
    from backend.core import fake_model

    if fake_model.enabled():
        return None
    found: list[str] = []
    try:
        response = httpx.get(NPM_URL, timeout=TIMEOUT)
        if response.status_code == 200:
            version = str(response.json().get("version") or "")
            if _parse(version):
                found.append(version)
    except (httpx.HTTPError, ValueError):
        pass
    try:
        response = httpx.get(GITHUB_URL, timeout=TIMEOUT, follow_redirects=False)
        tag = response.headers.get("location", "").rsplit("/tag/", 1)[-1]
        if _parse(tag):
            found.append(tag.lstrip("v"))
    except httpx.HTTPError:
        pass
    return max(found, key=lambda version: _parse(version)) if found else None


def _refresh() -> None:
    latest = _fetch_latest()
    with _lock:
        if latest:
            _state["latest"] = latest
            _state["failed"] = False
        else:
            _state["failed"] = True


def status(*, port: int = 8000, now: float | None = None) -> dict[str, Any]:
    """The running version, the newest one known, whether to offer it, and how
    this copy is updated.

    ``reason`` says why ``latest`` is unknown, so an agent can tell "FluentFlow
    knows there is no newer version" from "it could not find out": ``off``
    (checking turned off), ``test_run`` (a test run with the fake model fetches
    nothing), ``checking`` (the first read has not come back), ``unreachable``
    (the last attempt reached neither host); None once it is known."""
    from backend.core import fake_model

    moment = time.time() if now is None else now
    checking = enabled()
    with _lock:
        latest = _state["latest"]
        failed = _state["failed"]
        wait = RETRY_SECONDS if failed else REFRESH_SECONDS
        stale = checking and moment - _state["checked_at"] >= wait
        if stale:
            _state["checked_at"] = moment
    if stale:
        threading.Thread(target=_refresh, name="release-check", daemon=True).start()
    current = get_app_version()
    reason = None
    if latest is None:
        reason = (
            "off" if not checking
            else "test_run" if fake_model.enabled()
            else "unreachable" if failed
            else "checking"
        )
    return {
        "current": current,
        "latest": latest,
        "update_available": is_newer(latest, current),
        "update_command": update_command(port=port),
        "checkout": "git" if is_git_checkout() else "release",
        "enabled": checking,
        "reason": reason,
    }


__all__ = ["is_newer", "status", "update_command", "is_git_checkout", "enabled", "install_folder", "install_location",
           "shell_literal", "powershell_literal"]
