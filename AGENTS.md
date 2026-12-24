# HourNote Agent Notes

## Purpose

This repository is the independent source repository for HourNote: a local-first video/audio transcription and note workspace. Its HTTP application is `backend/local_main.py`; it must not acquire hosted accounts, quotas, deployment configuration, or cloud-only administration. It was named FluentFlow Local until 2026-12-24 (decision 7.38); `FLUENTFLOW_*` variables, the `FluentFlow` data, install and output folders, file and database names, request headers, the MCP name `fluentflow-local`, the skill folder, the npm package and the repository keep the old name on purpose, and renaming any of them needs a migration for existing installs.

A core product principle (王愉超, 2026-12-15): the user's agent sets everything up, and a user can use a feature the moment they have it. A feature that only works after the user creates a key, edits a file or finds a setting does not meet this; say so before delivering it, and put what is missing in `docs/01-待办.md`.

Before any implementation or handoff, read `docs/05-仓库边界.md` and
confirm that the task belongs to Local. Historical export terminology is not a
current workflow. If the task is for Hosted, switch to the independent
`fluentflow` repository and follow its `AGENTS.md`.

## Boundaries

- Keep runtime data outside the repository. Never commit `.env`, credentials, databases, media, transcripts, notes, logs, exports, `node_modules/`, `.venv/`, or `frontend/dist-local/`.
- Preserve compatibility with existing runtime paths in `backend/core/runtime_paths.py`; do not move or delete user data as part of source maintenance.
- The macOS and Windows launchers are product surfaces. Local frontend changes build to `frontend/dist-local` and are served by `backend.local_main`.
- This repository is independently maintained. Do not add an export-from-another-repository workflow or generated-source provenance files.
- Shared capabilities are deliberately ported, reviewed, tested, and committed
  in each repository; never assume a change here reaches Hosted automatically.

## Where things are decided

Before changing code, read `docs/where-things-are-decided.md` to find the single file that decides each concept. Change it there; do not add a second judgement of it beside the code you happen to be editing. A new concept that others will need gets a line in `docs/where-things-are-decided.md` in the same change (`tests/test_where_things_are_decided.py` checks that every file named there exists and that no other file judges whether a task is still busy).

`frontend/src/routes/editor.jsx` and the records page `agent-tasks.jsx` are the
files most often edited by several sessions at once. Each only calls its hooks
and lays its parts out; the parts live beside it as `editor-<part>.js(x)` and
`agent-tasks-<part>.js(x)`, named in the page file's header comment, and a
change goes into the part's file. The routes
in `backend/routers/` only turn requests into calls; what they call lives in
`backend/core`, and the agent routes (`backend/routers/local_agent.py` and
`backend/routers/agent_v1/`) import nothing from the page's routes (`tests/test_agent_surface.py`).

Before adding or changing an MCP tool, read `.claude/rules/mcp-tools.md` (Claude Code loads it on its own when it opens the tool files).

## Open problems and decisions

Open work and known problems are in `docs/01-待办.md`, ordered by the rule at its top; read it before working in an area it covers, add an entry by that rule (a result-changing item says whether redoing it needs the original recording, decision 8.3), and remove an entry when you fix, drop or park it.

Why things are the way they are is in `docs/决策记录/`, one file per product part; `docs/02-决策记录.md` is the index and says how to read and write entries. Before changing something already decided, read the 现状 at the top of its part. When you fix, drop, park or narrow an item, when the owner settles something, or when something is verified by measurement or reading the code, add an entry in the same turn, as that index says.

A change is finished when every document it affects says what is true now, in the same push, without being asked: the to-do, the decision log, `docs/03-更新记录.md` (what users notice), `README.md` (what a user does and gets), `AGENT_INSTALL.md`, `agent/skills/fluentflow/SKILL.md` and the MCP tool descriptions (what an agent is told), and `docs/04-维护手册.md` (settings, environment variables, checks). Before pushing, search these for the behaviour you changed.

## Interface rules

Before changing any page, read `docs/06-界面规矩.md`: HourNote's words, which formatter writes each quantity, button tiers and sizes, colours, corners, type sizes and the three window widths to check. Button and card styles live only in `frontend/src/lib/ui.js`; `frontend/src/ui-rules.test.js` fails when a page writes its own. The rules that hold for any tool product are in the `tool-product-ui` skill.

## Validation

