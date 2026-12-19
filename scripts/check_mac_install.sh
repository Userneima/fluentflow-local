#!/usr/bin/env bash
# Run the macOS install, a failed update, an update and the uninstall in a
# sandbox, without touching the real installation: everything runs under
# `env -i` with its own HOME and CODEX_HOME (so the Claude Code, Codex and
# OpenCode registrations land in the sandbox), on its own port, from release
# folders made here with `git archive`, without the speech model or the desktop
# icon. At the end it says which steps held and what the uninstall left behind.
#
#   scripts/check_mac_install.sh [--from <ref>] [--to <ref>] [--port <port>] [--keep]
#
#   --from   the release installed first (default: the newest tag before
#            --to; before --to's own tag when --to is a release)
#   --to     the release updated to (default: HEAD; committed code only). When
#            its VERSION is not newer than --from's, the sandbox copy gets
#            <from version>.1 so the installer sees an update.
#   --port   the sandbox service's port (default: a free one between 20000 and
#            29999; never 8000). A kernel lock per port keeps two checks
#            apart and goes with the run. Each step trusts only a service
#            that says it runs from this sandbox; the run notes the service
#            it started (listening on its port, running from its sandbox) and
#            at the end stops those and nothing else.
#   --keep   leave the sandbox folder for a look afterwards
#
# The failed update points the package index at an address nothing answers
# (PIP_INDEX_URL=http://127.0.0.1:9/simple), as the 2026-11-25 check did.
# The first install downloads Python packages (about 1.4 GB) into the
# sandbox's uv cache. That cache is kept between runs in
# ~/Library/Caches/FluentFlow-install-check/uv: each run starts from a clone of
# it (APFS, no extra space) and stores the grown cache back before the
# uninstall step, so only the first run on a machine downloads everything
# (2026-12-17: one install took over ten minutes on a slow network). Delete
# that folder to check a download from nothing. The page is built once, from --to's committed code
# in a copy inside the sandbox, with no FLUENTFLOW_* setting of the caller's
# and nothing written to the calling checkout; it needs the main checkout's
# node_modules. Both releases are given that build. When a step fails the
# sandbox and its logs are kept and their place printed.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
# shellcheck source=scripts/check_mac_install_lib.sh
source "${ROOT}/scripts/check_mac_install_lib.sh"
FROM=""
TO="HEAD"
PORT=""
KEEP=0
while [[ $# -gt 0 ]]; do
	case "$1" in
	--from) FROM="$2"; shift 2 ;;
	--to) TO="$2"; shift 2 ;;
	--port) PORT="$2"; shift 2 ;;
	--keep) KEEP=1; shift ;;
	*) sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; exit 64 ;;
	esac
done
if [[ -n "$PORT" ]]; then
	PORT="$(ff_check_port "$PORT")" || { echo "端口要是 1024–65535 之间、8000 以外的数字" >&2; exit 64; }
fi
TO_COMMIT="$(git -C "$ROOT" rev-parse --verify "${TO}^{commit}")"
if [[ -z "$FROM" ]]; then
	FROM="$(ff_default_from "$ROOT" "$TO_COMMIT")" || { echo "${TO} 之前没有发布版，用 --from 指定" >&2; exit 64; }
fi
FROM_COMMIT="$(git -C "$ROOT" rev-parse --verify "${FROM}^{commit}")"
if [[ "$FROM_COMMIT" == "$TO_COMMIT" ]]; then
	echo "--from 和 --to 是同一个提交（${FROM_COMMIT:0:12}），测不出更新；换一个 --from" >&2
	exit 64
fi

SANDBOX=""
UV_CACHE_LOCK_HELD=0
DIR=""
cleanup() {
	local status=$?
	[[ -n "$SANDBOX" ]] || return 0
	[[ "$UV_CACHE_LOCK_HELD" -eq 0 ]] || rmdir "${KEPT_UV_CACHE}.lock" 2>/dev/null || true
	# The services the steps started and this run recorded (a failed step can
	# leave one running), each only while it still runs from the sandbox.
	[[ -z "$DIR" ]] || record_service
	[[ -z "$DIR" ]] || ff_stop_recorded "${SANDBOX}/service.pids" "$DIR"
	if [[ "$KEEP" -eq 1 || "$status" -ne 0 ]]; then
		echo "沙箱和日志留在：${SANDBOX}（日志在 logs/），看完自己删"
	else
		chmod -R u+w "$SANDBOX" 2>/dev/null || true
		rm -rf "$SANDBOX"
	fi
}
trap cleanup EXIT

