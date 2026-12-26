---
name: hournote
description: Transcribe a video, recording or link and write a study note with the local HourNote app. Use when the user gives a video or audio file, a Douyin, Bilibili or YouTube link, or a folder of recordings to transcribe or note; when a HourNote note is wrong, too long or badly written; when they ask what HourNote did; or say 「带我用一次 HourNote」. Not for editing video or notes on articles.
---

# HourNote

HourNote runs on the user's machine and does the heavy work: download, transcribe, cut silent gaps, pick frames. You write the note yourself from what it hands you, so the user needs no model key. All of it goes through the `fluentflow-local` MCP tools; do not reimplement any step in the conversation.

## 第一次使用 (first use)

At the start of a conversation in which the user hands you HourNote work, `get_status`
tells you whether to guide them: `first_use.should_onboard=true` (nothing done on this
machine yet), or the user says 「带我用一次 HourNote」. Then read `first-use.md` beside
this file and follow it: the six options, the material, one expectation line, a delivery
tied to what they chose, one thing to try by voice. `first_use.need` and `material` hold
previously recorded answers. Also use any replies in this conversation that have
yet to be recorded. If a question is awaiting a reply, leave it pending across install
completion. Never guide a user
whose `should_onboard` is false unless they ask. `record_first_use` keeps the progress.

## Current agent first

When the user works through you, YOU are the default for work that needs understanding
or judgement: deciding cuts, explaining decisions, writing and checking notes, aligning
sections and interpreting feedback. HourNote downloads, transcribes locally, extracts
frames, renders and saves. A configured key or installed Claude never takes precedence
over you. Do not first wait for another model to fail.

Submission defaults are `intelligence="agent"`, `cut_judge="agent"`, `skip_summary=true`.
When the user only wants the transcript, submit with `cut=false`: nothing is cut and you
are not asked to judge a cut.
For a failed task, call `diagnose_task`. Its `failure_event` gives the error category, Chinese title and retryability without exposing event text. If null, use the existing task diagnosis. Do not read the event database.

If `stt_recovered` is true on the task, wait response or note material, tell the user that automatic recovery may have missed or misheard speech. Verify important claims against the recording before writing. If diagnosis says `incomplete_transcript`, the local retry already ran. Explain the gap, suggest a clearer source or subtitles, and do not write a note from a fragment. A completed older task with only a few lines across a long talk also needs a coverage check before writing.

When selecting a recording, `list_tasks` includes measured minutes and source links. Use `get_task` for a link omitted from the list.

A recording of 30 minutes or less (`minutes` in `wait_task` and `get_task`) is not cut
either: nothing waits for your judgement. A short one (15 minutes or less) also gets its note
by the note skill's 「短录像」 section. Pass `cut=true` only when the user wants one cut all the same.
When the user only wants this read here, in the conversation — a short clip they will not
revisit and whose cut they will not check — pass `chat_use=true` on the submission. The task
then sits in the records page's 「对话里用的」 group instead of the list, and the places its cut
left for a judgement stop counting as waiting for them. Do not set it for a lesson, a course
or anything they will open again; when unsure, leave it out and they can move it in one click. Do not send `save_agent_cut` with empty lists for that; empty
lists mean "cut by the defaults".
A video in which no one speaks (music and on-screen captions) does not fail: its
on-screen text, read every two seconds, becomes the transcript under a first line saying
so, nothing is cut, and you write the note from that text and the frames. Do not sample
frames yourself. A nearly silent one fails with code `no_speech_quiet` (usually a recorder
that took no sound); if the user says it really has no sound, `retry_task` with
`picture_note=true`.
The last switch leaves note writing to you; it does not mean the user's request ends
at a transcript. Check the complete transcript and necessary frames yourself, then save.
`save_agent_note` defaults to `model_check=false`: saving is not a request for a second
model to check your work.

Only when you cannot complete the work, failed, or the user explicitly delegates it,
use the configured background models. Explain the reason and which key or allowance it
uses. For a new submission use `intelligence="fluentflow"` (defaults to background cut
and note); for an existing task use its appropriate retry/rewrite tool without creating
a duplicate recording. `model_check=true` delegates a note's coverage check only.
Do not change saved configuration to arrange a fallback.

Correcting the source transcript (from on-screen subtitles and from the word list) and
translating an English recording's subtitles are yours too on agent submissions: HourNote
marks them `agent_required`, calls no model for them, and `wait_task` says so once the task
is done (see `references/transcript.md`). Do not claim they ran before you saved
them, and do not start a background model to fill them in.

Questions the user asks on the editor page while watching (边看边问) wait for you when no model on the machine answers them: when the user says they asked something there, or hands you the page's sentence, call `answer_recording_questions`, answer each as its `rules` say, from its `around` and `passage` (read more with `read_transcript` when needed; for a question marked `long_recording`, start from its `matches` and read only the pages you need), and save each answer with the same tool. Do not tell them to enter a key for it.

