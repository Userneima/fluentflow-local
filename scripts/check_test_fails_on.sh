#!/usr/bin/env bash
# Check that a test fails on the code before a change, so it really guards
# what the change fixed. Opens the given commit in a temporary worktree, copies
# the named test files from this checkout into it, runs them there, and says
# whether they failed and how. Nothing in this checkout changes; the temporary
# worktree is removed at the end.
#
#   scripts/check_test_fails_on.sh <commit> <test> [<test> …] [--with <file> …]
#
# <test> is a pytest id (tests/test_x.py or tests/test_x.py::test_name) or a
# vitest file (frontend/src/…test.js). --with copies another file the tests
# need (a new fixture, a shared helper) from this checkout as well.
#
# Exit status: 0 the tests fail on <commit> as they should; 1 they pass there;
# 2 they could not even be loaded there (a missing module or name), which only
# shows the baseline lacks a name, not that its behaviour was wrong: for a
# behaviour fix, run a small probe on <commit> instead and compare its output.
set -euo pipefail

usage() {
	sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
	exit 64
}

[[ $# -ge 2 ]] || usage
BASE="$1"
shift
TESTS=()
EXTRA=()
while [[ $# -gt 0 ]]; do
	case "$1" in
	--with)
		[[ $# -ge 2 ]] || usage
		EXTRA+=("$2")
		shift 2
		;;
	*)
		TESTS+=("$1")
		shift
		;;
	esac
done
[[ ${#TESTS[@]} -gt 0 ]] || usage

HERE="$(git rev-parse --show-toplevel)"
SCRIPTS="$(cd "$(dirname "$0")" && pwd)"
COMMIT="$(git rev-parse --verify "${BASE}^{commit}")"
WORK=""

cleanup() {
	if [[ -n "$WORK" ]]; then
		git -C "$HERE" worktree remove --force "$WORK/tree" >/dev/null 2>&1 || true
		rm -rf "$WORK"
	fi
}
trap cleanup EXIT

WORK="$(mktemp -d "${TMPDIR:-/tmp}/check-test-fails.XXXXXXXX")"
git -C "$HERE" worktree add --detach --quiet "$WORK/tree" "$COMMIT"
"$SCRIPTS/dev_env.sh" "$WORK/tree" >/dev/null

PY=()
JS=()
for test in "${TESTS[@]}"; do
	file="${test%%::*}"
	[[ -f "$HERE/$file" ]] || { echo "找不到 $file" >&2; exit 64; }
	mkdir -p "$WORK/tree/$(dirname "$file")"
	cp "$HERE/$file" "$WORK/tree/$file"
	case "$file" in
	*.py) PY+=("$test") ;;
	*) JS+=("$file") ;;
	esac
done
for file in ${EXTRA[@]+"${EXTRA[@]}"}; do
	mkdir -p "$WORK/tree/$(dirname "$file")"
	cp "$HERE/$file" "$WORK/tree/$file"
done

echo "在 ${COMMIT:0:12} 上跑：${TESTS[*]}"
status=0
loaded=1
out="$WORK/out.txt"
: >"$out"
if [[ ${#PY[@]} -gt 0 ]]; then
	set +e
	(cd "$WORK/tree" && .venv/bin/python -m pytest -q -p no:cacheprovider "${PY[@]}") >>"$out" 2>&1
	code=$?
	set -e
	# pytest: 1 tests failed, 2 collection errors, 4 usage, 5 nothing collected.
	[[ $code -eq 0 ]] || status=1
	[[ $code -eq 2 || $code -eq 4 || $code -eq 5 ]] && loaded=0
fi
if [[ ${#JS[@]} -gt 0 ]]; then
	set +e
	(cd "$WORK/tree" && npx vitest run "${JS[@]}") >>"$out" 2>&1
	code=$?
	set -e
	[[ $code -eq 0 ]] || status=1
	grep -q "Failed to load\|Cannot find module\|does not provide an export" "$out" && loaded=0
fi
tail -n 25 "$out"
echo

if [[ $status -eq 0 ]]; then
	echo "结果：在 ${COMMIT:0:12} 上通过了，这条测试拦不住改之前的代码。"
	exit 1
fi
if [[ $loaded -eq 0 ]] || grep -qE "^E +(ImportError|ModuleNotFoundError|AttributeError|NameError)" "$out"; then
	echo "结果：失败了，但失败在载入或找不到名字上，只说明旧代码没有这个名字；行为类修复改用探针在旧提交上取一次输出对比。"
	exit 2
fi
echo "结果：在 ${COMMIT:0:12} 上失败，和预期一致。"
