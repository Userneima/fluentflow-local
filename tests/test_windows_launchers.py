"""Static checks on the Windows launchers, which CI cannot run.

From the requirement (2026-10-14):

- A .ps1 with any non-ASCII text (the Chinese messages) starts with a UTF-8 BOM:
  Windows PowerShell 5.1 reads a file without one in the ANSI code page, which
  garbles the text and can break the script's quoting.
- The launcher does not run uvicorn under ErrorActionPreference=Stop: PowerShell
  5.1 turns the first stderr line of a piped native command into a terminating
  error, and uvicorn logs to stderr.
- The uninstaller recognises a running local service by the fields /health has.
- The launcher re-reads PATH from the registry before its startup check (2026-11-21):
  the installer starts it right after winget may have installed FFmpeg, and the
  PATH it inherits predates that, so the check failed on every fresh machine.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "launchers" / "windows"


def test_a_powershell_script_with_non_ascii_text_carries_a_bom():
    for script in ROOT.glob("*.ps1"):
        raw = script.read_bytes()
        if any(byte > 127 for byte in raw.removeprefix(b"\xef\xbb\xbf")):
            assert raw.startswith(b"\xef\xbb\xbf"), f"{script.name} has non-ASCII text but no UTF-8 BOM"


def test_the_service_runs_in_the_background_not_in_the_launcher_window():
    """A friend's agent started the service in a temporary window; the window
    was reclaimed and the service with it (2026-11). The launcher and the
    installer start it through Windows' process service and return."""
    launcher = (ROOT / "FluentFlowLocal.ps1").read_text(encoding="utf-8-sig")
    helper = (ROOT / "fluentflow-env.ps1").read_text(encoding="utf-8-sig")
    installer = (ROOT.parents[1] / "install.ps1").read_text(encoding="utf-8")
    assert "Start-FluentFlowService" in launcher and "-m uvicorn" not in launcher
    assert "Start-FluentFlowService" in installer and "-m uvicorn" not in installer
    assert "Win32_Process -MethodName Create" in helper
    assert (ROOT / "stop-local.ps1").is_file()
    assert "stop-local.ps1" in (ROOT / "install-local-to-desktop.ps1").read_text(encoding="utf-8-sig")


def test_the_launcher_rereads_path_before_the_startup_check():
    text = (ROOT / "FluentFlowLocal.ps1").read_text(encoding="utf-8-sig")
    check = text.index("check_local_readiness.py")
    before = text[:check]
    assert 'GetEnvironmentVariable("Path", "Machine")' in before
    assert 'GetEnvironmentVariable("Path", "User")' in before
    # What the user's session had stays first: an FFmpeg chosen there wins.
    block = before[before.rindex("$env:Path = @("):]
    assert block.index("$env:Path,") < block.index('GetEnvironmentVariable("Path", "Machine")')


def test_setup_downloads_ffmpeg_from_the_mirror_before_trying_winget():
    # 2026-11-21: winget fetches FFmpeg from GitHub, which can stall for many
    # minutes in China; the mirror comes first and lands in the data folder's
    # bin, which the service puts first on PATH.
    text = (ROOT / "setup-local.ps1").read_text(encoding="utf-8-sig")
    assert "registry.npmmirror.com/-/binary/ffmpeg-static/" in text
    assert text.index("Install-FfmpegFromMirror\n") < text.index('"Gyan.FFmpeg"')
    assert 'Join-Path $FfmpegDataDir "bin"' in text
    # Checked against pinned hashes before anything is run or moved into bin.
    start = text.index("function Install-FfmpegFromMirror")
    install = text[start : text.index("if (-not (Test-Ffmpeg))", start)]
    assert install.index("Get-FileHash") < install.index("Move-Item")
    assert "-version" not in install


def test_the_uninstaller_reads_the_fields_health_has():
    text = (ROOT / "uninstall-local.ps1").read_text(encoding="utf-8-sig")
    assert "$Health.runtime.execution" in text or "$Health.edition" in text
    # Busy tasks are counted from each task's activity (Get-FluentFlowBusyCount).
    assert "Get-FluentFlowBusyCount" in text


