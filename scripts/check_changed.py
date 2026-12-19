"""Check the working tree against HEAD or a specified commit, without publishing the page."""

from __future__ import annotations

import argparse
import ast
import os
import shlex
import subprocess
import sys
from pathlib import Path

from scripts.isolated_frontend import isolated_frontend

PYTHON = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
FRONTEND_FILES = {
    "package.json", "package-lock.json", "vite.local.config.mjs", "vitest.config.mjs",
    "tailwind.config.cjs", "postcss.config.cjs", "eslint.config.mjs", "knip.json", "scripts/write_frontend_config.js",
    "scripts/lint_frontend.mjs", "scripts/isolated_frontend.py",
}
UI_GUARD = "frontend/src/ui-rules.test.js"


def run(*args: str) -> None:
    print("+", shlex.join(args), flush=True)
    subprocess.run(args, check=True)


def git_paths(*args: str) -> set[str]:
    raw = subprocess.check_output(["git", *args, "-z"])
    return {os.fsdecode(name) for name in raw.split(b"\0") if name}


def changes(base: str) -> tuple[set[str], set[str]]:
    run("git", "diff", "--check")
    run("git", "diff", "--cached", "--check")
    ref = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options",
                                   base + "^{commit}"], text=True).strip()
    if base != "HEAD":
        run("git", "diff", "--check", ref)
    # Include both sides of a rename and both layers even when they cancel out.
    dirty = git_paths("diff", "--name-only", "--no-renames")
    dirty.update(git_paths("diff", "--cached", "--name-only", "--no-renames"))
    for path in git_paths("ls-files", "--others", "--exclude-standard"):
        if path in (".venv", "node_modules") and Path(path).is_symlink():
            continue  # scripts/dev_env.sh links, ignored as directories in the main checkout
        dirty.add(path)
        if Path(path).is_file() and not Path(path).is_symlink():
            cmd = ["git", "diff", "--no-index", "--check", "--", os.devnull, path]
            code = subprocess.run(cmd).returncode
            if code not in (0, 1):  # --no-index returns 1 for a clean difference
                raise subprocess.CalledProcessError(code, cmd)
    return dirty | git_paths("diff", "--name-only", "--no-renames", ref), dirty


def imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
            for alias in node.names:
                yield f"{node.module}.{alias.name}"


def related_pytests(paths: set[str]) -> set[str]:
    sources = [Path(p) for p in paths if p.endswith(".py")]
    modules = {".".join(p.with_suffix("").parts) for p in sources}
    packages = {".".join(p.parent.parts) for p in sources if p.name == "__init__.py"}
    modules.update(packages)
    children = tuple(package + "." for package in packages)
    names = {f"test_{p.stem}.py" for p in sources}
    selected = set()
    for test in Path("tests").rglob("test_*.py"):
        if test.as_posix() in paths or test.name in names:
            selected.add(test.as_posix())
        elif modules and any(name in modules or name.startswith(children)
                             for name in imports(ast.parse(test.read_bytes()))):
            selected.add(test.as_posix())
    return selected


def check(paths: set[str], dirty: set[str], installers: bool) -> None:
    frontend = any(p.startswith("frontend/") or p in FRONTEND_FILES for p in paths)
    backend = any(p.startswith(("backend/", "tests/")) or p.endswith(".py") or
                  p in {"pyproject.toml", "requirements-local.txt"} for p in paths)
    tests = set()
    if frontend or backend or "docs/where-things-are-decided.md" in paths:
        tests.add("tests/test_where_things_are_decided.py")
    if frontend or backend:
        tests.add("tests/test_hint_buttons_exist.py")
    if any(p.startswith("docs/决策记录/") for p in paths):
        tests.add("tests/test_decision_log.py")
    if backend or any(p.startswith("agent/") for p in paths):
        tests.add("tests/test_agent_surface.py")
    if backend:
        extra = sorted(p for p in paths if p.startswith("launchers/") and p.endswith(".py") and Path(p).is_file())
        run(PYTHON, "-m", "ruff", "check", "backend/", "scripts/", "tests/", *extra)
        tests.update(related_pytests(paths))
    if paths & {"scripts/dev_worktree.py", "scripts/isolated_frontend.py", "scripts/prepare_test_copy.py", "backend/core/test_copy.py"}:
        tests.update({"tests/test_test_copy.py", "tests/test_test_copy_page.py", "tests/test_test_copy_writes.py",
                      "tests/test_test_run_switches.py"})
    if any(p.startswith(("scripts/fluentflow_mcp", "backend/routers/agent_v1/")) for p in paths):
        tests.add("tests/test_mcp_size_budget.py")
    if any(p.startswith("backend/routers/agent_v1/") for p in paths) or paths & {
        "backend/core/task_actions.py", "backend/routers/local_job_mutation.py", "backend/routers/local_job_debreath.py",
    }:
        tests.add("tests/test_task_actions_parity.py")
    if frontend:
        tests.add("tests/test_frontend_copy_used.py")
        run("npm", "run", "lint:frontend")
        # Passing package.json or Vite config to 'related' forces a full suite.
        sources = {p for p in paths if p.startswith("frontend/src/") and p.endswith((".js", ".jsx"))}
        if not Path(UI_GUARD).is_file():
            raise SystemExit(f"Missing guard: {UI_GUARD}")
        run("node", "node_modules/vitest/vitest.mjs", "related", "--run", "--config", "vitest.config.mjs",
            "--maxWorkers=4", *sorted(sources | {UI_GUARD}))
        with isolated_frontend() as page:
            print(f"Verified scratch build: {page}")
    if tests:
        run(PYTHON, "-m", "pytest", "-q", *sorted(tests))

    mac = {p for p in paths if p == "install.sh" or p.startswith("launchers/macos/")}
    if any(p.lower().endswith(".ps1") for p in paths):
        run("scripts/check_powershell.sh")
    if installers and not mac:
        raise SystemExit("No macOS installer changes selected. Use --base with the pre-change commit.")
    if mac:
        if not installers:
            print("Pending: after committing, run npm run check:changed -- --base <pre-change ref> --installers")
        elif mac & dirty:
            raise SystemExit("Commit macOS installer changes first. The sandbox only tests committed code.")
        else:
            run("scripts/check_mac_install.sh")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="HEAD", help="compare the current tree to this commit")
    parser.add_argument("--installers", action="store_true", help="run the macOS install sandbox on committed changes")
    args = parser.parse_args()
    try:
        paths, dirty = changes(args.base)
        print(f"Changed paths: {len(paths)}", flush=True)
        check(paths, dirty, args.installers)
    except subprocess.CalledProcessError as error:
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    except OSError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