# The port is held through descriptor 9 until this script ends; programs the
# steps start get 9>&- so a service left running does not keep it held.
LOCKS="${TMPDIR:-/tmp}/fluentflow-install-check-ports"
if [[ -n "$PORT" ]]; then
	ff_claim_port "$PORT" "$LOCKS" || { echo "端口 ${PORT} 有服务在听或另一次检查占着，换一个或不带 --port" >&2; exit 1; }
else
	ff_pick_port "$LOCKS" || { echo "找不到空闲端口" >&2; exit 1; }
fi

# The real path (/var is a link to /private/var on macOS): the installer
# records real paths, and the uninstaller compares them with this one.
SANDBOX="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/fluentflow-install-check.XXXXXXXX")" && pwd -P)"
H="${SANDBOX}/home"
DIR="${H}/fluentflow-local"
mkdir -p "$H" "${SANDBOX}/tmp" "${SANDBOX}/logs" "${SANDBOX}/bin"

# The agents' command lines (and node, which claude runs on), and nothing else
# from this machine's PATH, so the installer finds its own Python and tools.
for tool in claude codex opencode node; do
	found="$(command -v "$tool" 2>/dev/null || true)"
	[[ -n "$found" ]] && ln -s "$found" "${SANDBOX}/bin/${tool}"
done
# A released installer cannot be patched when its FFmpeg host is down.
# Opt in to the existing-tools path without exposing the rest of PATH.
if [[ "${FLUENTFLOW_CHECK_SYSTEM_FFMPEG:-0}" == 1 ]]; then
	for tool in ffmpeg ffprobe; do
		found="$(command -v "$tool")" || { echo "找不到 $tool" >&2; exit 1; }
		"$found" -version >/dev/null
		ln -s "$found" "${SANDBOX}/bin/${tool}"
	done
	echo "本轮使用本机 FFmpeg 和 ffprobe，不验证其下载。"
fi
SANDBOX_PATH="${SANDBOX}/bin:/usr/bin:/bin:/usr/sbin:/sbin"

echo "沙箱：${SANDBOX}，端口 ${PORT}"
echo "构建界面…"
ff_build_ui "$ROOT" "$TO_COMMIT" "${SANDBOX}/ui-build" "${SANDBOX}/ui" \
	>"${SANDBOX}/logs/ui.log" 2>&1 9>&- || { tail -20 "${SANDBOX}/logs/ui.log"; exit 1; }

release() { # <commit> <folder> [<version>]
	mkdir -p "$2"
	git -C "$ROOT" archive "$1" | tar -x -C "$2"
	[[ -z "${3:-}" ]] || printf '%s\n' "$3" >"$2/VERSION"
	cp -R "${SANDBOX}/ui" "$2/frontend/dist-local"
	cp "$2/VERSION" "$2/frontend/dist-local/.release-version"
}
FROM_V="$(git -C "$ROOT" show "${FROM_COMMIT}:VERSION" | tr -d '[:space:]')"
TO_V="$(git -C "$ROOT" show "${TO_COMMIT}:VERSION" | tr -d '[:space:]')"
if [[ "$TO_V" == "$FROM_V" || "$(printf '%s\n%s\n' "$FROM_V" "$TO_V" | sort -V | tail -n 1)" != "$TO_V" ]]; then
	TO_V="${FROM_V}.1"
fi
release "$FROM_COMMIT" "${SANDBOX}/release-from"
release "$TO_COMMIT" "${SANDBOX}/release-to" "$TO_V"
echo "从 ${FROM}（${FROM_V}）装起，更新到 ${TO_COMMIT:0:12}（沙箱里记为 ${TO_V}）"

