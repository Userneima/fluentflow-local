"""The sandboxed macOS install check must never touch another FluentFlow, the
caller's checkout or a run beside it (decision 7.22, review of 2026-12-08).

These run the check's own helpers (``scripts/check_mac_install_lib.sh``) and
the script's argument checks; none of them installs anything.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts" / "check_mac_install_lib.sh"
SCRIPT = ROOT / "scripts" / "check_mac_install.sh"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a macOS developer script, run by bash")


def _bash(body: str, *args: str, env: dict | None = None, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'source "{LIB}"; {body}', "-", *args], capture_output=True, text=True,
                          cwd=cwd, env={**os.environ, **(env or {})}, timeout=300)


@pytest.mark.parametrize("given", ["8000", "08000", "008000", "80", "70000", "8019x", "", "-1"])
def test_the_owners_port_and_non_ports_are_refused(given):
    assert _bash('ff_check_port "$1"', given).returncode != 0


def test_a_port_is_read_as_a_number():
    assert _bash('ff_check_port "$1"', "08019").stdout.strip() == "8019"


def test_two_runs_cannot_claim_the_same_port(tmp_path):
    first = _bash('ff_claim_port "$1" "$2"', "28123", str(tmp_path))
    assert first.returncode == 0
    # The lock names the shell that took it; that shell has ended, so make it
    # look held by a running process (this test's).
    (Path(first.stdout.strip()) / "pid").write_text(str(os.getpid()))
    assert _bash('ff_claim_port "$1" "$2"', "28123", str(tmp_path)).returncode != 0


def test_a_port_something_listens_on_is_not_claimed(tmp_path):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert _bash('ff_claim_port "$1" "$2"', str(port), str(tmp_path)).returncode != 0


def test_a_picked_port_is_free_and_not_8000(tmp_path):
    result = _bash('ff_pick_port "$1"', str(tmp_path))
    port, lock = result.stdout.split()
    assert 20000 <= int(port) <= 29999 and Path(lock, "pid").exists()


def test_a_service_is_trusted_only_by_the_folder_it_runs_from():
    """A FluentFlow on the port that runs from somewhere else is not this run's."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-c", (
        "import http.server, json\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        body = json.dumps({'app_version': '0.12.0', 'install': {'code_dir': '/elsewhere/fluentflow-local'}}).encode()\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(body)\n"
        "    def log_message(self, *a): pass\n"
        f"http.server.HTTPServer(('127.0.0.1', {port}), H).serve_forever()\n")])
    try:
        for _ in range(50):
            answer = _bash('ff_service_code_dir "$1"', str(port)).stdout.strip()
            if answer:
                break
            subprocess.run(["sleep", "0.1"])
        assert answer == "/elsewhere/fluentflow-local"
    finally:
        server.terminate()
        server.wait(10)


def test_processes_are_found_under_a_folder_with_brackets(tmp_path):
    folder = tmp_path / "sandbox (1)[a]"
    folder.mkdir()
    waiter = folder / "wait.sh"
    waiter.write_text("sleep 30\n")
    process = subprocess.Popen(["/bin/bash", str(waiter)])
    try:
        found = _bash('ff_pids_under "$1"', str(folder)).stdout.split()
        assert str(process.pid) in found
    finally:
        process.terminate()
        process.wait(10)


def test_the_default_first_release_is_the_tag_before_a_tagged_release():
    tags = subprocess.run(["git", "tag", "--sort=-v:refname"], capture_output=True, text=True, cwd=ROOT).stdout.split()
    if len(tags) < 2:
        pytest.skip("needs two release tags")
    commit = subprocess.run(["git", "rev-parse", f"{tags[0]}^{{commit}}"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    assert _bash('ff_default_from "$1" "$2"', str(ROOT), commit).stdout.strip() == tags[1]


@pytest.mark.parametrize("args", [["--port", "08000"], ["--port", "8000"], ["--from", "HEAD", "--to", "HEAD"]])
def test_the_script_stops_before_doing_anything(args, tmp_path):
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    result = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, cwd=ROOT, env=env, timeout=60)
    assert result.returncode == 64, result.stdout + result.stderr
    assert not list(tmp_path.glob("fluentflow-install-check.*"))


@pytest.mark.skipif(not (ROOT / "node_modules").exists() and not shutil.which("node"), reason="needs node and node_modules")
def test_the_page_is_built_from_the_commit_without_the_callers_settings_or_changes(tmp_path):
    """Building writes nothing into the calling checkout, takes no uncommitted
    page change and no FLUENTFLOW_API_BASE from the caller's shell."""
    copy = tmp_path / "caller"
    subprocess.run(["git", "worktree", "add", "--detach", "--quiet", str(copy), "HEAD"], cwd=ROOT, check=True)
    try:
        page = copy / "frontend" / "src" / "local-app.jsx"
        page.write_text(page.read_text() + "\nconsole.log('UNCOMMITTED-MARKER');\n")
        before = subprocess.run(["git", "status", "--porcelain", "--ignored"], capture_output=True, text=True, cwd=copy).stdout
        out = tmp_path / "ui"
        result = _bash('ff_build_ui "$1" HEAD "$2" "$3"', str(copy), str(tmp_path / "work"), str(out),
                       env={"FLUENTFLOW_API_BASE": "http://leaked.example:1"}, cwd=copy)
        assert result.returncode == 0, result.stderr
        built = "".join(p.read_text(errors="ignore") for p in out.rglob("*.js"))
        assert (out / "local.html").exists()
        assert "UNCOMMITTED-MARKER" not in built and "leaked.example" not in built
        after = subprocess.run(["git", "status", "--porcelain", "--ignored"], capture_output=True, text=True, cwd=copy).stdout
        assert after == before
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(copy)], cwd=ROOT)


def test_a_failed_step_keeps_the_sandbox_and_its_logs(tmp_path):
    """A step that fails leaves the logs to read and says where they are
    (here the page build fails: no node on PATH)."""
    tags = subprocess.run(["git", "tag", "--sort=-v:refname"], capture_output=True, text=True, cwd=ROOT).stdout.split()
    if not tags:
        pytest.skip("needs a release tag")
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)}
    result = subprocess.run(["bash", str(SCRIPT), "--from", tags[0]], capture_output=True, text=True,
                            cwd=ROOT, env=env, timeout=120)
    assert result.returncode != 0
    sandboxes = list(tmp_path.glob("fluentflow-install-check.*"))
    assert len(sandboxes) == 1 and (sandboxes[0] / "logs" / "ui.log").exists()
    assert str(sandboxes[0]) in result.stdout + result.stderr
    assert not list((tmp_path / "fluentflow-install-check-ports").glob("*.lock"))
