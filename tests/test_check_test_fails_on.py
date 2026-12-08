"""scripts/check_test_fails_on.sh says a test guards a fix only when the test
really ran on the old commit and failed there, and it never writes outside its
temporary worktree (decision 8.39, review of 2026-12-08).

Each test builds a small repository holding the script, with a stand-in
.venv/bin/python (answers as pytest would, exit code chosen by the test) and a
stand-in npx (answers as vitest would), so nothing real runs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.node_modules_watch import changed_since, main_node_modules

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a developer script, run by bash")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    for name in ("check_test_fails_on.sh", "dev_env.sh", "link_node_modules.sh"):
        shutil.copy(ROOT / "scripts" / name, repo / "scripts" / name)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text("def test_x():\n    assert True\n")
    (repo / "frontend").mkdir()
    (repo / "frontend" / "x.test.js").write_text("test('x', () => {})\n")
    (repo / ".gitignore").write_text(".venv\nnode_modules\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "base")
    # The main checkout's .venv and node_modules, which dev_env.sh links into
    # the temporary worktree.
    (repo / "node_modules").mkdir()
    (repo / ".venv" / "bin").mkdir(parents=True)
    python = repo / ".venv" / "bin" / "python"
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$FAKE_PYTEST_OUT"\nexit "${FAKE_PYTEST_CODE:-0}"\n')
    python.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npx = bin_dir / "npx"
    npx.write_text('#!/bin/sh\nprintf "%s\\n" "$FAKE_VITEST_OUT"\nexit "${FAKE_VITEST_CODE:-0}"\n')
    npx.chmod(0o755)
    return repo


def _run(repo: Path, *args: str, base: str = "HEAD", **fake: str) -> subprocess.CompletedProcess:
    """Run the script from <repo> (the main checkout or a worktree beside it)."""
    env = {**os.environ, "PATH": f"{repo.parent / 'bin'}:{os.environ['PATH']}", "TMPDIR": str(repo.parent), **fake}
    return subprocess.run(["bash", "scripts/check_test_fails_on.sh", base, *args], cwd=repo, env=env,
                          capture_output=True, text=True, timeout=120)


def test_a_pytest_failure_is_the_expected_failure(repo):
    assert _run(repo, "tests/test_x.py", FAKE_PYTEST_CODE="1", FAKE_PYTEST_OUT="1 failed in 0.01s").returncode == 0


def test_a_pytest_pass_says_the_test_does_not_guard(repo):
    assert _run(repo, "tests/test_x.py", FAKE_PYTEST_CODE="0", FAKE_PYTEST_OUT="1 passed in 0.01s").returncode == 1


@pytest.mark.parametrize("code", ["3", "4", "5", "137"])
def test_pytest_that_ran_no_test_is_not_a_failure(repo, code):
    """Interrupted, usage error, nothing collected, killed: no test ran."""
    result = _run(repo, "tests/test_x.py", FAKE_PYTEST_CODE=code, FAKE_PYTEST_OUT="")
    assert result.returncode not in (0, 1), result.stdout


@pytest.mark.parametrize("out", ["E   RuntimeError: fixture broke\n1 error in 0.01s",
                                 "E   RuntimeError: fixture broke\n1 failed, 1 error in 0.01s"])
def test_pytest_whose_setup_failed_is_not_a_failure(repo, out):
    """A fixture that raised before the test body: the test never ran."""
    result = _run(repo, "tests/test_x.py", FAKE_PYTEST_CODE="1", FAKE_PYTEST_OUT=out)
    assert result.returncode not in (0, 1), result.stdout


def test_pytest_that_skipped_everything_did_not_run_a_test(repo):
    result = _run(repo, "tests/test_x.py", FAKE_PYTEST_CODE="0", FAKE_PYTEST_OUT="2 skipped in 0.01s")
    assert result.returncode not in (0, 1), result.stdout
    assert "通过" not in result.stdout


def test_a_vitest_failure_is_the_expected_failure(repo):
    out = " Test Files  1 failed (1)\n      Tests  1 failed (1)"
    assert _run(repo, "frontend/x.test.js", FAKE_VITEST_CODE="1", FAKE_VITEST_OUT=out).returncode == 0


@pytest.mark.parametrize("out", ["No test files found, exiting with code 1", "Error: Cannot start vitest", "",
                                 # The file threw before any test: the file failed, no test ran.
                                 " Test Files  1 failed (1)\n      Tests  no tests"])
def test_vitest_that_ran_no_test_file_is_not_a_failure(repo, out):
    result = _run(repo, "frontend/x.test.js", FAKE_VITEST_CODE="1", FAKE_VITEST_OUT=out)
    assert result.returncode not in (0, 1), result.stdout


def test_with_never_writes_through_a_link_into_the_main_checkout(repo):
    """Run from a worktree with a .venv of its own: the temporary worktree's
    .venv is a link to the main checkout's, so copying .venv/x.txt there
    would land in the main checkout."""
    caller = repo.parent / "caller"
    _git(repo, "worktree", "add", "--detach", "-q", str(caller), "HEAD")
    shutil.copytree(repo / ".venv", caller / ".venv")
    (caller / ".venv" / "x.txt").write_text("from the caller")
    result = _run(caller, "tests/test_x.py", "--with", ".venv/x.txt", FAKE_PYTEST_CODE="1")
    assert result.returncode == 64
    assert not (repo / ".venv" / "x.txt").exists()


def test_a_test_path_through_a_link_is_refused(repo):
    caller = repo.parent / "caller"
    _git(repo, "worktree", "add", "--detach", "-q", str(caller), "HEAD")
    shutil.copytree(repo / ".venv", caller / ".venv")
    (caller / ".venv" / "test_y.py").write_text("def test_y():\n    assert False\n")
    result = _run(caller, ".venv/test_y.py", FAKE_PYTEST_CODE="1")
    assert result.returncode == 64
    assert not (repo / ".venv" / "test_y.py").exists()


def test_with_never_writes_into_a_folder_the_old_commit_has_at_that_path(repo, tmp_path):
    """On the old commit tests/test_guard.py is a folder holding a link of the
    same name to a file outside; copying the new tests/test_guard.py must not
    go into that folder and through the link."""
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me")
    guard = repo / "tests" / "test_guard.py"
    guard.mkdir()
    (guard / "test_guard.py").symlink_to(outside)
    _git(repo, "add", "tests/test_guard.py")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "old")
    _git(repo, "rm", "-q", "-r", "tests/test_guard.py")
    guard.write_text("def test_guard():\n    assert False\n")
    _git(repo, "add", "tests/test_guard.py")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "new")
    result = _run(repo, "tests/test_guard.py", base="HEAD~1", FAKE_PYTEST_CODE="1", FAKE_PYTEST_OUT="1 failed in 0.01s")
    assert result.returncode == 64, result.stdout + result.stderr
    assert outside.read_text() == "keep me"


@pytest.mark.skipif(not (ROOT / "node_modules").exists(), reason="needs node_modules")
def test_running_vitest_writes_nothing_into_the_main_checkouts_node_modules(tmp_path):
    """Vitest keeps its results cache in the temporary worktree, not in the
    main checkout's node_modules that the worktree links to."""
    modules = main_node_modules()
    marker = tmp_path / "before"
    marker.write_text("")
    result = subprocess.run(["bash", "scripts/check_test_fails_on.sh", "HEAD", "frontend/src/ui-rules.test.js"],
                            cwd=ROOT, capture_output=True, text=True, timeout=300,
                            env={**os.environ, "TMPDIR": str(tmp_path)})
    assert result.returncode == 1, result.stdout + result.stderr
    assert changed_since(modules, marker) == []
