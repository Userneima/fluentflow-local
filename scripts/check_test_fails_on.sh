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
# need (a new fixture, a shared helper) from this checkout as well. Paths are
# relative to the checkout; one that goes through a link in the temporary
# worktree (its .venv and node_modules are links to the main checkout's) is
# refused, so nothing is written outside that worktree.
#
# Exit status: 0 the tests ran on <commit> and failed, as they should (pytest
# exit 1; vitest ran a test file and reported failures); 1 they pass there;
# 2 they could not even be loaded there (a missing module or name), which only
# shows the baseline lacks a name, not that its behaviour was wrong: for a
# behaviour fix, run a small probe on <commit> instead and compare its output;
# 3 no test ran (interrupted, killed, nothing collected, an error before the
# test body, everything skipped, vitest found no file or no test in it);
# 64 wrong arguments or a path through a link.
set -euo pipefail

usage() {
	sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'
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
# Vitest writes its results cache into node_modules; give the worktree its own
# folder of links so that lands here, not in the main checkout's.
"$SCRIPTS/link_node_modules.sh" "$WORK/tree/node_modules" "$WORK/tree"

# Copy <file> from this checkout to the same place in the temporary worktree,
# refusing any path that could leave it: absolute or with "..", a link at any
# level, a level that is not a folder, or a target that is not a plain file
# (cp onto a folder would write inside it, through whatever it holds).
copy_in() { # <file>
	local file="$1" part path="$WORK/tree" i
	[[ -f "$HERE/$file" ]] || { echo "找不到 $file" >&2; exit 64; }
	if [[ "$file" == /* || "/$file/" == */../* ]]; then
		echo "$file 要写成检出里的相对路径，不能带 .." >&2
		exit 64
	fi
	IFS=/ read -r -a parts <<<"$file"
	for ((i = 0; i < ${#parts[@]}; i++)); do
		part="${parts[$i]}"
		path="$path/$part"
		if [[ -L "$path" ]]; then
			echo "$file 经过临时工作树里的软链（${path#"$WORK/tree/"}），会写到工作树外面，不复制" >&2
			exit 64
		fi
		[[ -e "$path" ]] || continue
		if ((i < ${#parts[@]} - 1)) && [[ ! -d "$path" ]] || ((i == ${#parts[@]} - 1)) && [[ ! -f "$path" ]]; then
			echo "$file 在旧提交里是另一种东西（${path#"$WORK/tree/"} 不是$( ((i < ${#parts[@]} - 1)) && echo 文件夹 || echo 普通文件)），不复制" >&2
			exit 64
		fi
	done
	mkdir -p "$WORK/tree/$(dirname "$file")"
	rm -f "$WORK/tree/$file"
	cp "$HERE/$file" "$WORK/tree/$file"
}

PY=()
JS=()
for test in "${TESTS[@]}"; do
	file="${test%%::*}"
	copy_in "$file"
	case "$file" in
	*.py) PY+=("$test") ;;
	*) JS+=("$file") ;;
	esac
done
for file in ${EXTRA[@]+"${EXTRA[@]}"}; do
	copy_in "$file"
done

echo "在 ${COMMIT:0:12} 上跑：${TESTS[*]}"
# Each runner ends as failed (ran and failed), passed, unloaded (a missing
# module or name) or norun (no test ran at all).
results=()
if [[ ${#PY[@]} -gt 0 ]]; then
	py_out="$WORK/pytest.txt"
	set +e
	(cd "$WORK/tree" && .venv/bin/python -m pytest -q -p no:cacheprovider "${PY[@]}") >"$py_out" 2>&1
	code=$?
	set -e
	cat "$py_out" >>"$WORK/out.txt"
	# pytest's summary line ("1 failed, 2 passed in 0.12s"). A test counts as
	# failed only when it ran: an error (collection, a fixture that raised
	# before the body) means it did not, and so does a run that only skipped.
	summary="$(grep -E "[0-9]+ (passed|failed|errors?|skipped|xfailed|xpassed|deselected)" "$py_out" | grep -E " in [0-9.]+s" | tail -n 1 || true)"
	has() { [[ "$summary" =~ (^|[^0-9])[0-9]+\ $1 ]]; }
	if grep -qE "^E +(ImportError|ModuleNotFoundError|AttributeError|NameError)" "$py_out"; then
		results+=(unloaded)
	elif has "errors?"; then
		results+=(norun)
	elif [[ $code -eq 1 ]] && has failed; then
		results+=(failed)
	elif [[ $code -eq 0 ]] && has passed; then
		results+=(passed)
	else
		results+=(norun)
	fi
fi
if [[ ${#JS[@]} -gt 0 ]]; then
	js_out="$WORK/vitest.txt"
	set +e
	(cd "$WORK/tree" && npx vitest run "${JS[@]}") >"$js_out" 2>&1
	code=$?
	set -e
	cat "$js_out" >>"$WORK/out.txt"
	if grep -q "Failed to load\|Cannot find module\|does not provide an export" "$js_out"; then
		results+=(unloaded)
	elif [[ $code -ne 0 ]] && grep -qE "^ *Tests +.*[0-9]+ failed" "$js_out"; then
		# A test ran and failed ("Tests  1 failed"); a file that threw before
		# any test shows "Test Files  1 failed" with "Tests  no tests".
		results+=(failed)
	elif [[ $code -eq 0 ]] && grep -qE "^ *Tests +.*[0-9]+ passed" "$js_out"; then
		results+=(passed)
	else
		results+=(norun)
	fi
fi
tail -n 25 "$WORK/out.txt"
echo

case " ${results[*]} " in
*" norun "*)
	echo "结果：没跑成测试（中断、被杀、没收集到或没找到测试文件），说明不了旧代码对不对；看上面的输出。"
	exit 3
	;;
*" unloaded "*)
	echo "结果：失败了，但失败在载入或找不到名字上，只说明旧代码没有这个名字；行为类修复改用探针在旧提交上取一次输出对比。"
	exit 2
	;;
*" failed "*)
	echo "结果：在 ${COMMIT:0:12} 上失败，和预期一致。"
	;;
*)
	echo "结果：在 ${COMMIT:0:12} 上通过了，这条测试拦不住改之前的代码。"
	exit 1
	;;
esac
