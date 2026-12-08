# The parts of scripts/check_mac_install.sh that decide something on their own,
# sourced by it and by tests/test_check_mac_install.py. Nothing here runs when
# the file is sourced. ff_port_service_pids, ff_physical and ff_lower come from
# the launchers' shared file, as install.sh and the uninstaller use them.

# shellcheck source=../launchers/macos/fluentflow-env.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/launchers/macos/fluentflow-env.sh"

# The port as a plain number, or nothing when it is not a port the check may
# use (8000 is the owner's service, however it is written: 08000, 8000.).
ff_check_port() { # <text>
	[[ "$1" =~ ^[0-9]+$ ]] || return 1
	local port=$((10#$1))
	((port >= 1024 && port <= 65535 && port != 8000)) || return 1
	printf '%s\n' "$port"
}

# Take <port> for this run: no other check holds it and nothing listens on
# it. The hold is a kernel lock (flock) on <lock root>/<port>.lock through file
# descriptor 9 of the calling shell, so it is taken in one step and goes away
# by itself when that shell ends; there is no holder to record or to judge
# abandoned. Call it in the shell that runs the check (not in $(…)), and close
# descriptor 9 for programs that outlive a step (9>&-).
ff_claim_port() { # <port> <lock root> -> 0 when claimed
	mkdir -p "$2"
	exec 9>&-
	exec 9>"$2/$1.lock" 2>/dev/null || return 1
	if ! perl -MFcntl=:flock -e 'open(my $f, ">&=", 9) or exit 2; flock($f, LOCK_EX | LOCK_NB) or exit 1' ||
		lsof -nP -iTCP:"$1" -sTCP:LISTEN -t >/dev/null 2>&1; then
		exec 9>&-
		return 1
	fi
}

# Claim a free port between 20000 and 29999 for this run and put it in PORT.
ff_pick_port() { # <lock root>
	local tries=0 port
	while ((tries < 100)); do
		port=$((20000 + RANDOM % 10000))
		if ff_claim_port "$port" "$1"; then
			PORT="$port"
			return 0
		fi
		tries=$((tries + 1))
	done
	return 1
}

# The release installed first when --from is not given: the newest tag before
# <to> (before <to>'s own tag when <to> is a tagged release).
ff_default_from() { # <repo> <to commit>
	git -C "$1" describe --tags --abbrev=0 "${2}^" 2>/dev/null
}

# The code folder the service on <port> says it runs from (empty when nothing
# answers). The check trusts a service only when this is its own install.
ff_service_code_dir() { # <port>
	curl -fsS --max-time 3 "http://127.0.0.1:${1}/health" 2>/dev/null |
		sed -n 's/.*"code_dir" *: *"\([^"]*\)".*/\1/p' || true
}

# Stop the services this run recorded starting (<pid file>, one per line),
# each only while it still runs from <code folder>: a number whose service
# has ended may now belong to some other program. Nothing else is stopped.
ff_stop_recorded() { # <pid file> <code folder>
	local pid
	[[ -f "$1" ]] || return 0
	for pid in $(sort -u "$1"); do
		[[ "$pid" =~ ^[0-9]+$ ]] || continue
		ff_runs_from "$pid" "$2" && kill "$pid" 2>/dev/null
	done
	return 0
}

ff_runs_from() { # <pid> <folder>
	local cwd
	cwd="$(lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -n 1)"
	[[ -n "$cwd" && "$(ff_lower "$(ff_physical "$cwd")")" == "$(ff_lower "$(ff_physical "${2%/}")")" ]]
}

# Build the page of <commit> into <out> from a clean copy of that commit, with
# an environment that carries nothing of the caller's (FLUENTFLOW_* settings,
# uncommitted pages) and writes nothing outside <work>. The copy's node_modules
# is a folder of links to the main checkout's packages, so Vite's caches land
# in the copy (scripts/link_node_modules.sh).
ff_build_ui() { # <repo> <commit> <work folder> <out folder>
	local repo="$1" commit="$2" work="$3" out="$4" node main
	node="$(command -v node)" || { echo "没有 node" >&2; return 1; }
	main="$(dirname "$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)")"
	[[ -d "${main}/node_modules" ]] || { echo "主检出没有 node_modules：${main}" >&2; return 1; }
	mkdir -p "$work/src" "$work/home"
	git -C "$repo" archive "$commit" | tar -x -C "$work/src"
	"$(dirname "${BASH_SOURCE[0]}")/link_node_modules.sh" "${main}/node_modules" "$work/src"
	(cd "$work/src" && env -i HOME="$work/home" PATH="$(dirname "$node"):/usr/bin:/bin" TMPDIR="$work" \
		"$node" scripts/write_frontend_config.js >/dev/null &&
		env -i HOME="$work/home" PATH="$(dirname "$node"):/usr/bin:/bin" TMPDIR="$work" \
			"$node" node_modules/vite/bin/vite.js build --config vite.local.config.mjs \
			--outDir "$out" --emptyOutDir --logLevel warn)
}
