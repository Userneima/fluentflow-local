# Installing HourNote for a user (instructions for agents)

The skill is named `hournote`. For an older release without `agent/skills/hournote/SKILL.md`, use its `agent/skills/fluentflow/` folder for the paths below. The MCP server remains `fluentflow-local`.

You are an agent (Claude Code, Codex, or similar) and the user asked you to install
HourNote: a local app that turns videos and recordings into transcripts and
notes. Do the whole install yourself. Nothing here needs the user's password, a click
in a system dialog, or an account; the cases that need a person are listed at the
end, and only those go to the user.

Tell the user once, before you start, that the install downloads about 8 GB and takes
15 to 30 minutes. On Windows, ask one question first (below, which drive); then work
without further questions about the install. On a new install, the two questions of
"First use" (what they want it for, and a video to start with) are asked while it runs.
Use ordinary chat for those questions, including in Codex. Skip the question picker
and the installation summary during this walk-through.

## Windows: ask which drive

The whole product (code, Python environment, data, FFmpeg, transcription models)
goes into one folder, `FluentFlow` (its name from before the rename to HourNote), on one drive. List the drives and their free space:

```powershell
Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | ForEach-Object { "{0} {1} GB free" -f $_.DeviceID, [math]::Floor($_.FreeSpace / 1GB) }
```