# The installer from --to, as users run the one on main against a release.
run_install() { # <log name> <release folder> [VAR=value …]
	local log="${SANDBOX}/logs/$1.log" source="$2"
	shift 2
	env -i HOME="$H" CODEX_HOME="${H}/.codex" PATH="$SANDBOX_PATH" TMPDIR="${SANDBOX}/tmp" LANG=en_US.UTF-8 \
		FLUENTFLOW_LOCAL_PORT="$PORT" FLUENTFLOW_INSTALL_DIR="$DIR" FLUENTFLOW_INSTALL_SOURCE="$source" "$@" \
		bash "${SANDBOX}/release-to/install.sh" --skip-model --skip-desktop >"$log" 2>&1 9>&-
}
# Note the service a step started: what listens on this run's port and runs
# from the sandbox's code folder. Cleanup stops these and nothing else.
record_service() {
	ff_port_service_pids "$PORT" "$DIR" >>"${SANDBOX}/service.pids"
}
# The version this sandbox's service answers with, waiting up to a minute:
# after a failed update the installer starts the old service in the
# background and exits. A service on the port that runs from anywhere else
# is not this run's, and its version is not taken.
health_version() {
	local version="" tries=0 body
	while [[ -z "$version" && $tries -lt 30 ]]; do
		if [[ "$(ff_service_code_dir "$PORT")" == "$DIR" ]]; then
			record_service
			body="$(curl -fsS --max-time 3 "http://127.0.0.1:${PORT}/health" 2>/dev/null || true)"
			version="$(printf '%s' "$body" | sed -n 's/.*"app_version" *: *"\([^"]*\)".*/\1/p')"
		fi
		[[ -n "$version" ]] || { sleep 2; tries=$((tries + 1)); }
	done
	printf '%s' "$version"
}
# Stop when the port answers for some other FluentFlow before a step that
# would update or uninstall what listens there.
only_ours() { # <step>
	local there
	there="$(ff_service_code_dir "$PORT")"
	[[ -z "$there" || "$there" == "$DIR" ]] && return 0
	echo "端口 ${PORT} 上回答的是 ${there} 的服务，不是这个沙箱的；$1 不做了" >&2
	exit 1
}
token() { grep -E '^FLUENTFLOW_ACCESS_TOKEN=' "${DIR}/.env" 2>/dev/null | tail -n 1 || true; }

FAILED=0
check() { # <what> <condition result 0/1>
	if [[ "$2" -eq 0 ]]; then echo "  ✓ $1"; else echo "  ✗ $1"; FAILED=$((FAILED + 1)); fi
}
step() { # <name> <log name>
	echo
	echo "== $1（日志 ${SANDBOX}/logs/$2.log）"
}
ok() { "$@" >/dev/null 2>&1 && echo 0 || echo 1; }

# The installer's own default: uv's cache under the data folder (setup-local.sh).
SANDBOX_UV_CACHE="${H}/Library/Application Support/FluentFlow/cache/uv"
KEPT_UV_CACHE="${HOME}/Library/Caches/FluentFlow-install-check/uv"
if [[ -d "$KEPT_UV_CACHE" ]]; then
	mkdir -p "$(dirname "$SANDBOX_UV_CACHE")"
	# Another check may be swapping the kept copy right now; then this one downloads.
	if cp -cR "$KEPT_UV_CACHE" "$SANDBOX_UV_CACHE" 2>/dev/null \
		|| { rm -rf "$SANDBOX_UV_CACHE"; cp -R "$KEPT_UV_CACHE" "$SANDBOX_UV_CACHE" 2>/dev/null; }; then
		echo "Python 包从上次留下的下载缓存起步（${KEPT_UV_CACHE}）"
	else
		rm -rf "$SANDBOX_UV_CACHE"
		echo "上次留下的下载缓存没拷成，这次从头下载"
	fi
fi
keep_uv_cache() {
	[[ -d "$SANDBOX_UV_CACHE" ]] || return 0
	mkdir -p "$(dirname "$KEPT_UV_CACHE")"
	# Several checks may run at once on different ports: each copies inside its own
	# sandbox (removed with it), and only the one holding the lock swaps its copy
	# in; cleanup releases a lock this run still holds. A lock nobody releases
	# (the check was killed outright) is reported, never taken over.
	local staging="${SANDBOX}/uv-cache-keep" lock="${KEPT_UV_CACHE}.lock"
	rm -rf "$staging"
	if ! mkdir "$lock" 2>/dev/null; then
		echo "下载缓存这次没保存：另一次检查正在保存；没有别的检查在跑就删掉 ${lock}"
		return 0
	fi
	UV_CACHE_LOCK_HELD=1
	if cp -cR "$SANDBOX_UV_CACHE" "$staging" 2>/dev/null \
		|| { rm -rf "$staging"; cp -R "$SANDBOX_UV_CACHE" "$staging"; }; then
		# The old copy is set aside, not deleted, until the new one is in place:
		# a sandbox on another disk makes mv a copy that can fail.
		chmod -R u+w "$KEPT_UV_CACHE" "${KEPT_UV_CACHE}.old" 2>/dev/null || true
		# A save interrupted between the two moves left only the set-aside copy.
		[[ -e "$KEPT_UV_CACHE" || ! -e "${KEPT_UV_CACHE}.old" ]] || mv "${KEPT_UV_CACHE}.old" "$KEPT_UV_CACHE"
		rm -rf "${KEPT_UV_CACHE}.old"
		[[ ! -e "$KEPT_UV_CACHE" ]] || mv "$KEPT_UV_CACHE" "${KEPT_UV_CACHE}.old"
		if mv "$staging" "$KEPT_UV_CACHE" 2>/dev/null; then
			rm -rf "${KEPT_UV_CACHE}.old"
		else
			chmod -R u+w "$KEPT_UV_CACHE" 2>/dev/null || true
			rm -rf "$KEPT_UV_CACHE"
			[[ ! -e "${KEPT_UV_CACHE}.old" ]] || mv "${KEPT_UV_CACHE}.old" "$KEPT_UV_CACHE"
			echo "下载缓存这次没保存：移不过去，留着上次那份"
		fi
	fi
	rmdir "$lock"
	UV_CACHE_LOCK_HELD=0
}

step "1/4 从头装 ${FROM_V}" install
started=$SECONDS
code=0; run_install install "${SANDBOX}/release-from" || code=$?
echo "  用时 $((SECONDS - started)) 秒，退出码 ${code}"
check "安装成功" "$code"
# No installed version to update or roll back. Preserve the failing sandbox.
[[ "$code" -eq 0 ]] || exit "$code"
check "服务在 ${PORT} 上回答，版本 ${FROM_V}" "$(ok test "$(health_version)" == "$FROM_V")"
TOKEN_BEFORE="$(token)"
check ".env 里有访问令牌" "$(ok test -n "$TOKEN_BEFORE")"

only_ours "更新"
step "2/4 更新失败（包索引连不上），换回 ${FROM_V}" update-fails
started=$SECONDS
code=0; run_install update-fails "${SANDBOX}/release-to" PIP_INDEX_URL=http://127.0.0.1:9/simple || code=$?
echo "  用时 $((SECONDS - started)) 秒，退出码 ${code}"
check "安装命令报失败" "$(ok test "$code" -ne 0)"
check "代码换回 ${FROM_V}" "$(ok test "$(tr -d '[:space:]' <"${DIR}/VERSION" 2>/dev/null)" == "$FROM_V")"
check "失败的那份留在 fluentflow-local.failed" "$(ok test -d "${DIR}.failed")"
check "服务照常回答，版本 ${FROM_V}" "$(ok test "$(health_version)" == "$FROM_V")"

only_ours "更新"
step "3/4 更新到 ${TO_V}" update
started=$SECONDS
code=0; run_install update "${SANDBOX}/release-to" || code=$?
echo "  用时 $((SECONDS - started)) 秒，退出码 ${code}"
check "更新成功" "$code"
check "服务在 ${PORT} 上回答，版本 ${TO_V}" "$(ok test "$(health_version)" == "$TO_V")"
check "访问令牌没变" "$(ok test -n "$TOKEN_BEFORE" -a "$(token)" == "$TOKEN_BEFORE")"

keep_uv_cache
only_ours "卸载"
step "4/4 卸载（--all）" uninstall
started=$SECONDS
code=0
env -i HOME="$H" CODEX_HOME="${H}/.codex" PATH="$SANDBOX_PATH" TMPDIR="${SANDBOX}/tmp" LANG=en_US.UTF-8 \
	FLUENTFLOW_LOCAL_PORT="$PORT" bash "${DIR}/launchers/macos/uninstall-local.sh" --all --yes \
	>"${SANDBOX}/logs/uninstall.log" 2>&1 9>&- || code=$?
echo "  用时 $((SECONDS - started)) 秒，退出码 ${code}"
check "卸载成功" "$code"
check "端口 ${PORT} 上没有这个沙箱的服务了" "$(ok test -z "$(ff_port_service_pids "$PORT" "$DIR")")"
check "代码目录和失败那份都删了" "$(ok test ! -e "$DIR" -a ! -e "${DIR}.failed")"
registered="$(grep -rl "fluentflow-local" "${H}/.claude.json" "${H}/.codex" "${H}/.config/opencode" 2>/dev/null || true)"
check "Claude Code、Codex、OpenCode 里没有 fluentflow-local 了" "$(ok test -z "$registered")"
[[ -z "$registered" ]] || echo "    还提到它的：${registered//${H}/~}"

echo
echo "卸载后沙箱 HOME 里还剩（agent 自己的配置除外）："
left="$(cd "$H" && find . -mindepth 1 \( -path ./.claude -o -path ./.claude.json -o -path './.claude.json.*' -o -path ./.codex -o -path ./.config/opencode -o -path ./.local/share/opencode -o -path ./.local/state/opencode -o -path ./.cache/opencode \) -prune -o -type f -print | sort)"
if [[ -z "$left" ]]; then echo "  （没有文件）"; else printf '%s\n' "$left" | head -n 40 | sed 's/^\./  ~/'; fi

echo
if [[ "$FAILED" -eq 0 ]]; then
	echo "结果：四步都通过。"
else
	echo "结果：${FAILED} 项没通过，看上面打 ✗ 的和对应日志。"
	exit 1
fi
