# The parts of scripts/check_mac_install.sh that decide something on their own,
# sourced by it and by tests/test_check_mac_install.py. Nothing here runs when
# the file is sourced.

# The port as a plain number, or nothing when it is not a port the check may
# use (8000 is the owner's service, however it is written: 08000, 8000.).
ff_check_port() { # <text>
	[[ "$1" =~ ^[0-9]+$ ]] || return 1
	local port=$((10#$1))
	((port >= 1024 && port <= 65535 && port != 8000)) || return 1
	printf '%s\n' "$port"
}

# Take <port> for this run: nothing listens on it and no other check holds it.
# A lock folder per port, made in one step, says which run holds it; a lock
# whose run has ended is taken over.
ff_claim_port() { # <port> <lock root> -> 0 when claimed
	local port="$1" root="$2" lock="$2/$1.lock" holder
	mkdir -p "$root"
	if ! mkdir "$lock" 2>/dev/null; then
		holder="$(cat "$lock/pid" 2>/dev/null || true)"
		[[ -n "$holder" ]] && kill -0 "$holder" 2>/dev/null && return 1
		rm -rf "$lock"
		mkdir "$lock" 2>/dev/null || return 1
	fi
	echo "$$" >"$lock/pid"
	if lsof -nP -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1; then
		rm -rf "$lock"
		return 1
	fi
	printf '%s\n' "$lock"
}

# A free port between 20000 and 29999, claimed for this run; prints
# "<port> <lock folder>".
ff_pick_port() { # <lock root>
	local tries=0 port lock
	while ((tries < 100)); do
		port=$((20000 + RANDOM % 10000))
		if lock="$(ff_claim_port "$port" "$1")"; then
			printf '%s %s\n' "$port" "$lock"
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

# Processes whose command line names <folder>, matched as plain text (a
# folder name may hold brackets or dots), without this shell and the commands
# it runs to look (their own command lines name the folder too).
ff_pids_under() { # <folder>
	ps -axwwo pid=,ppid=,command= | awk -v dir="$1/" -v me="$$" '
		index($0, dir) && $1 != me && $2 != me { print $1 }'
}

# Build the page of <commit> into <out> from a clean copy of that commit, with
# an environment that carries nothing of the caller's (FLUENTFLOW_* settings,
# uncommitted pages) and writes nothing outside <work>. node_modules is the
# main checkout's, linked, read only by the build.
ff_build_ui() { # <repo> <commit> <work folder> <out folder>
	local repo="$1" commit="$2" work="$3" out="$4" node main
	node="$(command -v node)" || { echo "没有 node" >&2; return 1; }
	main="$(dirname "$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)")"
	[[ -d "${main}/node_modules" ]] || { echo "主检出没有 node_modules：${main}" >&2; return 1; }
	mkdir -p "$work/src" "$work/home"
	git -C "$repo" archive "$commit" | tar -x -C "$work/src"
	ln -s "${main}/node_modules" "$work/src/node_modules"
	(cd "$work/src" && env -i HOME="$work/home" PATH="$(dirname "$node"):/usr/bin:/bin" TMPDIR="$work" \
		"$node" scripts/write_frontend_config.js >/dev/null &&
		env -i HOME="$work/home" PATH="$(dirname "$node"):/usr/bin:/bin" TMPDIR="$work" \
			"$node" node_modules/vite/bin/vite.js build --config vite.local.config.mjs \
			--outDir "$out" --emptyOutDir --logLevel warn)
}