When there is more than one drive, ask the user which to install to, recommending the
one other than C: with the most free space (it needs about 10 GB). Pass the answer as
the folder: `D:\FluentFlow` for drive D, `"$env:USERPROFILE\FluentFlow"` for drive C
(PowerShell's spelling, in double quotes so it is expanded). With only
drive C, do not ask. The script never asks anything itself when an agent runs it: without
`FLUENTFLOW_INSTALL_DIR` it picks that same recommended drive and prints where it went.

## Run one command

macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/Userneima/fluentflow-local/main/install.sh | bash
```

Windows (PowerShell), with the folder from the question above:

```powershell
$env:FLUENTFLOW_INSTALL_DIR = "D:\FluentFlow"
powershell -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/Userneima/fluentflow-local/main/install.ps1 | iex"
```

When the user is in mainland China, or GitHub does not open, take the release from
npmmirror instead: download the package published with every release, unpack the install
script out of it and run it with that package's source as `FLUENTFLOW_INSTALL_SOURCE`, so
nothing is fetched from GitHub. npmmirror does not serve the scripts one file at a time
for an application such as this one (`/files/install.sh` answers 403); the package
tarball works.

macOS:

```bash
d=$(mktemp -d) && curl -fsSL https://registry.npmmirror.com/fluentflow-local/latest -o "$d/m.json" && curl -fsSL -o "$d/p.tgz" "$(plutil -extract dist.tarball raw -o - "$d/m.json")" && tar -xzf "$d/p.tgz" -C "$d" package && FLUENTFLOW_INSTALL_SOURCE="$d/package/source" bash "$d/package/install.sh" && rm -rf "$d"
```

Windows (PowerShell), with `$env:FLUENTFLOW_INSTALL_DIR` set first as above when the
folder is not the default:

```powershell
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$d = Join-Path $env:TEMP ("fluentflow-" + [guid]::NewGuid()); New-Item -ItemType Directory $d | Out-Null
$t = (Invoke-RestMethod "https://registry.npmmirror.com/fluentflow-local/latest").dist.tarball
Invoke-WebRequest $t -OutFile "$d\p.tgz"
tar -xzf "$d\p.tgz" -C "$d" package
$env:FLUENTFLOW_INSTALL_SOURCE = "$d\package\source"
iex (Get-Content "$d\package\install.ps1" -Raw -Encoding UTF8)
Remove-Item -Recurse -Force $d
```

Run it in the background and wait; it prints a `== step ==` line before each step.
macOS: it downloads the latest release into `~/fluentflow-local` and installs whatever
is missing into the app's data folder. Windows: it puts everything in the chosen folder
(`app` the code, `data` the tasks and downloaded tools, `models` the transcription
models, `downloads` videos fetched from links, `cache` download caches) and writes those
locations into `app\.env`; only Python, when the machine has none, is installed for the
user on drive C. Then it builds the interface, starts the transcription model (1.5 to
3 GB) downloading in the background (the install does not wait for it; a recording
submitted before it is done shows "正在下载转录模型" and carries on once it is), generates the agent access token into `.env`, starts the app at `http://127.0.0.1:8000`,
registers the MCP server `fluentflow-local` with Claude Code and Codex when their command
line tools are on this machine and with OpenCode when it is installed (only that one entry of
its `opencode.json` or existing `opencode.jsonc` is written, preserving JSONC comments. Invalid or ambiguous files are left alone and the lines to
add are printed), each told the port when it is not 8000, and checks that server. A Desktop
icon that cannot be made is only a warning; the install still registers the tools and starts
the service. For a missing or failed transcription model, check `get_status` and use `download_speech_model` to start or retry when requested. Every download has a source in
China: the script tries the original host for a few seconds and switches to the mirror
when it is unreachable or slow. Node.js, Windows' Python installer and FFmpeg, the speaker
models and the npm code package are checked against fixed checksums; pip packages and the
transcription model are taken by version only, and macOS's FFmpeg comes from
`ffmpeg.martin-riedl.de`, which has no mirror.

Success is exit code 0 and a last line starting with `✓` (Windows: "HourNote
is installed"). On failure the last lines say what went wrong and what to do; fix that
and run the same command again. It keeps what is already installed.

For OpenCode, check the connection in the same running instance after startup. An empty list from a fresh standalone process can be premature. If the skill is absent, use `get_status` and follow `first_use.guide_path` when onboarding is due.

On port changes keep existing scopes, approvals and environment settings. If an older bundle lacks the port helper or the entry cannot be verified, the installer leaves it intact and prints the FLUENTFLOW_API_BASE to set.

When none of `claude`, `codex` or `opencode` is found, the script prints the command to register
as an MCP server. When you are another agent (Gemini CLI, Cursor, or anything else that runs MCP
servers), register yourself as well, under the name `fluentflow-local`: the command is
`<code>/.venv/bin/python` (Windows `<code>\.venv\Scripts\python.exe`) with the one argument
`<code>/scripts/fluentflow_mcp_server.py`, plus the environment variable
`FLUENTFLOW_API_BASE=http://127.0.0.1:<port>` when the port is not 8000 (`<code>` is below, under
"First use"). In Gemini CLI that is
`gemini mcp add --scope user fluentflow-local "<code>/.venv/bin/python" "<code>/scripts/fluentflow_mcp_server.py"`,
with `-e FLUENTFLOW_API_BASE=http://127.0.0.1:<port>` after `--scope user` when the port is not 8000.
The installer links the skill only into Claude Code's and Codex's skill folders; anywhere else,
read `<code>/agent/skills/hournote/SKILL.md` when the user asks for HourNote work. The MCP server reads its access token from the repository `.env`,
so the registration carries no secret.

On Codex, one tool call is given up after 300 seconds. Tell the user, and add it only if
they agree, that one line under `[mcp_servers.fluentflow-local]` in `~/.codex/config.toml`
lets HourNote's waits run longer, so a long recording costs fewer turns of their Codex
allowance: `tool_timeout_sec = 900` (measured 2026-11-05: a single call then held 420
seconds without an extra turn). It changes nothing else.

## First use

A new install ends with the user's first real task, done in this same conversation:
do not ask them to restart or to open a new conversation. Below, `<code>` is where the
code lands: `~/fluentflow-local` on macOS, `<folder>\app` on Windows.

Ask nothing of this during the install when HourNote has been on this machine before:
the code folder already existed when you started (an update), or a task database is
left from an earlier install (an uninstall that kept the data): macOS
`~/Library/Application Support/FluentFlow/fluentflow_jobs.sqlite`, Windows
`<folder>\data\fluentflow_jobs.sqlite` or `%APPDATA%\FluentFlow\fluentflow_jobs.sqlite`,
or the settings file `fluentflow_config.json` in one of those folders already has
`"first_use"` with `"done": true`. Then decide after the install from `get_status` alone
(it also counts tasks an earlier install left in `%APPDATA%\FluentFlow`, which a
one-folder install does not read).

1. While the install runs in the background: as soon as
   `<code>/agent/skills/hournote/first-use.md` exists (the first step, getting the code,
   puts it there within a minute or two), read it and ask its question 1 (the six
   options), then question 2 (the material; with none at hand, any Douyin share link).
   Ask them one at a time, as plain messages with the guide's lines as written, and end
   your turn after each so the user can answer while the install runs. Keep the
   answers in this conversation; do not call any tool while the install is setting
   things up. The walk-through replaces the install report below: when the install
   finishes, say at most 「装好了。」 (versions, health checks, the token and the
   registrations only when the user asks or something failed). A user who skips the questions and gives a file or a link is not
   stopped: take it as a request for a note. If the file never appears (an older release
   than these instructions), skip the walk-through.
2. When the install has finished: read `<code>/agent/skills/hournote/SKILL.md` and call
   `get_status` from the command line (below). With `first_use.should_onboard=true`, use
   the answers already given in this conversation, even if status still shows empty
   fields. If a question is pending, wait for its reply without sending it again.
   If the user already supplied material, follow the guide’s shortcut to step 4.
   Otherwise ask only a missing question that has never been asked.
   Once the material is in hand, save the answers with one `record_first_use` (`need`, `material`) and go on from step 4 of
   `first-use.md`, every tool called from the command line. With `should_onboard=false`,
   or no `first_use` in the answer (an older release), there is no walk-through: material
   the user already gave is processed as an ordinary task, without the guide's lines.
3. When the command-line entry cannot reach the tools at all, step 3 of `first-use.md`
   says what to tell the user: open a new conversation and say 「带我用一次 HourNote」.

The guide's last line already tells the user how to use HourNote from now on; the
next section's points are for an install without the walk-through, and its command-line
instructions apply either way.

## Tell the user how to use it

Only for installs without a walk-through, say this in the user's language.
During a walk-through skip these bullets and use the command-line instructions below.

- HourNote is installed; later it opens from the Desktop icon. You do not need them
  to open it before you work: the tools start the service themselves, without opening
  a page.
- To get a note, give you (the agent) a video file or a Douyin, Bilibili or YouTube link,
  here or in any later conversation, or drop it into the app's page.
- You write the notes yourself, so no API key is needed. Entering a model key in the
  app's settings is optional; it is a fallback when you cannot complete the work or the user delegates it, and supports submissions made on the page.
- Questions asked on the editor page while watching (边看边问) need no key either: with
  no model on the machine they wait for you, and the page offers a sentence to hand you;
  answer them with `answer_recording_questions`. If the user would rather have them
  answered on the page directly, help them enter a key as below, never through the chat.

The MCP tools load when a conversation starts, so this conversation (the one that ran
the install) cannot call them yet; do not ask the user to restart or open a new
conversation for that. Read `agent/skills/hournote/SKILL.md` in the install folder (the
skill also loads only at a conversation's start), then run each tool from the command
line with the same names and arguments (quote the paths: a folder name may hold spaces):

```bash
"<code>/.venv/bin/python" "<code>/scripts/fluentflow_mcp_server.py" call get_task '{"task_id": "…"}'
```

On Windows, Windows PowerShell 5.1 drops the double quotes inside an argument it passes
to a program, so a JSON argument arrives broken: send the JSON on stdin with `-` instead,
after telling PowerShell to pipe UTF-8 (it pipes ASCII by default, which turns Chinese
into `?`), and start Python with the call operator `&`:

```powershell
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
'{"task_id": "…"}' | & "<folder>\app\.venv\Scripts\python.exe" "<folder>\app\scripts\fluentflow_mcp_server.py" call get_task -
& "<folder>\app\.venv\Scripts\python.exe" "<folder>\app\scripts\fluentflow_mcp_server.py" call get_status
```

`tools` lists every tool and `tools <name>` prints one with its arguments. It
prints the tool's JSON answer and exits 1 when the answer is `ok: false`. `wait_task`
holds up to its `timeout_seconds`, so give that command at least as long (in Claude Code
a 600000 ms command timeout). A command waits until its tool is done (no `still_working`
answer), so leave the slow HourNote-model calls (`writer="fluentflow"`) to the next
conversation. From the user's next conversation the tools are there
directly. When asked for a note: submit with `submit_local_media` (a recording or a subtitle file, by path) or
`submit_video_link` using the default `intelligence="agent"`; hand `agent_cut` to a subagent with a fresh context, which uses
`get_agent_cut_material`, `save_agent_cut` and `save_agent_cut_report`; when `wait_task` returns `agent_note` ready, the cut is
rendering and the note can start. Fetch `get_agent_note_material`, write and check the note
yourself (in a subagent with a fresh context), and `save_agent_note` with its `base_version`. When the material provides `study_topic`, pass the matching or newly chosen subject as `study_topic` to group short clips in the study queue. The web link form can bind a separate per-video CLI writer in Settings. That choice does not change MCP submissions. For a topic synthesis, use `topic_note` in the current conversation. A card supplies its run ID. Start a new run only when asked to publish to Feishu.
A note left half written (`get_task`'s `note_draft`) goes to a new subagent for the parts left.
Between `wait_task` calls say nothing; call it as a tool call of its own (not from a
script), and each call holds up to four minutes. On Codex spawn subagents with
`fork_turns="none"`, and start the cut's subagent only once `agent_cut` is waiting.
`skip_summary=true` leaves writing to you; it does not complete the user's request.
When the user only wants the transcript, submit with `cut=false`: nothing is cut and no cut waits for you. A recording of 30 minutes or less is not cut either (pass `cut=true` to cut it all the same); one of 15 minutes or less also gets a short note, which you write in the conversation itself.
Configured keys do not change these defaults. Only delegate with `intelligence="fluentflow"`
when you cannot do it, failed, or the user asks; explain which configured model pays.
`save_agent_note` never calls a checker unless you explicitly set `model_check=true`.
A recording is fetched and written in one go by
default; when it is too long for one go, fetch it with `small_parts=true` and save each
part as you write it. When a note lost content or the
user wants an earlier version, `过程文件/修改记录.md` beside the note says what each change
changed, `list_note_versions` shows every kept version with what
replaced it, `read_note_version` reads one, and `restore_note_version` (after the user
agrees) puts it back everywhere the note is kept. To fix a word or a sentence of a saved
note, `replace_note_text` changes that passage alone (named by its exact text, which must
occur once; several passages go in one call as `replacements`, and one that does not fit
changes none); `save_agent_note` is for handing back a note rewritten as a whole. In the delegated background flow HourNote corrects
misheard names and terms in the transcript from the subtitles in the picture and from the
series' word list (`HourNote 校正文档.md`; one named `FluentFlow 校正文档.md` from before the rename is read too); `list_transcript_corrections` (source
`subtitles` or `glossary`) shows each change, `revert_transcript_corrections` undoes it after the
user agrees, and `run_glossary_correction` runs the word-list step again on a finished task.
On agent submissions those corrections and the translation of English subtitles are the agent's:
once the task is done, `wait_task` names them, and `get_agent_correction_material` /
`save_agent_correction` hand over one page at a time and take the answer back, recorded and undone
like the background's.
When the user wants a review note (复习笔记, a second note reorganised by topic for learning
it again), `write_review_note` hands the agent the material to write it from the md the user
corrected and saves it beside the follow-along note, and `revise_review_note` changes it at their
word without starting over; with `writer="fluentflow"` HourNote's own model writes instead.
To fix or delete passages of a review note without handing it back whole, `replace_note_text`
with `note="review"` changes them in the md, leaving the user's own edits there alone.
`get_cut_report` shows what the cut removed and kept; `flip_cut_decision` (after the user
agrees) turns one decision around and renders the cut again. `stop_task_step` stops the
step a task is on, `cancel_task` cancels one still transcribing, and `resume_task` carries
a stopped task, or a step that failed, on from that step on the same task.

## Personal writing preferences

Follow `agent/skills/hournote/SKILL.md` for note feedback and preferences.
Propose only preferences supported by the user's feedback or edits and confirm
what future notes should do; an explicit "always do this" already counts.
Check one affected excerpt for wording or formatting, representative excerpts
for content selection or structure. Read `get_note_skill` and merge into that
version; `apply_note_rule` requires its `base_version`, recorded feedback and
honest verification evidence. A conflict requires rereading and merging.
Settings shows the current writing rules, their change history and undo; it
no longer extracts candidates or runs mandatory side-by-side comparisons.

An agent reads and changes the settings itself: `get_settings` / `update_settings` for
the ten options, `note_style` for the writing rules. A model Key never goes through the
conversation: have the user save it in the file `get_settings` names for that provider
(under the data folder's `keys/`), then `set_model_key` with `source="file:<that path>"`;
other files and other providers' variables are refused.

For section times or playback following, the current agent does the alignment too:
`get_agent_alignment_material` returns the tagged note and timed transcript. Read every
page with `next_offset` and the same `material_version`, judge the primary span and
other sources for each tagged section, then `save_agent_alignment` with that version,
the section rows and your actual model. No Claude installation, login or model key is
needed. Stale material must be read again. Only the table changes, not the note or files.
Agent-written notes and tasks handed to an agent do not trigger background Claude alignment.

## Updating

When the user asks you to update HourNote, or the page says a new version is out
(`http://127.0.0.1:8000/release-check` answers `"update_available": true`; its
`update_command` is the exact command for this copy, and the page shows it with a copy
button), run the install command again (on Windows: the same `FLUENTFLOW_INSTALL_DIR`), from
a directory outside the install. When the folder is not passed, the installer asks the
running service where its code is and updates that copy, so an install in a folder the user
chose is not joined by a second copy in the default place. That works only while the service
is running on the port the installer checks (default 8000). For custom locations pass `FLUENTFLOW_INSTALL_DIR` or use `update_command`, which includes the current port and uses the bundled installer with npmmirror support if fetching the script from GitHub fails. A service answering from a git
checkout is not taken over: the installer says so and installs the release into the default
place. It sees the install, downloads the newest release beside it, keeps
`.env`, the tasks, settings and models, stops the service, swaps the code in, adds what the
new version needs (packages, speaker models, the transcription model) and starts it again.
If any of that fails, it puts the previous version back, starts it again and says so. It
also refuses, changing nothing, when a data, download or model location is inside the code
folder (a relative path counts) or cannot be read for sure; the message names the setting,
and the user decides where to move it. It refuses while tasks
are being processed: wait for them, or set `FLUENTFLOW_UPDATE_FORCE=1` after the user agrees
(interrupted tasks carry on after the restart). An update that was interrupted or lost power
part way leaves the previous version beside the install, or a half-written copy without the
update's marker; the next run puts the previous version back when the code folder is missing,
and stops and names the half-written copy rather than deleting it — tell the user, and delete
that copy only with their word. A git checkout is not updated by it; there, `git pull` and run
the setup script.

## Starting, checking and stopping the service

The service runs in the background and does not belong to any window or shell, yours
included, so it keeps running after your command ends. To check it, ask
`http://127.0.0.1:8000/health` (a JSON answer with `"edition":"local"` means it is up).

You do not have to start it first. The MCP tools answer only while it runs, and they
start it themselves: when a tool is called and nothing answers on this machine, the
MCP server starts the launcher in the background — no terminal window, no browser page
— waits up to 90 seconds for `/health` to report the local edition, then carries on
with the call. Its output is in `~/Library/Logs/FluentFlow/mcp-autostart.log` on macOS
and `%LOCALAPPDATA%\FluentFlow\Logs\mcp-autostart.log` on Windows; a start that does
not come up says so, with the last lines of that log, so read them rather than guessing.
Two calls arriving together start one service. Nothing is started or stopped when the
port is already answered by something else (the hosted edition, another program): that
error is unchanged. Never kill a process to make room. While an update is running (the
installer keeps a `<install folder>.fluentflow-updating` file beside the install), a
tool answers `code=updating`, "being updated, try again in a few minutes": say that to
the user and call again later, rather than starting anything from a half-built tree.
It also starts nothing when the port it would use (the environment, then the repository
`.env`, then 8000 — what the launcher reads) is not the port this client was told to
use: the error names both ports, and the fix is to point `FLUENTFLOW_API_BASE` at that
port or put `FLUENTFLOW_LOCAL_PORT` back and restart. A call whose connection dropped
after it was sent comes back as `result_unknown` instead of being repeated: check
`list_tasks` before retrying, or a second task is made. `FLUENTFLOW_MCP_AUTOSTART=0`
turns the automatic start off, for a user who runs the service themselves.

To start it by hand (for example with the automatic start off), use the launcher with
the page turned off, in the background, and wait for the health answer:

- macOS: `FLUENTFLOW_OPEN_PAGE=0 nohup ~/fluentflow-local/launchers/macos/FluentFlowLocal.command >>~/Library/Logs/FluentFlow/local-launcher.log 2>&1 </dev/null &`
  (the Desktop app also starts it, but it opens a browser page: use it when the user
  wants to see HourNote, not when you only need the service)
- Windows: `$env:FLUENTFLOW_OPEN_PAGE = "0"; powershell -NoProfile -ExecutionPolicy Bypass -File <folder>\app\launchers\windows\FluentFlowLocal.ps1`
  (it checks the environment, rebuilds a broken Python environment by itself, starts
  the service in the background and exits)

Do not start uvicorn yourself in a shell of yours: when that shell is closed or
reclaimed, the service goes with it. To stop it on Windows:
`launchers\windows\stop-local.ps1 -Yes`. On macOS, first make sure HourNote is what
answers (`/health` shows `"edition":"local"`), then stop only the process listening on its
port (8000, or `FLUENTFLOW_LOCAL_PORT` in `.env`): `kill $(lsof -nP -iTCP:8000 -sTCP:LISTEN -t)`.
Logs: macOS `~/Library/Logs/FluentFlow/local.log`,
Windows `%LOCALAPPDATA%\FluentFlow\Logs\local.log`.

## Uninstalling

When the user asks you to remove HourNote, run the uninstaller inside the install
(macOS `~/fluentflow-local`; Windows `<folder>\app`, for example `D:\FluentFlow\app`).
Look first, then delete:

macOS:

```bash
bash ~/fluentflow-local/launchers/macos/uninstall-local.sh --all --dry-run
```

Windows:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File D:\FluentFlow\app\launchers\windows\uninstall-local.ps1 -All -DryRun
```

Run it from a directory outside the install (your home folder, for example): Windows
cannot remove a folder a shell is standing in. The dry run lists what would go, with
sizes, and deletes nothing. Show the user that
list and ask one thing: whether their task data (history, transcripts, notes, media, and
on Windows the videos downloaded from links) goes too. It cannot be recovered. Then run
the same command without `--dry-run` / `-DryRun`, adding `--yes` / `-Yes`:

- keep the data: `--models --yes` (Windows `-Models -Yes`)
- remove everything: `--all --yes` (Windows `-All -Yes`)

It stops the running service, removes the program (for an install from these
instructions, the code folder itself, and the copy a failed update kept beside it), the downloaded FFmpeg and Node.js, the Desktop
icon, the logs and the agent skill, and unregisters `fluentflow-local` from Claude Code,
Codex and OpenCode (only an entry that points at this install, and under the scope it was registered
in; Codex's config is read from `CODEX_HOME` when that is set; OpenCode's other servers and
settings are kept). On Windows with `-All`, the
`FluentFlow` folder is gone afterwards, also when the folder was moved to another drive since
it was installed. When the data folder also holds files HourNote
does not recognise, only HourNote's own are removed and the rest are listed, in the dry
run too, and also when there was nothing else to delete: show the user that list, and do not
delete those files yourself. A copy of the code
folder the user made (`app.old`, for example) is left alone. It leaves Python and anything that was on the
machine before. Tell the user what was removed and what is left (the last lines say).
The MCP tools disappear from your next conversation.

## Only these need the user

- **Not enough disk space** (a step fails with "No space left on device"; the install
  needs about 8 GB free): ask the user to free space, then run the command again.
- **No network access to GitHub, PyPI, npm and their mirrors**: ask the user to connect
  a network or a proxy, then run the command again. Once running, the current Mac
  installer uses the system HTTPS proxy or, if disabled, the HTTP proxy when no
  HTTP(S) proxy environment variable is set. This cannot help the initial fetch of
  the installer itself.
- **Windows without winget, when Python or FFmpeg could not be downloaded** (the script
  says so): ask the user to install "App Installer" from the Microsoft Store.
- **Videos that need a login** (some Bilibili and YouTube links): the user chooses a
  browser in the app's settings whose login HourNote may reuse.
  YouTube verification opens manually from Records unless the user opts into
  automatic opening under Getting material. Only the user can complete it.

When the user explicitly skips a failed task, call `dismiss_problem(task_id)` to close the problem without retrying or deleting the task. Use `dismissed=false` to reopen it.