- Before committing, run `npm run check:changed` (in a fresh worktree, run `scripts/dev_env.sh` first). Use `npm run check:changed -- --base <commit>` to include committed changes. This checks Git whitespace, selects tests and guards, runs Ruff for Python and lint (including knip) plus a scratch build for frontend changes. Check the printed selection and run additional tests for indirect dependencies. Resolve knip findings or document actual usage in `knip.json`.
- Add or update regression tests for FFmpeg cuts, transcription and task state transitions, SQLite persistence and migrations, cross-platform install/update/uninstall, MCP and `/agent/v1` contracts, security, data isolation and architectural invariants. Preserve the architecture, UI and copy guards named here. For copy, layout, UI composition and simple forwarding, prefer exercising the real path and static checks. Skip tests that only replay mocked calls. Consolidate redundant tests only when touching that area and keeping the same behavioral coverage.
- Reserve full local suites (`.venv/bin/python -m pytest -n auto`, `npm run test:frontend`) for releases and whole-version uploads (2026-11-30). On exit 137 retry with `-n 4`. Investigate order dependencies for parallel-only failures.
- Changes to `*.ps1` trigger `scripts/check_powershell.sh` (requires pwsh). Test Windows paths on Windows at release. For `install.sh` or `launchers/macos/`, commit first, then run `npm run check:changed -- --base <pre-change commit> --installers` before pushing. The macOS sandbox checks committed code only.
- Codex reviews only the push that delivers a piece of work, over everything since the last delivery: push it as `PUSH_REVIEW=deliver git push` with a 10-minute timeout (other pushes to `main` are not reviewed); when it blocks, fix the P0/P1 findings, commit, push again, never `--no-verify`. Relay each risky-area change it prints to the user and say whether it was intended.
- Push finished, checked work to `main` without asking; never deploy, tag or change a release version unless asked. Users install the latest release tag, except `install.sh`, `install.ps1` and `backend/core/recommended_models.json`, which reach every user from `main` the moment they are pushed and must work with the latest release.
- Shell scripts (`install.sh`, `launchers/macos/*.sh`) keep one `cleanup` function in one `trap ... EXIT`; a new thing to clean on exit goes into it, because a second `trap` replaces the first (2026-11-27: the download's temp folder was left behind that way). Temp folders take `mktemp -d "${TMPDIR:-/tmp}/<name>.XXXXXXXX"`: macOS `mktemp -d` alone ignores `TMPDIR`, so a test pointing `TMPDIR` elsewhere sees nothing.
- Keep a change readable (decisions 8.23, 8.24): split out the part you change only when understanding it means reading unrelated logic around it. When a button goes, its copy in `shared.jsx` goes too (`tests/test_frontend_copy_used.py`); a hint saying to click 「X」 names text the page has (`tests/test_hint_buttons_exist.py`).

## 任务卡和流程回顾

多 session、会并行、或者错了不会当场暴露的事，开工前在 `docs/任务卡/` 写一张卡：范围、对外接口、验收命令、不能碰的东西、依赖、谁审。什么时候开卡、写完怎么回填四个数，见那里的 README。审查的会话只看卡、diff 和验收输出，不看聊天记录，只报能复现的问题。合并前跑一条跨改动的检查（各人改到的测试一起跑、前端构建、一个真实任务的端到端），各人的单测都过不代表合起来对。每月翻一次 `docs/任务卡/流程账本.md`，按它的阈值删掉拦不住东西的规矩，一次只改一条。

Run `npm run dev:worktree` on macOS or Linux for an isolated Local page and backend. It links dependencies with `scripts/dev_env.sh`, builds a temporary page, and starts a fake-model test copy on a private loopback port. Wait for startup to finish. Ctrl+C discards the copy. Use scratch inputs for new tasks. See `docs/04-维护手册.md` for a custom source. Port 8000 serves the main checkout's `frontend/dist-local` directly. Only run `npm run build:frontend` there when intentionally replacing the live page with reviewed changes. The Vite dev server alone still talks to real tasks.

To compare with a clean baseline use `git worktree add --detach <scratch folder> HEAD` and `scripts/dev_env.sh <scratch folder>`. Never stash another session's changes. To show a new test guards the fix, `scripts/check_test_fails_on.sh <commit> <test>` runs it on the commit before the change in a throwaway worktree; it exits 0 only when the test ran there and failed, 3 when no test ran; a failure it reports as a missing name only shows the old code lacks that name, so for a behaviour fix run a small probe on the old commit and compare its output.

## Where files go

Owner, 2026-10-28 (decision 8.15). The repository root holds code, configuration and the entry documents (`README.md`, `AGENTS.md`, `CLAUDE.md`, `AGENT_INSTALL.md`, `CONTRIBUTING.md`, `SECURITY.md`, `LICENSE`, `VERSION`), nothing else; a script that writes output defaults to a folder under `private/`.

- `docs/`: the numbered documents are the living ones; `docs/方案/` dated proposals, `docs/评测/` dated evaluations, `docs/交付记录/` one record per delivered sub-session, `docs/任务卡/` one card per thing that spans sessions, `docs/handoffs/` handoffs, deleted when the task is done.
- `private/` (git-ignored, only in the main checkout): `测试记录/` real-run records (`docs/04-维护手册.md`「在真实数据的副本上实测」), `报告/` output of the evaluation scripts and review reports, `promo/` the promo film project and its cuts, `笔记考题/` note quizzes, `旧工作副本/` uncommitted files saved before a worktree was removed.
- `.claude/worktrees/`: sub-session worktrees. Remove one once its branch is in `main`; a prototype kept for later stays as a branch, not a worktree.

## Real-run tests, delivery records, restarting

- Real-run tests on the owner's data run on a copy prepared by `scripts/prepare_test_copy.py`, on a port of their own, `--fake` for a test of the flow; before a test of what a model produces, say whether it goes through the Claude subscription or a key billed per call and what it should cost, and wait for 王愉超's go-ahead when it is billed per call (decision 8.11). How, and where the written record goes: `docs/04-维护手册.md`「在真实数据的副本上实测」.
- A block of work done in a separate session leaves a record in `docs/交付记录/`, as the `subsession-acceptance` skill says; the record names the acceptance command that was run and its result, so the next reader can rerun it instead of trusting the prose.
- Before stopping or restarting the backend on port 8000, run `python3 launchers/macos/count_active_jobs.py http://127.0.0.1:8000` and restart only when it prints `0` and `git status` shows no other session's uncommitted changes under `backend/` or `scripts/`; otherwise wait or test on another port. Why: `docs/04-维护手册.md`「重启服务」.
