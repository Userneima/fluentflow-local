#!/usr/bin/env bash
# Make a worktree (or a given folder checked out from this repository) ready
# for tests and builds: link the main checkout's node_modules and .venv into
# it. Worktrees opened by T3, Claude Code or `git worktree add` have neither,
# and both are read through the same lock files, so the main checkout's copies
# fit. Nothing is installed or changed in the main checkout.
#
#   scripts/dev_env.sh            # this checkout
#   scripts/dev_env.sh <folder>   # another worktree, e.g. a baseline one
#
# Then: .venv/bin/python -m pytest …, npm run lint:frontend, npx vitest run …
# A link is left in place when the worktree is removed; removing the worktree
# removes the link, never what it points to.
set -euo pipefail

TARGET="$(cd "${1:-.}" && git rev-parse --show-toplevel)"
COMMON="$(cd "$TARGET" && git rev-parse --path-format=absolute --git-common-dir)"
MAIN="$(dirname "$COMMON")"

if [[ "$TARGET" == "$MAIN" ]]; then
	echo "这里就是主检出（${MAIN}），不用链接。"
	exit 0
fi

for name in node_modules .venv; do
	if [[ -L "${TARGET}/${name}" ]]; then
		echo "${name}：已链接到 $(readlink "${TARGET}/${name}")"
	elif [[ -e "${TARGET}/${name}" ]]; then
		echo "${name}：这个检出自己有一份，不动它"
	elif [[ -e "${MAIN}/${name}" ]]; then
		ln -s "${MAIN}/${name}" "${TARGET}/${name}"
		echo "${name}：已链接到 ${MAIN}/${name}"
	else
		echo "${name}：主检出里也没有（${MAIN}/${name}），先在主检出装好" >&2
		exit 1
	fi
done