def test_busy_tasks_are_counted_from_each_tasks_activity():
    """A task reads "completed" once its transcript is stored while its cut and
    note still run; the update and the stop icon must see that work."""
    helper = (ROOT / "fluentflow-env.ps1").read_text(encoding="utf-8-sig")
    installer = (ROOT.parents[1] / "install.ps1").read_text(encoding="utf-8")
    for text in (helper, installer):
        assert "activity.busy" in text and "local-single-user" in text
    assert "Get-FluentFlowBusyCount" in (ROOT / "stop-local.ps1").read_text(encoding="utf-8-sig")
    assert "count_active_jobs.py" in (ROOT.parents[1] / "install.sh").read_text(encoding="utf-8")


def test_the_service_starts_in_python_utf8_mode():
    """Owner's Windows machine, 2026-10-16: without UTF-8 mode every text read
    that names no encoding used GBK, and ffmpeg's or yt-dlp's UTF-8 output with
    a Chinese name in it stopped the read waiting for it. The background
    service gets a fresh environment from Windows, so its command sets it."""
    helper = (ROOT / "fluentflow-env.ps1").read_text(encoding="utf-8-sig")
    command = helper[helper.index("function Start-FluentFlowService"):]
    line = next(text for text in command.splitlines() if "$Command =" in text)
    assert line.index("set PYTHONUTF8=1") < line.index("$Runner")
    launcher = (ROOT / "FluentFlowLocal.ps1").read_text(encoding="utf-8-sig")
    assert '$env:PYTHONUTF8 = "1"' in launcher[: launcher.index("check_local_readiness.py")]


# Windows PowerShell on Windows; PowerShell 7 elsewhere (`brew install powershell`
# on a Mac, scripts/check_powershell.sh), whose parser reads the same language.
_POWERSHELL = shutil.which("powershell") if sys.platform == "win32" else shutil.which("pwsh")


@pytest.mark.skipif(_POWERSHELL is None, reason="needs PowerShell to parse the scripts")
def test_every_powershell_script_parses():
    """CI cannot run these scripts. On a machine that can, PowerShell's own
    parser catches what reading them does not, such as a quote that ends a
    string early."""
    # Include new scripts before staging, just like check:changed. Keep ignored installs out.
    repo = ROOT.parents[1]
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", ":(icase)*.ps1"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    scripts = [repo / name for name in listed.stdout.split("\0") if name]
    assert repo / "install.ps1" in scripts and len(scripts) > 1, scripts
    check = (
        "$errors = $null; "
        "[System.Management.Automation.Language.Parser]::ParseFile($env:FFPARSE_SCRIPT, [ref]$null, [ref]$errors) | Out-Null; "
        "$errors | ForEach-Object { 'line ' + $_.Extent.StartLineNumber + ': ' + $_.Message }"
    )
    for script in scripts:
        done = subprocess.run(
            [_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", check],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            env={**os.environ, "FFPARSE_SCRIPT": str(script)},
        )
        assert done.returncode == 0 and not done.stdout.strip(), f"{script.name}: {done.stdout or done.stderr}"


def test_the_background_service_gets_the_window_environment_without_a_command_line_secret():
    """Keys on a command line show in any process listing; the window's
    environment goes over in a temp file the service reads and deletes."""
    helper = (ROOT / "fluentflow-env.ps1").read_text(encoding="utf-8-sig")
    command = helper[helper.index("function Start-FluentFlowService"):helper.index("function Test-FluentFlowHealthy")]
    assert "Get-ChildItem Env:" in command and "--env-file" in command
    assert "set `\"$($_.Name)" not in command


def test_every_busy_count_asks_the_light_list_capped_for_an_old_service():
    """The light list ignores limit; a service from before it sends the full
    list, which limit keeps to the newest tasks instead of every result."""
    texts = [(ROOT / "fluentflow-env.ps1").read_text(encoding="utf-8-sig"),
             (ROOT.parents[1] / "install.ps1").read_text(encoding="utf-8"),
             (ROOT.parents[1] / "launchers" / "macos" / "count_active_jobs.py").read_text(encoding="utf-8")]
    for text in texts:
        assert "view=activity&limit=100" in text


def test_the_launcher_asks_before_restarting_when_it_cannot_tell():
    """A busy service can answer slower than the wait; that is not an idle
    one, so the launcher asks, as the update and the stop icon do (-1)."""
    text = (ROOT / "FluentFlowLocal.ps1").read_text(encoding="utf-8-sig")
    assert "Get-RunningJobCount" not in text
    assert "$running = Get-FluentFlowBusyCount $Port" in text
    assert "if ($running -ne 0)" in text
