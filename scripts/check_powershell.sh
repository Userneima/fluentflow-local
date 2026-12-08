#!/usr/bin/env bash
# Check the Windows scripts on a Mac before pushing them to the Windows CI:
# PowerShell's own parser reads every .ps1 the installer and launchers ship
# (a quote that ends a string early, a missing brace), and the installer's
# helper functions whose answers do not depend on Windows paths or drives run
# under PowerShell 7. What needs a real Windows file system is skipped here and
# still runs on the Windows machine (docs/04-维护手册.md「发版」).
#
#   scripts/check_powershell.sh
#
# Needs `pwsh` (`brew install powershell`) and the main checkout's .venv
# (scripts/dev_env.sh in a worktree).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
command -v pwsh >/dev/null || { echo "没有 pwsh：先 brew install powershell" >&2; exit 1; }
[[ -x "${ROOT}/.venv/bin/python" ]] || { echo "没有 .venv：worktree 里先跑 scripts/dev_env.sh" >&2; exit 1; }

echo "PowerShell $(pwsh -NoProfile -Command '$PSVersionTable.PSVersion.ToString()')"
cd "$ROOT"
exec .venv/bin/python -m pytest -q -rs tests/test_windows_launchers.py tests/test_install_places.py "$@"