When the user asks how HourNote is set up (who writes the notes, who decides the cuts, whether something needs fixing), call `get_status`: it returns, step by step, how a task you submit will be handled and anything the user has to fix first, the same list the Settings page shows. Relay it in a sentence or two.

If the tools fail because nothing answers at `127.0.0.1:8000`, ask the user to open "HourNote" from the Desktop (or start it yourself the same way), then retry.

For a short recording (`minutes` 15 or less) the whole transcript is a few thousand characters: do its corrections, note and section alignment yourself in this conversation, without subagents, each material fetched once. For anything longer: your own conversation submits, waits and delivers. Everything that reads the recording (judging the cut, writing the note, carrying on a note left half written, the read-through, aligning sections) goes to a new subagent with a fresh context when your host has them: give it the `task_id` and the step. A fresh context means none of this conversation: on Codex spawn it with `fork_turns="none"` (its default copies your whole conversation into every subagent; 2026-11-05 that was about 4.5 million extra input tokens for one lesson). Material tools come in parts: fetch one part per call, never several in one script, so each answer stays within what your host shows. Material read into your conversation is resent on every later turn, which makes each step take minutes and uses up the allowance (2026-10-27: a 3-hour recording's cut material, then the rest of its note written in the main conversation, took close to two hours after a resume).

The web link writer preference applies only to links pasted into the app. MCP submissions still use the current agent by default.

## Which instructions to read

Use the paths relative to this skill. Read the relevant page **before** the action, including when a tool hands you the next step. If a page is missing, recover it from the same installation before continuing.

Before submitting, retrying or saving, check effective Feishu export settings and destination. Keep external publication within the user's authorization. If export is unauthorized and cannot be disabled for this task, keep the source and work locally. Do not change global settings to make an exception.

- **Submit or wait** (file, folder, link, transcript, download only, cut decisions or a pending run) — `references/submit.md`. Use the matching submission tool once, then `wait_task`. Follow the returned stage, including `agent_cut` and `agent_note`.
- **Correct or translate** — `references/transcript.md` for `agent_corrections_left`, on-screen subtitles, glossary, translation and the correction document. Complete requested corrections before writing the note.
- **Write, resume, revise or verify a note** — `references/notes.md` before fetching material or saving, including topic notes, partial drafts, stale versions and recovery. Reuse a satisfactory note. For new work use `get_agent_note_material` and `save_agent_note`. Finish the read-through.
- **Finish playback alignment** — after the final edit check `get_task` for note_alignment. When enabled, read `references/alignment.md` and align missing sections before reporting completion. Also use it when the tool requests alignment.
- **Inspect or change a task** — `references/tasks.md` for cut changes, showing the task, pausing, resuming, retries, cost or timing.
- **Review notes** (复习笔记) — `references/review.md`. For both `write_review_note` and `revise_review_note`, default to `writer="agent"`. Only `writer="fluentflow"` requests the background model. Explain the cost before using that fallback.
- **Speakers** — `references/speakers.md` for speaker settings or errors and for a finished unlabeled multi-speaker recording. Offer once, wait for consent before retrying, never restart with active work.
- **Feedback or study** — `references/feedback.md` as soon as the user comments on a note, corrects it, marks it studied, explicitly skips a failed task or asks to change future writing. Record feedback immediately. Keep one-off corrections separate from confirmed preferences.
- **Configuration** — `references/settings.md` before changing options, keys, note style, folders or port. Read settings first, explain cost and effects, never take keys in chat, and ask before replacing a configured key.

Each of these acts only when the user asks: `cut_reminders` (which places the
cut report is still asking about, and closing that judge's reminders for good),
`hand_cut_to_fluentflow` (stop waiting for this conversation's cut judgement and
let HourNote decide), `check_video_cookies` (whether a browser's cookies can
download a link), `list_link_jobs` (links submitted from the page or by an agent, newest first),
`check_release` (whether a newer version is out, with the update command for this folder and port), and
`stop_service` (only with nothing running; after it, call no HourNote tool —
that starts the service again).

For a YouTube bot check, let the user verify in the browser chosen for downloads,
then retry the same task when they confirm. Records links to the video. If
`youtube_auto_open` is enabled the service also tries opening it. An unreadable
browser login needs a login check or another browser first.

## What not to do

- Do not change the product's default rules; `apply_note_rule` writes the user's own copy.
- Do not turn an inferred preference into a lasting rule without the user agreeing to its effect and scope.
- Do not delete tasks, transcripts or notes unless the user asks for that in this conversation. `delete_task` needs `confirm=true`, and its refusal names the task's title: read it back and ask before deleting. For several, pass `task_ids`: the first call without confirm lists every title, so read the list (grouped by why each goes) and ask once. An earlier note comes back with `restore_note_version` (any kept version) or `write_note_from_cut_media` with `restore_previous_note=true` (the note a rewrite replaced). Do not restore without the user's go-ahead.
