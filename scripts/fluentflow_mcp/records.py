"""Tools that manage the records and read a task's own material: delete one or
several (only with the user's word), pin it, the restart-interrupted list and its
acknowledgement, the transcript in pages, the processing events, the note
writer's progress, and a folder of recordings submitted in one call.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from backend.core.task_intelligence import agent_options

from . import core
from .core import _options, tool
from .submit import _CUT_JUDGE_SCHEMA, _CUT_SCHEMA, _INTELLIGENCE_SCHEMA, _SPEAKER_DIARIZATION_SCHEMA


@tool(
    description=("Delete task records and the copies FluentFlow keeps for them in its own data "
        "folder (its stored source copy, artifacts such as the compressed copy, transcript files, "
        "edited transcripts, link downloads). It does not touch the user's own recording, the output "
        "folder beside it (note md and PDF, cut video) or the Feishu document: those stay, exactly as "
        "the page's delete leaves them. Irreversible for the record: nothing brings it back. Only the "
        "user decides this. Give task_id for one, or task_ids for several at once. Call first without "
        "confirm: nothing is deleted, and the answer (code confirm_required) lists each task's title. "
        "Read those titles to the user and wait for a yes — 「要删的是《…》吗？」, or for several, the "
        "list grouped by why each goes — then call again with confirm=true and the same ids. The answer "
        "says deleted (ids) and failed (each with its title, code and error): a task still queued or "
        "working is refused (code running, or busy while a step is on it); stop it with "
        "stop_task_step, or cancel_task, first."),
    input_schema={
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "task_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 200,
                         "description": "Several at once, instead of task_id."},
            "confirm": {
                "type": "boolean",
                "description": "true only after the user agreed to these exact titles being deleted.",
            },
            "api_base": {"type": "string"},
        },
        "required": ["confirm"],
    },
)
def delete_task(
    task_id: str | None = None,
    confirm: bool = False,
    api_base: str | None = None,
    client_id: str | None = None,
    task_ids: list[str] | None = None,
) -> dict[str, Any]:
    ids = list(dict.fromkeys(str(item).strip() for item in (task_ids or []) if str(item).strip()))
    if task_id and not ids:
        return _delete_one(task_id, confirm, api_base, client_id)
    if task_id:
        ids = list(dict.fromkeys([str(task_id).strip(), *ids]))
    if not ids:
        return {"ok": False, "code": "no_task", "error": "Give task_id, or task_ids for several."}
    # The service deletes one task per request; each answer is kept whole, so a
    # refusal or a running task does not stop the others or hide which one it was.
    answers = []
    for item in ids:
        answer = _delete_one(item, confirm, api_base, client_id)
        # Nothing answered (the service is down and would not start): say so
        # once, instead of trying to start it again for every id.
        if answer.get("ok") is False and answer.get("status") is None:
            return {**answer, "deleted": [item for item, done in answers if confirm is True and done.get("ok") is not False]}
        answers.append((item, answer))
    if confirm is not True:
        return {
            "ok": False, "code": "confirm_required", "deleted": [],
            "tasks": [{"task_id": item, "title": answer.get("title"),
                       **({} if answer.get("code") == "confirm_required" else {"code": answer.get("code"), "error": answer.get("error")})}
                      for item, answer in answers],
            "message": "Nothing deleted. Read these titles to the user, and call again with confirm=true once they say yes.",
        }
    deleted = [item for item, answer in answers if answer.get("ok") is not False]
    failed = [{"task_id": item, "title": answer.get("title") or _title_of(item, api_base, client_id),
               "code": answer.get("code"), "error": answer.get("error")}
              for item, answer in answers if answer.get("ok") is False]
    return {"ok": not failed, "deleted": deleted, "failed": failed}


def _title_of(task_id: str, api_base: str | None, client_id: str | None) -> str | None:
    """A refusal such as running does not name the task; ask without confirm,
    which deletes nothing and answers with the title."""
    return _delete_one(task_id, False, api_base, client_id).get("title")


def _delete_one(task_id: str, confirm: bool, api_base: str | None, client_id: str | None) -> dict[str, Any]:
    return core._agent_request(
        "POST", f"/agent/v1/tasks/{task_id}/delete",
        api_base=api_base, client_id=client_id, payload={"confirm": confirm is True},
    )


@tool(
    description=("Set aside a failed task after the user says to skip it (不管了). "
                 "Check list_tasks with problem=true first. This hides its problem, never deletes "
                 "or marks a note studied. Use dismissed=false to put it back."),
    input_schema={
        "type": "object",
        "properties": {"task_id": {"type": "string"}, "dismissed": {"type": "boolean", "default": True}},
        "required": ["task_id"],
    },
)
def dismiss_problem(
    task_id: str, dismissed: bool = True, api_base: str | None = None, client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "POST", f"/agent/v1/tasks/{task_id}/problem-dismissed",
        api_base=api_base, client_id=client_id, payload={"dismissed": dismissed},
    )


@tool(
    description=("Pin a record to the top of the records list (置顶), or take the pin back with "
        "pinned=false. The pinned ones read 正在学 on the page and sit under the live tasks; the order is "
        "the page's own. Marking a note 学完了 (mark_studied) takes its pin away by itself, so do not pin "
        "one back afterwards unless the user asks. Returns pinned (whether it is pinned now), pinned_at "
        "(when, null when not) and the task. Say what you did — 「置顶了《…》」."),
    input_schema={
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "pinned": {"type": "boolean", "default": True, "description": "false unpins."},
            "api_base": {"type": "string"},
        },
        "required": ["task_id"],
    },
)
def pin_task(
    task_id: str,
    pinned: bool = True,
    api_base: str | None = None,
    client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "POST", f"/agent/v1/tasks/{task_id}/pin",
        api_base=api_base, client_id=client_id, payload={"pinned": bool(pinned)},
    )


@tool(
    description=("List the tasks the last FluentFlow service restart cut off and nobody has been told "
        "about yet. Each has task_id, title, filename, source_type, started (whether it was running at "
        "the time), interrupted_at, retryable, and original_path or source_link for the ones that cannot "
        "be re-run (the user has to point at the recording or paste the link again). Tell the user each "
        "one in their words — 「昨天那条《…》在处理中被重启打断了」 — and ask whether to redo it "
        "(retry_task, or resume_task for the ones FluentFlow kept the source of) or leave it. Once they "
        "have answered, call ack_interruptions for these task_ids, or the page and the next conversation "
        "keep asking."),
    input_schema={
        "type": "object",
        "properties": {"api_base": {"type": "string"}},
    },
)
def list_interrupted(api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request("GET", "/agent/v1/interrupted", api_base=api_base, client_id=client_id)


@tool(
    description=("Record that the user has seen these restart interruptions, so the page stops showing "
        "them and no other conversation asks again. Call it only after the user answered about each one; "
        "pass the task_ids you just told them about (list_interrupted returns them). Returns acknowledged, "
        "the ids that changed; one they had already closed is simply absent."),
    input_schema={
        "type": "object",
        "properties": {
            "task_ids": {"type": "array", "items": {"type": "string"}},
            "api_base": {"type": "string"},
        },
        "required": ["task_ids"],
    },
)
def ack_interruptions(
    task_ids: list[str],
    api_base: str | None = None,
    client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "POST", "/agent/v1/interrupted/ack",
        api_base=api_base, client_id=client_id, payload={"task_ids": [str(item) for item in task_ids or []]},
    )


@tool(
    description=("Read a task's transcript, the copy its note is written from (the corrected one when "
        "there is one, with 「说话人 A：」 labels when speakers were told apart). A long recording comes in "
        "pages: part is 1-based, the answer says total_parts, next_part (null on the last) and the "
        "stretch's starts_at/ends_at, so read page by page from 1 — joining the pages with a newline "
        "in order is the whole transcript (a transcript with speaker labels repeats its short reading "
        "rule at the top of each page). Use it to quote what was said, to check what a note left out, or to find where "
        "a topic was discussed; writing a note still goes through get_agent_note_material, which hands "
        "over the frames as well. Code no_transcript when FluentFlow holds no transcript for this task yet."),
    input_schema={
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "part": {"type": "integer", "default": 1, "minimum": 1},
            "api_base": {"type": "string"},
        },
        "required": ["task_id"],
    },
    meta={"anthropic/maxResultSizeChars": 200_000},
)
def read_transcript(
    task_id: str,
    part: int = 1,
    api_base: str | None = None,
    client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "GET", f"/agent/v1/tasks/{task_id}/transcript?" + urlencode({"part": int(part or 1)}),
        api_base=api_base, client_id=client_id,
    )


@tool(
    description=("Read a task's processing events, oldest first: what happened, when (at), which stage, "
        "how long it took (seconds), whether it worked (ok) and why it failed (error). That is what "
        "answers 「卡在哪、什么时候断的」 when the task failed or a step ended oddly, alongside get_task's "
        "activity (the steps and their Chinese names). For agent cut decisions, see get_task agent_cut "
        "and get_task_package step_timings, not the event log. One page of up to 200 events comes back; "
        "next_offset says where the next page starts (null on the last) and count is how many the task "
        "has — pass next_offset as offset to read on. Read-only; nothing changes."),
    input_schema={
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "offset": {"type": "integer", "default": 0, "minimum": 0},
            "api_base": {"type": "string"},
        },
        "required": ["task_id"],
    },
    meta={"anthropic/maxResultSizeChars": 200_000},
)
def task_events(
    task_id: str,
    offset: int = 0,
    api_base: str | None = None,
    client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "GET", f"/agent/v1/tasks/{task_id}/events?" + urlencode({"offset": int(offset or 0)}),
        api_base=api_base, client_id=client_id,
    )


@tool(
    description=("How far FluentFlow's own note writer has got on a task: the stage, the chapters and "
        "which are written, parts read/written, written_chars so far, and draft — the text written so "
        "far, one page of up to 20,000 characters; draft_chars is its whole length and next_part (null "
        "on the last) is where to go on with part. progress is null when no writer is on it now — the "
        "note is done, failed, or being written by you. Use it to tell the user where the writing is, "
        "not to write the note yourself: your own writing goes through get_agent_note_material and "
        "save_agent_note."),
    input_schema={
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "part": {"type": "integer", "default": 1, "minimum": 1},
            "api_base": {"type": "string"},
        },
        "required": ["task_id"],
    },
    meta={"anthropic/maxResultSizeChars": 200_000},
)
def note_progress(
    task_id: str,
    part: int = 1,
    api_base: str | None = None,
    client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "GET", f"/agent/v1/tasks/{task_id}/note-progress?" + urlencode({"part": int(part or 1)}),
        api_base=api_base, client_id=client_id,
    )


@tool(
    description=("Submit every recording in a folder on this machine in one call, one task per file. "
        "Use it when the user says 把这个文件夹里的录像都做了 / hands over a folder of lessons; for one "
        "file use submit_local_media. One level only (no subfolders), at most 30 files; files already cut "
        "by FluentFlow, other file types and hidden files are skipped and counted. Each recording is read "
        "where it is, so its outputs land beside it. A file already queued or running from this path is "
        "answered with that task_id and status duplicate_of_active instead of being started twice; a "
        "failed or finished one is submitted again. Report queued_count, duplicate_count and rejected_count. The answer lists tasks: filename, status, task_id or "
        "reason for each — tell the user which ones did not start and why rather than only the count. "
        "Options apply to every file, as in submit_local_media; title applies only when the folder "
        "holds one recording (a batch would give every task the same name). Follow each task_id with "
        "wait_task."),
    input_schema={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Absolute path of the folder."},
            "skip_summary": {"type": "boolean", "default": True},
            "intelligence": _INTELLIGENCE_SCHEMA,
            "note_mode": {"type": "string", "description": "Only used when a text model writes the note."},
            "prompt_preset": {"type": "string", "description": "A label recorded with the note."},
            "system_prompt": {"type": "string", "description": "Instructions for the note."},
            "stt_model": {"type": "string"},
            "speaker_diarization": _SPEAKER_DIARIZATION_SCHEMA,
            "cut_judge": _CUT_JUDGE_SCHEMA,
            "cut": _CUT_SCHEMA,
            "api_base": {"type": "string"},
        },
        "required": ["path"],
    },
)
def submit_local_folder(
    path: str,
    skip_summary: bool | None = None,
    note_mode: str | None = None,
    prompt_preset: str | None = None,
    stt_model: str | None = None,
    speaker_diarization: bool | None = None,
    system_prompt: str | None = None,
    cut_judge: str | None = None,
    cut: bool | None = None,
    intelligence: str = "agent",
    api_base: str | None = None,
    client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "POST", "/agent/v1/tasks/local-folder",
        api_base=api_base, client_id=client_id,
        payload={
            "path": path,
            "options": agent_options(_options(
                intelligence=intelligence,
                cut_judge=cut_judge,
                cut=None if cut is None else ("true" if cut else "false"),
                skip_summary=None if skip_summary is None else ("true" if skip_summary else "false"),
                note_mode=note_mode,
                prompt_preset=prompt_preset,
                system_prompt=system_prompt,
                stt_model=stt_model,
                speaker_diarization=None if speaker_diarization is None else ("true" if speaker_diarization else "false"),
            )),
        },
        timeout=60,
    )
