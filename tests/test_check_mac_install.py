"""The sandboxed macOS install check must never touch another FluentFlow, the
caller's checkout or a run beside it (decision 7.22, review of 2026-12-08).

These run the check's own helpers (``scripts/check_mac_install_lib.sh``) and
the script's argument checks; none of them installs anything.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.node_modules_watch import changed_since, main_node_modules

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


def _hold_port(port: int, root: Path) -> subprocess.Popen:
    """A check that has claimed <port> and is still running."""
    holder = subprocess.Popen(["bash", "-c", f'source "{LIB}"; ff_claim_port "$1" "$2" && echo got && read -r -t 30 _',
                               "-", str(port), str(root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "got"
    return holder


def test_a_port_held_by_a_running_check_is_not_taken(tmp_path):
    holder = _hold_port(28123, tmp_path)
    try:
        assert _bash('ff_claim_port "$1" "$2"', "28123", str(tmp_path)).returncode != 0
    finally:
        holder.stdin.close()
        holder.wait(10)
    # The holder has ended; its lock went with it.
    assert _bash('ff_claim_port "$1" "$2"', "28123", str(tmp_path)).returncode == 0


def test_a_claim_still_being_made_is_not_taken_over(tmp_path):
    """The moment after a check made its lock and before it wrote who holds
    it: another check must not decide the lock is abandoned."""
    (tmp_path / "28124.lock").mkdir()
    assert _bash('ff_claim_port "$1" "$2"', "28124", str(tmp_path)).returncode != 0


def test_checks_started_together_get_a_port_once(tmp_path):
    racers = [subprocess.Popen(["bash", "-c", f'source "{LIB}"; ff_claim_port 28125 "$1" && echo got; read -r -t 5 _',
                                "-", str(tmp_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
              for _ in range(12)]
    try:
        # Everyone has tried once the first one to answer has; give the rest a moment.
        subprocess.run(["sleep", "2"])
    finally:
        for racer in racers:
            racer.stdin.close()
            # Python 3.10's communicate() flushes stdin while it is still set,
            # and a closed one raises (CI runs 3.10).
            racer.stdin = None
        outputs = [racer.communicate(timeout=20)[0] for racer in racers]
    assert sum(out.strip() == "got" for out in outputs) == 1, outputs


def test_a_port_something_listens_on_is_not_claimed(tmp_path):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert _bash('ff_claim_port "$1" "$2"', str(port), str(tmp_path)).returncode != 0


def test_a_picked_port_is_free_and_not_8000(tmp_path):
    result = _bash('ff_pick_port "$1" && echo "$PORT" && '
                   'bash -c "source \\"$0\\"; ff_claim_port $PORT \\"$1\\"" "$2" "$1"; echo "other=$?"',
                   str(tmp_path), str(LIB))
    port = int(result.stdout.split()[0])
    assert 20000 <= port <= 29999
    # Another check cannot claim it while this one holds it.
    assert "other=1" in result.stdout, result.stdout + result.stderr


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


_LISTENER = (
    "import os, socket, sys\n"
    "family = socket.AF_INET6 if ':' in sys.argv[1] else socket.AF_INET\n"
    "s = socket.socket(family); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
    "s.bind((sys.argv[1], int(sys.argv[2]))); s.listen(); print('up', flush=True); sys.stdin.read()\n")


def _listen(host: str, port: int, cwd: Path) -> subprocess.Popen:
    process = subprocess.Popen([sys.executable, "-c", _LISTENER, host, str(port)], cwd=cwd,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "up"
    return process


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_only_the_service_running_from_the_install_is_picked_on_its_port(tmp_path):
    """Another program listening on the same port (here on ::1 beside the
    service's 127.0.0.1) is never among the ones to stop."""
    ours, theirs = tmp_path / "fluentflow-local", tmp_path / "other"
    ours.mkdir()
    theirs.mkdir()
    port = _free_port()
    service = _listen("127.0.0.1", port, ours)
    other = _listen("::1", port, theirs)
    try:
        picked = _bash('ff_port_service_pids "$1" "$2"', str(port), str(ours)).stdout.split()
        assert picked == [str(service.pid)]
    finally:
        for process in (service, other):
            process.stdin.close()
            process.wait(10)


def test_the_check_stops_only_what_it_recorded_starting(tmp_path):
    """A program that only names the sandbox on its command line (here it
    reads the sandbox's log) is left running; the recorded service is stopped."""
    sandbox = tmp_path / "fluentflow-install-check.x"
    code = sandbox / "home" / "fluentflow-local"
    code.mkdir(parents=True)
    (sandbox / "logs").mkdir()
    (sandbox / "logs" / "install.log").write_text("")
    service = _listen("127.0.0.1", _free_port(), code)
    reader = subprocess.Popen(["tail", "-f", str(sandbox / "logs" / "install.log")], cwd=tmp_path)
    recorded = sandbox / "service.pids"
    recorded.write_text(f"{service.pid}\n")
    try:
        _bash('ff_stop_recorded "$1" "$2"', str(recorded), str(code))
        assert service.wait(10) is not None
        assert reader.poll() is None
    finally:
        reader.terminate()
        reader.wait(10)
        if service.poll() is None:
            service.kill()


def test_a_recorded_number_now_used_by_another_program_is_left_alone(tmp_path):
    """A recorded service that has ended may have its number reused by
    something else; that something runs from elsewhere and is not stopped."""
    code = tmp_path / "fluentflow-local"
    code.mkdir()
    stranger = subprocess.Popen(["sleep", "30"], cwd=tmp_path)
    recorded = tmp_path / "service.pids"
    recorded.write_text(f"{stranger.pid}\n")
    try:
        _bash('ff_stop_recorded "$1" "$2"', str(recorded), str(code))
        assert stranger.poll() is None
    finally:
        stranger.terminate()
        stranger.wait(10)


@pytest.mark.parametrize("script", ["install.sh", "launchers/macos/uninstall-local.sh"])
def test_the_installer_and_uninstaller_stop_only_their_own_service(script):
    """They stop what listens on the port only after ff_port_service_pids
    picked it as running from this install."""
    text = (ROOT / script).read_text()
    assert 'pids="$(lsof' not in text
    assert "ff_port_service_pids" in text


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
        modules = main_node_modules()
        marker = tmp_path / "before-build"
        marker.write_text("")
        out = tmp_path / "ui"
        result = _bash('ff_build_ui "$1" HEAD "$2" "$3"', str(copy), str(tmp_path / "work"), str(out),
                       env={"FLUENTFLOW_API_BASE": "http://leaked.example:1"}, cwd=copy)
        assert result.returncode == 0, result.stderr
        built = "".join(p.read_text(errors="ignore") for p in out.rglob("*.js"))
        assert (out / "local.html").exists()
        assert "UNCOMMITTED-MARKER" not in built and "leaked.example" not in built
        after = subprocess.run(["git", "status", "--porcelain", "--ignored"], capture_output=True, text=True, cwd=copy).stdout
        assert after == before
        # The build's caches stay in its own folder, not in the main checkout's node_modules.
        assert changed_since(modules, marker) == []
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
    # The lock went with the run.
    port = re.search(r"端口 (\d+)", result.stdout).group(1)
    assert _bash('ff_claim_port "$1" "$2"', port, str(tmp_path / "fluentflow-install-check-ports")).returncode == 0
