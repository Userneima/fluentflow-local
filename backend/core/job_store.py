"""SQLite-backed task and result persistence for FluentFlow."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.core.runtime_paths import default_job_db_path
from backend.core.sqlite_connection import sqlite_connection
from backend.core.result_schema import content_versions, LEGACY_SEGMENT_KEYS, normalize_result_for_read, normalize_result_for_storage
from backend.core.title_display import display_title_for_user

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = default_job_db_path()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    task_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL,
    client_id TEXT,
    stage TEXT,
    progress REAL,
    source_type TEXT,
    source_filename TEXT,
    source_file_size_mb REAL,
    summary_status TEXT,
    error_reason TEXT,
    result_json TEXT,
    metadata_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_updated_at ON jobs(updated_at);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE TABLE IF NOT EXISTS job_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    step_key TEXT NOT NULL UNIQUE,
    step_type TEXT NOT NULL,
    status TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    run_after_at TEXT,
    locked_at TEXT,
    lock_id TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 1,
    input_json TEXT,
    result_json TEXT,
    error_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_job_steps_status_priority ON job_steps(status, priority, id);
CREATE INDEX IF NOT EXISTS idx_job_steps_task ON job_steps(task_id, id);
CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    task_id TEXT,
    step TEXT,
    item TEXT,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    billing TEXT NOT NULL,
    input_tokens INTEGER,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER,
    duration_ms INTEGER,
    ok INTEGER NOT NULL,
    error TEXT,
    reported_cost_usd REAL
);
CREATE INDEX IF NOT EXISTS idx_model_calls_task ON model_calls(task_id, id);
CREATE TABLE IF NOT EXISTS model_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    task_id TEXT NOT NULL,
    step TEXT NOT NULL,
    request_key TEXT NOT NULL,
    answer TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_model_answers_task ON model_answers(task_id, step, request_key, id);
CREATE TABLE IF NOT EXISTS note_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    task_id TEXT NOT NULL,
    question TEXT NOT NULL,
    at_seconds REAL,
    passage TEXT,
    passage_at INTEGER,
    answer TEXT NOT NULL,
    model TEXT
);
CREATE INDEX IF NOT EXISTS idx_note_questions_task ON note_questions(task_id, id);
"""


def now_iso() -> str:
    """The time as every record here stamps it."""
    return _now_iso()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _json_dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


_STAMP_LOCK = threading.Lock()
_LAST_STAMP = 0


def _list_stamp() -> int:
    """A ``list_result_at`` that never repeats in this process. Windows clocks
    tick about every 15 ms, and two writes of one task inside a tick would get
    the same stamp; the stale-part trigger would then clear the part the second
    write just made."""
    global _LAST_STAMP
    with _STAMP_LOCK:
        _LAST_STAMP = max(time.time_ns(), _LAST_STAMP + 1)
        return _LAST_STAMP


def _stored_result(result: dict[str, Any] | None) -> tuple[str | None, str | None, int]:
    """A result as it is written: its JSON, the part a list row reads of it
    (``list_result_json``) and when that part was made (``list_result_at``)."""
    normalized = normalize_result_for_storage(result)
    text = _json_dumps(normalized)
    return text, _list_part_json(normalized, text), _list_stamp()


# The part of a result a list row reads (``_result_summary``, and what
# ``normalize_result_for_read`` derives it from), kept beside the result in
# ``list_result_json`` when the result is written. The records page's whole
# list read every result for it: 94 MB on 303 tasks, half a second on an idle
# machine and over ten while it transcribed; this part is about 3 MB
# (2026-11-26, decision 6.97). ``tests/test_job_list_part.py`` checks a row
# read from it equals one read from the result, and that every key
# ``_result_summary`` reads is here.
_LIST_RESULT_KEYS = (
    "task_id", "status", "filename", "raw_title", "display_title", "audio_duration_seconds",
    "stt_elapsed_seconds", "stt_realtime_factor", "stt_provider", "stt_provider_label", "stt_model",
    "stt_speed", "stt_language", "detected_language", "source_language", "subtitle_mode",
    "translation_status", "translation_error", "summary_status", "summary_error", "summary_skipped",
    "download_only", "downloaded_file", "note_declined", "summary_skipped_reason", "summary_markdown", "summary_chars",
    "transcript_text_preview", "artifacts", "transcript_media", "summary_written_from",
    "note_written_by", "note_fallback_reason", "feishu_doc_url", "lark_error", "source_fingerprint",
    "playback_audio_available", "source_file_available", "requested_note_mode", "resolved_note_mode",
    "note_mode_chunk_count", "note_mode_segment_count", "note_mode_evidence_count",
    "note_mode_chapter_count", "note_mode_important_evidence_count",
    "note_mode_covered_important_evidence_count", "note_mode_coverage_missing_count",
    "note_mode_plan_reason", "note_mode_plan_confidence", "note_mode_plan_warnings",
    "note_mode_plan_provider", "note_mode_plan_model", "note_mode_plan_fallback", "note_mode_plan_error",
    "note_mode_plan_selected_mode", "prompt_preset", "prompt_preset_label", "imported_from_local_history",
    "result_schema_version",
)
# The objects a row reads a part of, and that part.
_LIST_RESULT_PARTS: dict[str, tuple[str, ...]] = {
    "debreath": ("status", "stage", "used_for_transcription", "already_cut", "not_worth_rendering",
                 "not_used_reason", "ran_before_transcription", "render_verified", "delivered",
                 "delivered_name", "delivery_error", "plan", "survey"),
    "debreath.plan": ("cut_count", "removed_seconds", "removed_percent", "kept_seconds", "source_duration_seconds"),
    # What ``cut_trust.waiting`` reads: the report, the answers and which
    # judge, whose reminders may be closed since (so the count is not kept).
    "debreath.survey": ("report", "verdicts", "judged_by", "rerendering"),
    "agent_cut": ("status", "since", "fallback_reason", "judged_by"),
    "visual_note": ("status", "media_source"),
    "output_folder": ("path", "cut_path", "error"),
    "lark_response": ("url",),
}
# The list shows the first 240 characters of the transcript.
_LIST_TRANSCRIPT_CHARS = 240


def _list_part_of(value: Any, path: str) -> Any:
    """``value``'s keys a list row reads. A part that is not an object, or is
    empty, stays as it is (an empty cut still reads as no cut); one with none
    of those keys keeps a marker so it does not read as empty."""
    if not isinstance(value, dict) or not value:
        return value
    part = {
        key: _list_part_of(value[key], f"{path}.{key}") if f"{path}.{key}" in _LIST_RESULT_PARTS else value[key]
        for key in _LIST_RESULT_PARTS[path] if key in value
    }
    return part or {"_not_empty": True}


def _list_part_json(result: Any, text: str | None) -> str | None:
    if not isinstance(result, dict):
        return None
    part = {key: result[key] for key in _LIST_RESULT_KEYS if key in result}
    for key in _LIST_RESULT_PARTS:
        if "." not in key and key in result:
            part[key] = _list_part_of(result[key], key)
    if "transcript_text" in result:
        transcript = result["transcript_text"]
        part["transcript_text"] = transcript[:_LIST_TRANSCRIPT_CHARS] if isinstance(transcript, str) else transcript
    # Said by the segments the part leaves out, for a result that never had
    # it stored (as the list read it from the whole result before).
    if not part.get("subtitle_mode"):
        part["subtitle_mode"] = "bilingual_zh" if '"text_zh"' in (text or "") else "source_only"
    return _json_dumps(part)


def _json_loads(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except Exception:
        return None


# When the task entered the stage it is at. Written here, where every stage
# change passes, so a page can say how long a step has been waiting ("已等
# 2 分 10 秒") without each stage remembering to record it: the word-list
# correction waited 319 seconds with nothing on the card (2026-11-21).
STAGE_STARTED_AT = "stage_started_at"


def _merged_metadata_for_upsert(
    conn: sqlite3.Connection,
    task_id: str,
    metadata: dict[str, Any] | None,
    stage: str | None = None,
    now: str | None = None,
) -> dict[str, Any] | None:
    row = conn.execute("SELECT metadata_json, stage FROM jobs WHERE task_id = ?", (task_id,)).fetchone()
    if stage and (not row or row[1] != stage):
        metadata = {**(metadata or {}), STAGE_STARTED_AT: now or _now_iso()}
    if metadata is None:
        return None
    if not row:
        return metadata
    existing = _json_loads(row[0])
    if not isinstance(existing, dict):
        return metadata
    return {**existing, **metadata}


# Database files whose schema this process has already brought up to date.
# Every store call starts with ``ensure_job_db``, and the transcription
# progress loop makes one every couple of seconds, so without this the schema
# script ran against the live database at that rate.
_SCHEMA_READY: set[str] = set()


def reset_job_db_cache() -> None:
    """Forget which databases were set up — for tests that recreate files."""
    _SCHEMA_READY.clear()


def ensure_job_db(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    path = Path(db_path)
    key = str(path.expanduser().absolute())
    if key in _SCHEMA_READY and path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite_connection(path) as conn:
        conn.executescript(SCHEMA_SQL)
        if not any(row[1] == "passage_at" for row in conn.execute("PRAGMA table_info(note_questions)")):
            try:
                conn.execute("ALTER TABLE note_questions ADD COLUMN passage_at INTEGER")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):
                    raise
        columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "client_id" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN client_id TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_client_updated_at ON jobs(client_id, updated_at)")
        for name, kind in (("list_result_json", "TEXT"), ("list_result_at", "INTEGER")):
            if name not in columns:
                try:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
                except sqlite3.OperationalError as exc:
                    # Another opener added it between our look and our add.
                    if "duplicate column" not in str(exc):
                        raise
        # A write that changes the result without its list part (an older
        # FluentFlow, a hand-run UPDATE) leaves the part out of date; this
        # clears it, and the list reads that row from its result. Plain SQL,
        # so any SQLite that opens the file can run it.
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS jobs_list_result_stale AFTER UPDATE OF result_json ON jobs"
            " WHEN NEW.list_result_at IS OLD.list_result_at AND NEW.result_json IS NOT OLD.result_json"
            " BEGIN UPDATE jobs SET list_result_json = NULL WHERE task_id = NEW.task_id; END"
        )
        conn.commit()
        _fill_list_results(conn)
        # A key the list part gained (note_declined, 2026-12-03): parts written
        # before it lack it, and later saves of those tasks would copy the same
        # gap. Rebuild every part once; ``user_version`` is otherwise unused.
        if conn.execute("PRAGMA user_version").fetchone()[0] < 1:
            conn.execute("UPDATE jobs SET list_result_json = NULL")
            conn.commit()
            _fill_list_results(conn)
            conn.execute("PRAGMA user_version = 1")
            conn.commit()
    _SCHEMA_READY.add(key)


def _fill_list_results(conn: sqlite3.Connection, batch: int = 20) -> None:
    """Make the list part of results written without one: every task the
    first time this version opens the file, a task an older version wrote
    since. A batch at a time, each read and written in one transaction, so a
    result written meanwhile is not given the part of the one before it. A
    failure leaves the rest to be read from their results, as before."""
    try:
        while True:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT task_id, result_json FROM jobs"
                " WHERE list_result_json IS NULL AND result_json IS NOT NULL LIMIT ?", (batch,),
            ).fetchall()
            for task_id, text in rows:
                part = _list_part_json(_json_loads(text), text)
                # A result that is not an object reads as no result, as it
                # did from the result itself.
                conn.execute(
                    "UPDATE jobs SET list_result_json = ?, list_result_at = ? WHERE task_id = ?",
                    (part if part is not None else "null", _list_stamp(), task_id),
                )
            conn.commit()
            if len(rows) < batch:
                return
    except Exception:  # noqa: BLE001 - the list reads those rows from their results
        conn.rollback()
        logger.warning("could not make the list part of stored results", exc_info=True)


def adopt_jobs_for_owner(owner: str, db_path: Path | str = DEFAULT_DB_PATH) -> int:
    """Give every task in the database to ``owner``; return how many moved.

    Tasks were once filed under whichever client id the caller sent, so one
    person's history is spread across several ids. The database is copied next
    to itself before the first change, so the old ownership can be restored by
    putting that copy back.
    """
    path = Path(db_path)
    if not path.exists():
        return 0
    with sqlite_connection(path) as conn:
        (count,) = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE client_id IS NULL OR client_id != ?", (owner,)
        ).fetchone()
    if not count:
        return 0
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.stem}.backup-before-owner-merge-{stamp}{path.suffix}")
    with sqlite_connection(path) as source, sqlite_connection(backup) as target:
        source.backup(target)
    with sqlite_connection(path) as conn:
        conn.execute(
            "UPDATE jobs SET client_id = ? WHERE client_id IS NULL OR client_id != ?", (owner, owner)
        )
    logger.info("Moved %s tasks to the local owner; previous database kept at %s", count, backup)
    return count


def sync_summary_status_column(db_path: Path | str = DEFAULT_DB_PATH) -> int:
    """Bring the summary_status column back in line with each stored result.

    Notes rewritten after a failed automatic attempt used to leave the column
    saying "failed" while the result held the finished note.
    """
    path = Path(db_path)
    if not path.exists():
        return 0
    with sqlite_connection(path) as conn:
        cursor = conn.execute(
            """
            UPDATE jobs SET summary_status = json_extract(result_json, '$.summary_status')
            WHERE json_valid(result_json)
              AND json_extract(result_json, '$.summary_status') IN ('completed', 'failed', 'skipped')
              AND summary_status IS NOT json_extract(result_json, '$.summary_status')
            """
        )
        return cursor.rowcount or 0


def create_job_if_absent(
    *,
    task_id: str,
    status: str,
    client_id: str | None = None,
    stage: str | None = None,
    progress: float | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Atomically reserve a task id without changing an existing job."""
    if not task_id:
        return False
    ensure_job_db(db_path)
    now = _now_iso()
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        cursor = conn.execute(
            """
            INSERT INTO jobs (
                task_id, created_at, updated_at, status, client_id, stage, progress
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO NOTHING
            """,
            (task_id, now, now, status, client_id, stage, progress),
        )
        return bool(cursor.rowcount)


def upsert_job(
    *,
    task_id: str,
    status: str,
    client_id: str | None = None,
    stage: str | None = None,
    progress: float | None = None,
    source_type: str | None = None,
    source_filename: str | None = None,
    source_file_size_mb: float | None = None,
    summary_status: str | None = None,
    error_reason: str | None = None,
    result: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    if not task_id:
        return
    last_exc = None
    for attempt in range(3):
        try:
            ensure_job_db(db_path)
            now = _now_iso()
            with sqlite_connection(Path(db_path), timeout=10) as conn:
                # Read-merge-write under one write lock: two writers merging
                # metadata from the same snapshot would each drop the other's
                # keys, and the queue-wait bookkeeping and the progress loop
                # do write the same row at the same time.
                conn.execute("BEGIN IMMEDIATE")
                merged_metadata = _merged_metadata_for_upsert(conn, task_id, metadata, stage, now)
                result_text, list_text, list_at = _stored_result(result)
                conn.execute(
                    """
                    INSERT INTO jobs (
                        task_id, created_at, updated_at, status, client_id, stage, progress,
                        source_type, source_filename, source_file_size_mb, summary_status,
                        error_reason, result_json, metadata_json, list_result_json, list_result_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(task_id) DO UPDATE SET
                        updated_at=excluded.updated_at,
                        status=excluded.status,
                        client_id=COALESCE(excluded.client_id, jobs.client_id),
                        stage=COALESCE(excluded.stage, jobs.stage),
                        progress=COALESCE(excluded.progress, jobs.progress),
                        source_type=COALESCE(excluded.source_type, jobs.source_type),
                        source_filename=COALESCE(excluded.source_filename, jobs.source_filename),
                        source_file_size_mb=COALESCE(excluded.source_file_size_mb, jobs.source_file_size_mb),
                        summary_status=COALESCE(excluded.summary_status, jobs.summary_status),
                        error_reason=COALESCE(excluded.error_reason, jobs.error_reason),
                        result_json=COALESCE(excluded.result_json, jobs.result_json),
                        metadata_json=COALESCE(excluded.metadata_json, jobs.metadata_json),
                        list_result_json=CASE WHEN excluded.result_json IS NULL THEN jobs.list_result_json
                                              ELSE excluded.list_result_json END,
                        list_result_at=CASE WHEN excluded.result_json IS NULL THEN jobs.list_result_at
                                            ELSE excluded.list_result_at END
                    WHERE jobs.status != 'cancelled' OR excluded.status = 'cancelled'
                    """,
                    (
                        task_id,
                        now,
                        now,
                        status,
                        client_id,
                        stage,
                        progress,
                        source_type,
                        source_filename,
                        source_file_size_mb,
                        summary_status,
                        error_reason,
                        result_text,
                        _json_dumps(merged_metadata),
                        list_text,
                        list_at,
                    ),
                )
            return
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.1 * (attempt + 1))
    logger.error("Job store update failed for %s after 3 retries: %s", task_id, last_exc)
    raise last_exc


def get_job(
    task_id: str,
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
) -> dict[str, Any] | None:
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        if client_id is not None:
            row = conn.execute(
                "SELECT * FROM jobs WHERE task_id = ? AND client_id = ?",
                (task_id, client_id),
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (task_id,)).fetchone()
    return _row_to_dict(row) if row else None


def cut_surveys_with_answers(db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """The cut's survey record of every task whose processing report the user
    has answered (an agreement or a change), without reading the other tasks'
    results."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(
            "SELECT result_json FROM jobs WHERE result_json LIKE '%\"verdicts\"%' OR result_json LIKE '%\"user_changes\"%'"
        ).fetchall()
    surveys = []
    for (raw,) in rows:
        result = _json_loads(raw)
        state = result.get("debreath") if isinstance(result, dict) else None
        survey = state.get("survey") if isinstance(state, dict) else None
        if isinstance(survey, dict):
            surveys.append(survey)
    return surveys


def list_jobs(
    limit: int | None = 50,
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
    include_result: bool = True,
    updated_since: str | None = None,
    also_task_ids: list[str] | None = None,
    route: str | None = None,
    or_agent_input_type: str | None = None,
) -> list[dict[str, Any]]:
    """Jobs newest first.

    ``limit=None`` returns every job: the records page lists all of them, not a
    window. ``updated_since`` keeps only rows written at or after that stored
    ``updated_at`` value, so a poll can ask for what changed instead of reading
    and summarising every result again. It is inclusive because the stamp has
    one-second precision; re-sending a row the caller already has is harmless.
    ``also_task_ids`` are sent whatever their stamp: a note being written
    changes what the row shows without writing the row (``note_progress``).
    ``route`` keeps the rows submitted by that entry point (``metadata.route``)
    plus any requested agent input type, before applying the limit.
    """
    ensure_job_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if client_id is not None:
        clauses.append("client_id = ?")
        params.append(client_id)
    if route is not None:
        match = "json_extract(metadata_json, '$.route') = ?"
        params.append(route)
        if or_agent_input_type is not None:
            match += " OR json_extract(metadata_json, '$.agent_input_type') = ?"
            params.append(or_agent_input_type)
        clauses.append(f"json_valid(metadata_json) AND ({match})")
    since = str(updated_since or "").strip()
    if since:
        extra = [str(task_id) for task_id in (also_task_ids or []) if task_id]
        if extra:
            clauses.append(f"(updated_at >= ? OR task_id IN ({','.join('?' for _ in extra)}))")
            params.extend([since, *extra])
        else:
            clauses.append("updated_at >= ?")
            params.append(since)
    # Decoding and sanitising every task's full result, segments and all, was
    # most of a two-to-three-second records page, and the reason the restart
    # guard's three-second request kept timing out. SQLite drops what a list
    # row never shows before Python sees it.
    sql = "SELECT * FROM jobs" if include_result else f"SELECT {_SUMMARY_COLUMNS} FROM jobs"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY updated_at DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(max(1, int(limit or 50)))
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(row) if include_result else _row_to_summary_dict(row) for row in rows]


def recent_local_folders(
    limit: int = 8,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[str]:
    """Folders this machine has already been pointed at, newest first.

    Two things need them and both are the same question — where does this owner
    keep recordings? The file dialog opens in the newest one instead of wherever
    Finder happened to be last, and a dropped file is looked for in all of them.

    Only folders that still exist are returned: a directory that has been moved or
    unplugged is not somewhere to open a dialog, and it is not somewhere a file
    can be found.
    """
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(
            "SELECT metadata_json FROM jobs WHERE metadata_json LIKE '%folder_intake%' "
            "ORDER BY updated_at DESC LIMIT 200"
        ).fetchall()
    folders: list[str] = []
    for (raw,) in rows:
        try:
            intake = (json.loads(raw or "{}") or {}).get("folder_intake") or {}
        except (TypeError, ValueError):
            continue
        folder = str(intake.get("folder") or "").strip()
        if not folder or folder in folders:
            continue
        if Path(folder).is_dir():
            folders.append(folder)
        if len(folders) >= max(1, limit):
            break
    return folders


def has_job_not_named(names: tuple[str, ...] | list[str], db_path: Path | str = DEFAULT_DB_PATH,
                      created_before: str | None = None, created_from: str | None = None,
                      statuses: tuple[str, ...] | None = None, read_only: bool = False) -> bool:
    """Whether any task exists besides the ones whose title is one of ``names``
    (the MCP self-check's task): created before ``created_before`` and/or at
    or after ``created_from`` when given, in one of ``statuses`` when given.
    One lookup, not a read of the list. ``read_only`` opens a database this
    service does not own (an earlier install's) without creating or migrating
    it: missing, or not a task database, means no."""
    values: list[Any] = [str(name) for name in names]
    clauses = []
    if values:
        clauses.append(f"(source_filename IS NULL OR source_filename NOT IN ({','.join('?' for _ in values)}))")
    if created_before:
        clauses.append("julianday(created_at) < julianday(?)")
        values.append(str(created_before))
    if created_from:
        clauses.append("julianday(created_at) >= julianday(?)")
        values.append(str(created_from))
    if statuses:
        clauses.append(f"status IN ({','.join('?' for _ in statuses)})")
        values.extend(statuses)
    sql = "SELECT 1 FROM jobs" + (f" WHERE {' AND '.join(clauses)}" if clauses else "") + " LIMIT 1"
    if read_only:
        path = Path(db_path)
        if not path.is_file():
            return False
        try:
            conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
            try:
                return conn.execute(sql, values).fetchone() is not None
            finally:
                conn.close()
        except sqlite3.Error:
            return False
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        return conn.execute(sql, values).fetchone() is not None


def list_jobs_by_statuses(
    statuses: tuple[str, ...] | list[str],
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    include_result: bool = False,
) -> list[dict[str, Any]]:
    """Return every job in the requested states without the UI list cap."""
    status_values = [str(status).strip() for status in statuses if str(status).strip()]
    if not status_values:
        return []
    ensure_job_db(db_path)
    placeholders = ",".join("?" for _ in status_values)
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY updated_at DESC",
            status_values,
        ).fetchall()
    return [
        _row_to_dict(row) if include_result else _row_to_summary_dict(row)
        for row in rows
    ]


# A row whose list part is missing (written by an older FluentFlow, or not
# made yet) is read from its result as before: without every segment list,
# the full-length transcript variants (the preview comes from
# transcript_text), and the visual note's own copy of the note and its frame
# lists. ``visual_note.media_source`` stays, because reading corrects the
# note's recorded source from it. SQLite reads the result only for those rows.
_SUMMARY_DROPPED_KEYS = (
    "raw_segments", "display_segments", "stt_raw_segments", *sorted(LEGACY_SEGMENT_KEYS),
    "raw_transcript_text", "cleaned_transcript_text",
    "visual_note.markdown", "visual_note.frames_sent", "visual_note.frames_opened",
    "visual_note.frames_cited", "visual_note.basis_note", "visual_note.replaced_note",
)
_SUMMARY_COLUMNS = (
    "task_id, created_at, updated_at, status, client_id, stage, progress, source_type,"
    " source_filename, source_file_size_mb, summary_status, error_reason, metadata_json,"
    " list_result_json,"
    " CASE WHEN list_result_json IS NULL THEN json_remove(result_json, "
    + ", ".join(f"'$.{key}'" for key in _SUMMARY_DROPPED_KEYS) + ") END AS result_json,"
    # What the dropped segments said about subtitles, for an old result that
    # never had subtitle_mode stored.
    " CASE WHEN list_result_json IS NULL THEN instr(result_json, '\"text_zh\"') > 0 END AS has_text_zh"
)


def list_job_summaries(
    limit: int | None = 50,
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
    updated_since: str | None = None,
    also_task_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    return list_jobs(
        limit=limit,
        db_path=db_path,
        client_id=client_id,
        include_result=False,
        updated_since=updated_since,
        also_task_ids=also_task_ids,
    )


def list_job_states(
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
) -> list[dict[str, Any]]:
    """Every job with only what ``task_activity.activity`` reads: the status
    columns and the four states a finished task can still be working in (a cut
    or note started again, a note pending, the agent asked to judge the cut).

    The restart guard asks this. A summary row still decodes every result,
    about 94 MB on a machine with 300 tasks, and on a busy machine the whole
    list took longer than the guard waits (2026-11-25, 12 seconds)."""
    ensure_job_db(db_path)
    sql = (
        "SELECT task_id, status, summary_status,"
        " json_extract(result_json, '$.summary_status') AS result_summary_status,"
        " json_extract(result_json, '$.debreath.status') AS cut_status,"
        " json_extract(result_json, '$.visual_note.status') AS visual_note_status,"
        " json_extract(result_json, '$.agent_cut.status') AS agent_cut_status"
        " FROM jobs"
    )
    params: list[Any] = []
    if client_id is not None:
        sql += " WHERE client_id = ?"
        params.append(client_id)
    sql += " ORDER BY updated_at DESC"
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, params).fetchall()
    jobs = []
    for row in rows:
        result: dict[str, Any] = {}
        if row["result_summary_status"] is not None:
            result["summary_status"] = row["result_summary_status"]
        for key, column in (("debreath", "cut_status"), ("visual_note", "visual_note_status"),
                            ("agent_cut", "agent_cut_status")):
            if row[column] is not None:
                result[key] = {"status": row[column]}
        jobs.append({
            "task_id": row["task_id"],
            "status": row["status"],
            "summary_status": _note_status(row["summary_status"]),
            "result": result,
        })
    return jobs


RESTART_INTERRUPTION_KEY = "restart_interruption"
# Metadata key for a record the user pinned to the top of the list: when it
# was pinned (ISO time), null or absent when it is not.
PINNED_AT_KEY = "pinned_at"
# When the task was marked as used only in the conversation: a short clip the
# user wanted read once while talking to an agent, not kept in 处理记录 and not
# asked about later (ISO time; null or absent when it is an ordinary record).
CHAT_USE_AT_KEY = "chat_use_at"
# When the user said 不管了 about a record that counts as 有问题 (ISO time; null
# or absent while it is still counted). Problem records, decision 6.117's
# follow-up: ``problem_records`` reads it, ``task_actions.mark_problem_dismissed``
# writes it.
PROBLEM_DISMISSED_AT_KEY = "problem_dismissed_at"
# When the user last pinned, unpinned, marked studied or took it back (ISO time
# in UTC). Those marks leave ``updated_at`` alone on purpose, so the page
# compares this instead to tell a fresh mark from a reply read before it.
MARKS_CHANGED_AT_KEY = "marks_changed_at"


def pinned_at_of(job: dict[str, Any] | None) -> str:
    """When this record was pinned to the top of the list, or "" when it is not.

    The one reading of ``PINNED_AT_KEY``, for the page's own list
    (``frontend/src/lib/jobMappers.js``, ``pinnedAtOf``) and for agents
    (``backend/core/task_records.py``).
    """
    metadata = (job or {}).get("metadata") if isinstance((job or {}).get("metadata"), dict) else {}
    return str(metadata.get(PINNED_AT_KEY) or "").strip()


def chat_use_at_of(job: dict[str, Any] | None) -> str:
    """When this task was marked as used only in the conversation, or "" when
    it is an ordinary record (``CHAT_USE_AT_KEY``; written only by
    ``task_actions.mark_chat_use``).

    The one reading of that key, for the page (``frontend/src/lib/jobMappers.js``,
    ``chatUseAtOf``) and for ``task_records``.
    """
    metadata = (job or {}).get("metadata") if isinstance((job or {}).get("metadata"), dict) else {}
    return str(metadata.get(CHAT_USE_AT_KEY) or "").strip()


def problem_dismissed_at_of(job: dict[str, Any] | None) -> str:
    """When the user said 不管了 about this record's problem, or "" when it is
    still counted (``PROBLEM_DISMISSED_AT_KEY``; read by ``problem_records``,
    written only by ``task_actions.mark_problem_dismissed``)."""
    metadata = (job or {}).get("metadata") if isinstance((job or {}).get("metadata"), dict) else {}
    return str(metadata.get(PROBLEM_DISMISSED_AT_KEY) or "").strip()


def list_unacknowledged_restart_interruptions(
    *,
    client_id: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Failed jobs a service restart cut off that nobody has been told about yet.

    Recovery stamps the interruption on the job's metadata; acknowledging it adds
    ``acknowledged_at``. Kept in the store rather than the browser so the notice
    shows once on this machine whichever window opens first.
    """
    ensure_job_db(db_path)
    sql = (
        "SELECT * FROM jobs WHERE status = 'failed'"
        f" AND json_extract(metadata_json, '$.{RESTART_INTERRUPTION_KEY}') IS NOT NULL"
        f" AND json_extract(metadata_json, '$.{RESTART_INTERRUPTION_KEY}.acknowledged_at') IS NULL"
    )
    params: list[Any] = []
    if client_id is not None:
        sql += " AND client_id = ?"
        params.append(client_id)
    sql += " ORDER BY created_at ASC"
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_summary_dict(row) for row in rows]


def acknowledge_restart_interruptions(
    task_ids: list[str] | tuple[str, ...],
    *,
    client_id: str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[str]:
    """Mark these interruptions as seen. Returns the ids that changed.

    Leaves ``updated_at`` alone: the task itself did not change, and bumping it
    would reorder the records list for a notice being closed.
    """
    ids = [str(task_id).strip() for task_id in task_ids or [] if str(task_id).strip()]
    if not ids:
        return []
    ensure_job_db(db_path)
    now = _now_iso()
    changed: list[str] = []
    with sqlite_connection(Path(db_path)) as conn:
        for task_id in ids:
            if client_id is not None:
                row = conn.execute(
                    "SELECT metadata_json FROM jobs WHERE task_id = ? AND client_id = ?",
                    (task_id, client_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT metadata_json FROM jobs WHERE task_id = ?", (task_id,)
                ).fetchone()
            if not row:
                continue
            metadata = _json_loads(row[0])
            if not isinstance(metadata, dict):
                continue
            interruption = metadata.get(RESTART_INTERRUPTION_KEY)
            if not isinstance(interruption, dict) or interruption.get("acknowledged_at"):
                continue
            metadata[RESTART_INTERRUPTION_KEY] = {**interruption, "acknowledged_at": now}
            conn.execute(
                "UPDATE jobs SET metadata_json = ? WHERE task_id = ?",
                (_json_dumps(metadata), task_id),
            )
            changed.append(task_id)
    return changed


def list_jobs_for_retention(
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
) -> list[dict[str, Any]]:
    """Every job, with only what retention reads to pick the due ones: status,
    times, metadata, and the ``updated_at`` the cleanup pass last judged.

    Retention runs after every job; no stored result is parsed here. The pass
    loads the full job only for the few that are due.
    """
    ensure_job_db(db_path)
    where = "WHERE client_id = ?" if client_id is not None else ""
    params: tuple[Any, ...] = (client_id,) if client_id is not None else ()
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT task_id, created_at, updated_at, status, client_id, metadata_json,
                   json_extract(result_json, '$.space_cleanup.checked_updated_at') AS space_checked
            FROM jobs {where} ORDER BY updated_at DESC
            """,
            params,
        ).fetchall()
    return [
        {
            "task_id": str(row["task_id"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "status": row["status"],
            "client_id": row["client_id"],
            "space_checked": row["space_checked"],
            "metadata": _json_loads(row["metadata_json"]),
        }
        for row in rows
    ]


# Called after a task's result is saved with (task_id, result before, result
# after), outside the database transaction. Used by modules that keep something
# outside FluentFlow in step with a task (``output_folder``). A listener that
# raises is logged and does not affect the save.
_RESULT_LISTENERS: list[Callable[[str, "dict[str, Any] | None", "dict[str, Any] | None"], None]] = []


def add_result_listener(listener: Callable[[str, "dict[str, Any] | None", "dict[str, Any] | None"], None]) -> None:
    if listener not in _RESULT_LISTENERS:
        _RESULT_LISTENERS.append(listener)


def _notify_result_saved(task_id: str, before: Any, after: Any) -> None:
    for listener in list(_RESULT_LISTENERS):
        try:
            listener(task_id, before if isinstance(before, dict) else None, after if isinstance(after, dict) else None)
        except Exception as exc:  # noqa: BLE001 - a listener never fails a save
            logger.warning("result listener failed for %s: %s", task_id, exc)


def update_job_metadata(
    task_id: str,
    fields: dict[str, Any],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Merge ``fields`` into a task's metadata and touch nothing else.

    ``upsert_job`` writes the status too, so a caller that read the task a
    moment ago and only meant to add a metadata key put back the status it had
    read, over whatever a step had set since (found 2026-10-16: recording the
    original's fingerprint turned a task just marked failed back to completed).
    """
    if not task_id or not fields:
        return False
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT metadata_json FROM jobs WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return False
        existing = _json_loads(row[0])
        merged = {**(existing if isinstance(existing, dict) else {}), **fields}
        conn.execute(
            "UPDATE jobs SET metadata_json = ? WHERE task_id = ?",
            (json.dumps(merged, ensure_ascii=False), task_id),
        )
    return True


def marks_changed_stamp() -> str:
    """When a mark moved, in UTC: the one spelling of ``MARKS_CHANGED_AT_KEY``.

    Read as a time, not as text (``jobMappers.js`` parses it with
    ``Date.parse``): a stamp written in another timezone (this used to be the
    local ``+08:00`` in ``reopen_job``) compared as text wins over UTC stamps
    for hours, and a click made after it looked like it did nothing."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def update_job_marks(task_id: str, fields: dict[str, Any], db_path: Path | str = DEFAULT_DB_PATH) -> bool:
    """Write the user's marks (pinned, studied, used in the conversation,
    problem dismissed) with the time they changed, ``MARKS_CHANGED_AT_KEY``,
    the only way those keys are written."""
    return update_job_metadata(task_id, {**fields, MARKS_CHANGED_AT_KEY: marks_changed_stamp()}, db_path)


def reopen_job(task_id: str, db_path: Path | str = DEFAULT_DB_PATH) -> bool:
    """Put a task that stopped before its transcript was stored back in the
    queue, to be carried on (``task_actions.resume_task``).

    The one write that turns a cancelled task back: ``upsert_job`` refuses to,
    so a late write from a stopped worker cannot revive it by accident.

    The user asking for this task again takes its 「不管了」 mark away: a
    problem they set aside and then carried on is one they care about again
    (``problem_records``; decision 6.118).
    """
    if not task_id:
        return False
    ensure_job_db(db_path)
    now = _now_iso()
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        # Back in the queue is a new stage: the card's 「已等…」 counts from now,
        # not from the stage it was cut off in (``STAGE_STARTED_AT``).
        # Read-merge-write under the write lock, as ``upsert_job`` and
        # ``update_job_metadata`` do: a metadata write landing between the
        # read and the write was lost (review, 2026-11-26).
        conn.execute("BEGIN IMMEDIATE")
        metadata = _merged_metadata_for_upsert(conn, task_id, None, "queued", now)
        if isinstance(metadata, dict):
            metadata.pop(PROBLEM_DISMISSED_AT_KEY, None)
            metadata[MARKS_CHANGED_AT_KEY] = marks_changed_stamp()
        cursor = conn.execute(
            "UPDATE jobs SET status = 'queued', stage = 'queued', progress = 0, error_reason = NULL,"
            " metadata_json = COALESCE(?, metadata_json), updated_at = ? WHERE task_id = ?",
            (_json_dumps(metadata), now, task_id),
        )
        return bool(cursor.rowcount)


def update_job_result(
    task_id: str,
    result: dict[str, Any],
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
    touch_updated_at: bool = True,
) -> dict[str, Any] | None:
    if not task_id:
        return None
    ensure_job_db(db_path)
    now = _now_iso()
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        if client_id is not None:
            row = conn.execute(
                "SELECT * FROM jobs WHERE task_id = ? AND client_id = ?",
                (task_id, client_id),
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        # The column follows the result: a note rewritten, restored or edited
        # after the automatic attempt failed must not keep reporting that failure.
        summary_status = result.get("summary_status") if isinstance(result, dict) else None
        if not isinstance(summary_status, str) or not summary_status:
            summary_status = None
        if touch_updated_at:
            conn.execute(
                "UPDATE jobs SET updated_at = ?, result_json = ?, list_result_json = ?, list_result_at = ?,"
                " summary_status = COALESCE(?, summary_status) WHERE task_id = ?",
                (now, *_stored_result(result), summary_status, task_id),
            )
        else:
            conn.execute(
                "UPDATE jobs SET result_json = ?, list_result_json = ?, list_result_at = ?,"
                " summary_status = COALESCE(?, summary_status) WHERE task_id = ?",
                (*_stored_result(result), summary_status, task_id),
            )
        before = _json_loads(row["result_json"])
        updated = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (task_id,)).fetchone()
    saved = _row_to_dict(updated) if updated else None
    if saved is not None:
        _notify_result_saved(task_id, before, saved.get("result"))
    return saved


_ABSENT = object()

# Fields whose value is a map of independent entries, each owned by whichever
# step wrote it: the cut writes its video and cut list, the note its note file.
# A step's change to one entry must not put back another step's older entry.
_PER_ENTRY_FIELDS = ("artifacts",)


def _apply_changes(current: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    for key in set(before) | set(after):
        old, new = before.get(key, _ABSENT), after.get(key, _ABSENT)
        if old == new:
            continue
        if key in _PER_ENTRY_FIELDS and isinstance(new, dict):
            entries = dict(merged.get(key) or {}) if isinstance(merged.get(key), dict) else {}
            old_entries = old if isinstance(old, dict) else {}
            for name in set(old_entries) | set(new):
                if old_entries.get(name, _ABSENT) == new.get(name, _ABSENT):
                    continue
                if name in new:
                    entries[name] = new[name]
                else:
                    entries.pop(name, None)
            merged[key] = entries
        elif new is _ABSENT:
            merged.pop(key, None)
        else:
            merged[key] = new
    return merged


class VersionMoved(Exception):
    """A write that named the content version it started from found the task
    holding another one; nothing was written."""


def save_result_changes(
    task_id: str,
    before: dict[str, Any] | None,
    after: dict[str, Any],
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
    touch_updated_at: bool = True,
    unless_moved: tuple[str, ...] = (),
    expect_versions: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Write only what a step changed: the fields that differ between the
    result it read (``before``) and the one it built (``after``), onto the
    result as it is now. Every other field keeps whatever another step wrote in
    the meantime.

    ``update_job_result`` puts back the whole result the caller read. Two steps
    of one task running side by side (the cut renders while the note is
    written) each read, worked for minutes and put back their copy, and the
    later one erased the earlier one's work; the flow kept them in turn only to
    avoid that.
    """
    if not task_id:
        return None
    ensure_job_db(db_path)
    before_read = normalize_result_for_read(before) if isinstance(before, dict) else {}
    after_read = normalize_result_for_read(after)
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        if client_id is not None:
            row = conn.execute(
                "SELECT * FROM jobs WHERE task_id = ? AND client_id = ?", (task_id, client_id),
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            conn.rollback()
            return None
        stored = _json_loads(row["result_json"])
        current = normalize_result_for_read(stored)
        if any((current or {}).get(key) != (before_read or {}).get(key) for key in unless_moved):
            # ``unless_moved``: fields this write rests on; one changed since
            # ``before`` was read, so nothing is written.
            conn.rollback()
            return None
        if expect_versions:
            # ``expect_versions``: the content versions (``note_version``...)
            # the caller started from, checked in the same write.
            now = content_versions(current)
            if any(now.get(key) != value for key, value in expect_versions.items()):
                conn.rollback()
                raise VersionMoved(task_id)
        merged = _apply_changes(
            current if isinstance(current, dict) else {},
            before_read if isinstance(before_read, dict) else {},
            after_read if isinstance(after_read, dict) else {},
        )
        summary_status = merged.get("summary_status") if "summary_status" in after_read else None
        if not isinstance(summary_status, str) or not summary_status:
            summary_status = None
        if touch_updated_at:
            conn.execute(
                "UPDATE jobs SET updated_at = ?, result_json = ?, list_result_json = ?, list_result_at = ?,"
                " summary_status = COALESCE(?, summary_status) WHERE task_id = ?",
                (_now_iso(), *_stored_result(merged), summary_status, task_id),
            )
        else:
            conn.execute(
                "UPDATE jobs SET result_json = ?, list_result_json = ?, list_result_at = ?,"
                " summary_status = COALESCE(?, summary_status) WHERE task_id = ?",
                (*_stored_result(merged), summary_status, task_id),
            )
        updated = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (task_id,)).fetchone()
        conn.commit()
    saved = _row_to_dict(updated) if updated else None
    if saved is not None:
        _notify_result_saved(task_id, stored, saved.get("result"))
    return saved


# What a rewritten note rests on: the note it replaces and the transcript it
# was written from. Anything else may change while the model writes.
NOTE_BASIS_FIELDS = ("summary_markdown", "transcript_text")


def finalize_note_if_unchanged(
    task_id: str,
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    status: str,
    stage: str,
    progress: float | None,
    summary_status: str,
    error_reason: str | None = None,
    basis: tuple[str, ...] = NOTE_BASIS_FIELDS,
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
) -> dict[str, Any] | None:
    """Write a rewritten note only while what it rests on (``basis``) is as
    it was in ``before``; write only the fields that changed, onto the task as
    it is now. None when the basis moved (an edit made meanwhile wins) or the
    task is gone or cancelled.

    Comparing the whole result instead would refuse a note already paid for
    whenever a cut's progress or an export result was written during the
    minutes-long model call (audit, 2026-10-18)."""
    task_id_value = str(task_id or "").strip()
    if not task_id_value:
        return None
    ensure_job_db(db_path)
    before_read = normalize_result_for_read(before) if isinstance(before, dict) else {}
    after_read = normalize_result_for_read(after)
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        if client_id is None:
            row = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (task_id_value,)).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM jobs WHERE task_id = ? AND client_id = ?", (task_id_value, client_id),
            ).fetchone()
        stored = _json_loads(row["result_json"]) if row else None
        current = normalize_result_for_read(stored) if row else None
        current = current if isinstance(current, dict) else {}
        if (
            row is None
            or row["status"] == "cancelled"
            or any(current.get(key) != before_read.get(key) for key in basis)
        ):
            conn.rollback()
            return None
        merged = _apply_changes(current, before_read, after_read if isinstance(after_read, dict) else {})
        conn.execute(
            """
            UPDATE jobs
            SET updated_at = ?, status = ?, stage = ?, progress = COALESCE(?, progress),
                summary_status = ?, error_reason = ?, result_json = ?, list_result_json = ?, list_result_at = ?
            WHERE task_id = ?
            """,
            (_now_iso(), status, stage, progress, summary_status, error_reason,
             *_stored_result(merged), task_id_value),
        )
        updated = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (task_id_value,)).fetchone()
        conn.commit()
    saved = _row_to_dict(updated) if updated else None
    if saved is not None:
        _notify_result_saved(task_id_value, stored, saved.get("result"))
    return saved


def append_job_result_list_item(
    task_id: str,
    field: str,
    item: dict[str, Any],
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
) -> dict[str, Any] | None:
    """Append one result item atomically while preserving concurrent edits."""
    task_id_value = str(task_id or "").strip()
    field_value = str(field or "").strip()
    if not task_id_value or not field_value:
        return None
    ensure_job_db(db_path)
    now = _now_iso()
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        if client_id is None:
            row = conn.execute(
                "SELECT * FROM jobs WHERE task_id = ?",
                (task_id_value,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM jobs WHERE task_id = ? AND client_id = ?",
                (task_id_value, client_id),
            ).fetchone()
        if row is None:
            conn.rollback()
            return None
        result = normalize_result_for_read(_json_loads(row["result_json"]))
        next_result = dict(result) if isinstance(result, dict) else {}
        current_items = next_result.get(field_value)
        items = list(current_items) if isinstance(current_items, list) else []
        next_result[field_value] = [*items, dict(item)]
        conn.execute(
            "UPDATE jobs SET updated_at = ?, result_json = ?, list_result_json = ?, list_result_at = ? WHERE task_id = ?",
            (now, *_stored_result(next_result), task_id_value),
        )
        updated = conn.execute(
            "SELECT * FROM jobs WHERE task_id = ?",
            (task_id_value,),
        ).fetchone()
        conn.commit()
    return _row_to_dict(updated) if updated else None


def list_output_folder_notes(db_path: Path | str = DEFAULT_DB_PATH) -> list[tuple[str, str, float, str]]:
    """``(task_id, md_path, md_mtime, updated_at)`` of every task whose note
    sits in an output folder, read from the record only (no results loaded)."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        rows = conn.execute(
            "SELECT task_id, json_extract(result_json, '$.output_folder.md_path'),"
            " json_extract(result_json, '$.output_folder.md_mtime'),"
            " json_extract(result_json, '$.output_folder.updated_at')"
            " FROM jobs WHERE json_valid(result_json)"
            " AND json_extract(result_json, '$.output_folder.md_path') IS NOT NULL"
        ).fetchall()
    return [(str(t), str(p), float(m or 0.0), str(u or "")) for t, p, m, u in rows]


def list_feishu_synced(db_path: Path | str = DEFAULT_DB_PATH) -> list[tuple[str, str, int, bool]]:
    """``(task_id, doc_id, feishu_modified_at, stopped)`` of every task whose
    note is kept in step with a Feishu document, read from the record only."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        rows = conn.execute(
            "SELECT task_id, json_extract(result_json, '$.lark_response.sync.doc_id'),"
            " json_extract(result_json, '$.lark_response.sync.feishu_modified_at'),"
            " json_extract(result_json, '$.lark_response.sync.stopped')"
            " FROM jobs WHERE json_valid(result_json)"
            " AND json_extract(result_json, '$.lark_response.sync.doc_id') IS NOT NULL"
        ).fetchall()
    return [(str(t), str(d), int(m or 0), bool(s)) for t, d, m, s in rows]


def list_review_pages(db_path: Path | str = DEFAULT_DB_PATH) -> list[tuple[str, str, str, str]]:
    """``(task_id, page_id, studied, studied_changed_at)`` of every task whose
    note has a page on the phone, read from the record only. ``studied`` is the
    mark as stored (JSON text, empty when there is none). A page named for a
    first publish whose answer has not come back yet (``review_page_draft``)
    counts: the site may already have made it."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        rows = conn.execute(
            "SELECT task_id, COALESCE(json_extract(result_json, '$.review_page.id'),"
            " json_extract(result_json, '$.review_page_draft.id')),"
            " json_extract(metadata_json, '$.studied'),"
            " json_extract(metadata_json, '$.studied_changed_at')"
            " FROM jobs WHERE json_valid(result_json)"
            " AND COALESCE(json_extract(result_json, '$.review_page.id'),"
            " json_extract(result_json, '$.review_page_draft.id')) IS NOT NULL"
        ).fetchall()
    return [(str(t), str(p), str(s or ""), str(c or "")) for t, p, s, c in rows]


def cancel_job_steps(
    task_id: str,
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    task_id = str(task_id or "").strip()
    if not task_id:
        return 0
    ensure_job_db(db_path)
    now = _now_iso()
    with sqlite_connection(Path(db_path)) as conn:
        cursor = conn.execute(
            """
            UPDATE job_steps
            SET status='stopped', updated_at=?, finished_at=?, locked_at=NULL, lock_id=NULL
            WHERE task_id = ? AND status IN ('pending', 'running')
            """,
            (now, now, task_id),
        )
        return int(cursor.rowcount or 0)


TASK_STEP_PREFIX = "step:"


def write_task_steps(
    task_id: str,
    steps: list[tuple[str, int]],
    status: str,
    *,
    error: str | None = None,
    detail: dict[str, Any] | None = None,
    started: bool = False,
    finished: bool = False,
    reset: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Record several steps of a task, as ``(name, order)``, in one commit.

    Each commit waits for the disk; on Windows that was measured at tens of
    milliseconds, up to 400 (GitHub's Windows machine, 2026-11-25), and a task
    planned step by step held the service that long for every step.
    """
    ensure_job_db(db_path)
    now = _now_iso()
    with sqlite_connection(Path(db_path)) as conn:
        for name, order in steps:
            _upsert_task_step(conn, task_id, name, status, order=order, error=error, detail=detail,
                              started=started, finished=finished, reset=reset, now=now)
        # A page polling for changed tasks (``updated_since``) must see the
        # task again when one of its steps moves.
        conn.execute("UPDATE jobs SET updated_at = ? WHERE task_id = ?", (now, task_id))


def _upsert_task_step(conn: sqlite3.Connection, task_id: str, name: str, status: str, *, order: int,
                      error: str | None, detail: dict[str, Any] | None, started: bool, finished: bool,
                      reset: bool, now: str) -> None:
    key = f"{task_id}:{name}"
    conn.execute(
        """
        INSERT INTO job_steps (
            task_id, step_key, step_type, status, priority, error_reason, result_json,
            created_at, updated_at, started_at, finished_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(step_key) DO UPDATE SET
            status = excluded.status,
            priority = excluded.priority,
            error_reason = CASE WHEN ? THEN excluded.error_reason
                                ELSE COALESCE(excluded.error_reason, job_steps.error_reason) END,
            result_json = CASE WHEN ? THEN excluded.result_json
                               ELSE COALESCE(excluded.result_json, job_steps.result_json) END,
            updated_at = excluded.updated_at,
            started_at = CASE WHEN ? THEN excluded.started_at
                              ELSE COALESCE(excluded.started_at, job_steps.started_at) END,
            finished_at = CASE WHEN ? THEN excluded.finished_at
                               ELSE COALESCE(excluded.finished_at, job_steps.finished_at) END
        """,
        (
            task_id, key, TASK_STEP_PREFIX + name, status, order, error,
            _json_dumps(detail) if detail is not None else None,
            now, now, now if started else None, now if finished else None,
            reset, reset, reset or started, reset or finished,
        ),
    )


def list_task_steps(
    task_ids: list[str] | tuple[str, ...],
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, list[dict[str, Any]]]:
    """Every recorded step of these tasks, in order, keyed by task id."""
    ids = [str(task_id) for task_id in task_ids if str(task_id or "").strip()]
    found: dict[str, list[dict[str, Any]]] = {}
    if not ids:
        return found
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT * FROM job_steps WHERE task_id IN ({placeholders})"
                " AND step_type LIKE ? ORDER BY priority ASC, id ASC",
                [*chunk, TASK_STEP_PREFIX + "%"],
            ).fetchall()
            for row in rows:
                found.setdefault(str(row["task_id"]), []).append(_step_row_to_dict(row))
    return found


def task_ids_with_open_steps(*, db_path: Path | str = DEFAULT_DB_PATH) -> list[str]:
    """Tasks with a step not yet at an end (``task_steps.recover_after_restart``)."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(
            "SELECT DISTINCT task_id FROM job_steps WHERE step_type LIKE ?"
            " AND status IN ('pending', 'running')",
            (TASK_STEP_PREFIX + "%",),
        ).fetchall()
    return [str(row[0]) for row in rows]


MODEL_CALL_FIELDS = (
    "task_id", "step", "item", "provider", "model", "billing", "input_tokens", "cached_input_tokens",
    "cache_write_tokens", "output_tokens", "duration_ms", "ok", "error", "reported_cost_usd",
)


def insert_model_call(*, db_path: Path | str = DEFAULT_DB_PATH, **values: Any) -> None:
    """One call to a model (``model_usage``). ``created_at`` is when it was
    asked, in UTC (now when not given), which the price table's peak hours are
    written in."""
    ensure_job_db(db_path)
    row = {name: values.get(name) for name in MODEL_CALL_FIELDS}
    row["ok"] = 1 if row["ok"] else 0
    row["cached_input_tokens"] = int(row["cached_input_tokens"] or 0)
    row["cache_write_tokens"] = int(row["cache_write_tokens"] or 0)
    created = values.get("created_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")
    with sqlite_connection(Path(db_path)) as conn:
        conn.execute(
            f"INSERT INTO model_calls (created_at, {', '.join(MODEL_CALL_FIELDS)})"
            f" VALUES (?, {', '.join('?' for _ in MODEL_CALL_FIELDS)})",
            (created, *row.values()),
        )


def list_model_calls(
    task_id: str | None = None, *, without_task: bool = False, db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """A task's model calls in the order made; every call when ``task_id`` is
    None; with ``without_task``, the calls that belong to no task."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        if without_task:
            rows = conn.execute("SELECT * FROM model_calls WHERE task_id IS NULL ORDER BY id").fetchall()
        elif task_id is None:
            rows = conn.execute("SELECT * FROM model_calls ORDER BY id").fetchall()
        else:
            rows = conn.execute("SELECT * FROM model_calls WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()
    return [{**dict(row), "ok": bool(row["ok"])} for row in rows]


def latest_note_model(channel: str, *, db_path: Path | str = DEFAULT_DB_PATH) -> str:
    """The model that wrote the most recently finished note on this channel
    (``result.visual_note``), '' for none: what Settings names, since the
    subscription asks for an alias (``opus``) and only a written note says
    which model that was. A note that failed after the model answered does not
    count, and the order is the note's own ``finished_at`` (an export touches
    the task's ``updated_at`` without writing a note), compared as times
    because notes were stamped in more than one UTC offset."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(
            "SELECT json_extract(result_json, '$.visual_note.model'),"
            " json_extract(result_json, '$.visual_note.finished_at') FROM jobs"
            " WHERE json_valid(result_json)"
            " AND json_extract(result_json, '$.visual_note.channel') = ?"
            " AND json_extract(result_json, '$.visual_note.status') = 'completed'"
            " AND json_extract(result_json, '$.visual_note.model') <> ''",
            (channel,),
        ).fetchall()
    newest_at: datetime | None = None
    newest_model = ""
    for model, finished in rows:
        try:
            moment = datetime.fromisoformat(str(finished))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        if newest_at is None or moment > newest_at:
            newest_at, newest_model = moment, str(model)
    return newest_model


def insert_model_answer(
    task_id: str, step: str, request_key: str, answer: str, *, db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """A model's answer to one request of a step still open
    (``model_usage.remembered``), kept so a run that carries the step on after
    an interruption reads it instead of paying for it again."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        conn.execute(
            "INSERT INTO model_answers (created_at, task_id, step, request_key, answer) VALUES (?, ?, ?, ?, ?)",
            (_now_iso(), task_id, step, request_key, answer),
        )


def list_model_answers(
    task_id: str, step: str, request_key: str, *, db_path: Path | str = DEFAULT_DB_PATH,
) -> list[str]:
    """The answers kept for this request of this step, in the order given."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(
            "SELECT answer FROM model_answers WHERE task_id = ? AND step = ? AND request_key = ? ORDER BY id",
            (task_id, step, request_key),
        ).fetchall()
    return [str(row[0]) for row in rows]


def count_model_answers(task_id: str, step: str | None = None, *, db_path: Path | str = DEFAULT_DB_PATH) -> int:
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        if step is None:
            row = conn.execute("SELECT COUNT(id) FROM model_answers WHERE task_id = ?", (task_id,)).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(id) FROM model_answers WHERE task_id = ? AND step = ?", (task_id, step),
            ).fetchone()
    return int(row[0] or 0)


def delete_model_answers(task_id: str, step: str | None = None, *, db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Drop the answers kept for a step (every step when ``step`` is None)."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        if step is None:
            conn.execute("DELETE FROM model_answers WHERE task_id = ?", (task_id,))
        else:
            conn.execute("DELETE FROM model_answers WHERE task_id = ? AND step = ?", (task_id, step))


def repair_truncated_display_titles(db_path: Path | str = DEFAULT_DB_PATH) -> int:
    """Put back titles an earlier suffix rule cut at their first dot.

    Only rows whose stored display title is exactly the raw title's text before
    a dot are touched, so a title the user chose is left as it is.
    """
    ensure_job_db(db_path)
    changed = 0
    with sqlite_connection(Path(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT task_id, result_json, metadata_json FROM jobs"
            " WHERE json_extract(metadata_json, '$.display_title') IS NOT NULL"
            " AND json_extract(metadata_json, '$.raw_title')"
            " LIKE json_extract(metadata_json, '$.display_title') || '.%'"
        ).fetchall()
        for row in rows:
            metadata = _json_loads(row["metadata_json"])
            if not isinstance(metadata, dict):
                continue
            old = str(metadata.get("display_title") or "")
            fixed = display_title_for_user(metadata.get("raw_title")).strip()
            if not fixed or fixed == old:
                continue
            metadata["display_title"] = fixed
            video_source = metadata.get("video_source")
            if isinstance(video_source, dict) and video_source.get("display_title") == old:
                metadata["video_source"] = {**video_source, "display_title": fixed}
            result = _json_loads(row["result_json"])
            if isinstance(result, dict) and result.get("display_title") == old:
                result["display_title"] = fixed
            if isinstance(result, dict):
                text, part, stamp = _stored_result(result)
                conn.execute(
                    "UPDATE jobs SET result_json = ?, list_result_json = ?, list_result_at = ?,"
                    " metadata_json = ? WHERE task_id = ?",
                    (text, part, stamp, _json_dumps(metadata), row["task_id"]),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET metadata_json = ? WHERE task_id = ?",
                    (_json_dumps(metadata), row["task_id"]),
                )
            changed += 1
    return changed


def insert_note_question(
    task_id: str, *, question: str, at: float | None, passage: str, answer: str, model: str,
    passage_at: int | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """One question asked while watching and its answer (``note_question``).
    ``None`` when the task was deleted while the answer was being written:
    nothing is kept for a recording that is gone."""
    ensure_job_db(db_path)
    created = _now_iso()
    with sqlite_connection(Path(db_path)) as conn:
        cursor = conn.execute(
            "INSERT INTO note_questions (created_at, task_id, question, at_seconds, passage, answer, model, passage_at)"
            " SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM jobs WHERE task_id = ?)",
            (created, task_id, question, at, passage or None, answer, model or None, passage_at, task_id),
        )
        if not cursor.rowcount:
            return None
        new_id = int(cursor.lastrowid or 0)
    return _note_question_row((new_id, created, question, at, passage, answer, model, passage_at))


def list_note_questions(task_id: str, *, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """The questions asked about this recording, oldest first."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(
            "SELECT id, created_at, question, at_seconds, passage, answer, model, passage_at FROM note_questions"
            " WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()
    return [_note_question_row(row) for row in rows]


def _note_question_row(row: Any) -> dict[str, Any]:
    # An empty answer is a question waiting for the user's own agent.
    return {"id": int(row[0]), "created_at": str(row[1]), "question": str(row[2]),
            "at": float(row[3]) if row[3] is not None else None, "passage": str(row[4] or ""),
            "answer": str(row[5]), "model": str(row[6] or ""), "pending": not str(row[5]),
            "passageAt": row[7]}


def pending_note_questions(task_id: str | None = None, *, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Questions waiting for the user's own agent, oldest first, each with its task."""
    ensure_job_db(db_path)
    where, args = ("AND task_id = ?", (task_id,)) if task_id else ("", ())
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(
            "SELECT id, created_at, question, at_seconds, passage, answer, model, passage_at, task_id FROM note_questions"
            f" WHERE answer = '' {where} ORDER BY id",
            args,
        ).fetchall()
    return [{**_note_question_row(row), "task_id": str(row[8])} for row in rows]


def answer_note_question(
    task_id: str, question_id: int, *, answer: str, model: str, db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """The agent's answer to a waiting question; ``None`` when there is no such
    question waiting (answered already, cleared, or another recording's)."""
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        cursor = conn.execute(
            "UPDATE note_questions SET answer = ?, model = ? WHERE id = ? AND task_id = ? AND answer = ''",
            (answer, model or None, int(question_id), task_id),
        )
        if not cursor.rowcount:
            return None
        row = conn.execute(
            "SELECT id, created_at, question, at_seconds, passage, answer, model, passage_at FROM note_questions WHERE id = ?",
            (int(question_id),),
        ).fetchone()
    return _note_question_row(row)


def delete_note_questions(task_id: str, *, db_path: Path | str = DEFAULT_DB_PATH) -> int:
    ensure_job_db(db_path)
    with sqlite_connection(Path(db_path)) as conn:
        cursor = conn.execute("DELETE FROM note_questions WHERE task_id = ?", (task_id,))
        return int(cursor.rowcount or 0)


def delete_jobs(
    task_ids: list[str] | tuple[str, ...],
    db_path: Path | str = DEFAULT_DB_PATH,
    client_id: str | None = None,
) -> int:
    ids = [str(task_id).strip() for task_id in task_ids if str(task_id).strip()]
    if not ids:
        return 0
    ensure_job_db(db_path)
    placeholders = ",".join("?" for _ in ids)
    params: list[Any] = list(ids)
    where = f"task_id IN ({placeholders})"
    if client_id is not None:
        where += " AND client_id = ?"
        params.append(client_id)
    with sqlite_connection(Path(db_path)) as conn:
        rows = conn.execute(f"SELECT task_id FROM jobs WHERE {where}", params).fetchall()
        allowed_ids = [str(row[0]) for row in rows]
        if allowed_ids:
            step_placeholders = ",".join("?" for _ in allowed_ids)
            conn.execute(f"DELETE FROM job_steps WHERE task_id IN ({step_placeholders})", allowed_ids)
            conn.execute(f"DELETE FROM model_answers WHERE task_id IN ({step_placeholders})", allowed_ids)
            conn.execute(f"DELETE FROM note_questions WHERE task_id IN ({step_placeholders})", allowed_ids)
        cursor = conn.execute(f"DELETE FROM jobs WHERE {where}", params)
        return int(cursor.rowcount or 0)


# The values the summary_status column may carry: the note's own state. Link
# downloads once wrote their progress text here ("正在保存视频信息"), and rows
# from that time still hold it, so reads drop anything else.
NOTE_STATUSES = frozenset({"pending", "running", "completed", "failed", "skipped"})


def _note_status(value: Any) -> str | None:
    return value if isinstance(value, str) and value in NOTE_STATUSES else None


def progress_message_metadata(message: str | None, stage: str | None) -> dict[str, Any]:
    """Metadata keys for a transient progress line (e.g. link download text).

    The line is tied to the stage that wrote it: once the job moves to another
    stage the line is stale, and reads stop surfacing it without anyone having
    to remember to clear it.
    """
    return {"progress_message": message or None, "progress_message_stage": stage or None}


def _progress_message(status: Any, stage: Any, metadata: Any) -> str | None:
    if status not in {"queued", "running"} or not isinstance(metadata, dict):
        return None
    message = metadata.get("progress_message")
    if not isinstance(message, str) or not message.strip():
        return None
    if metadata.get("progress_message_stage") != stage:
        return None
    return message


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    metadata = _json_loads(row["metadata_json"])
    result = normalize_result_for_read(_json_loads(row["result_json"]))
    if isinstance(result, dict):
        # Which note and subtitles this read saw; a save names it back.
        result.update(content_versions(result))
    return {
        "task_id": row["task_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "status": row["status"],
        "client_id": row["client_id"],
        "stage": row["stage"],
        "progress": row["progress"],
        "source_type": row["source_type"],
        "source_filename": row["source_filename"],
        "source_file_size_mb": row["source_file_size_mb"],
        "summary_status": _note_status(row["summary_status"]),
        "error_reason": row["error_reason"],
        "result": result,
        "metadata": metadata,
        "progress_message": _progress_message(row["status"], row["stage"], metadata),
    }


def _step_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "step_key": row["step_key"],
        "step_type": row["step_type"],
        "status": row["status"],
        "priority": row["priority"],
        "run_after_at": row["run_after_at"],
        "locked_at": row["locked_at"],
        "lock_id": row["lock_id"],
        "attempt_count": row["attempt_count"],
        "max_attempts": row["max_attempts"],
        "input": _json_loads(row["input_json"]) or {},
        "result": _json_loads(row["result_json"]),
        "error_reason": row["error_reason"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def _to_judge(survey: dict[str, Any]) -> int:
    """Items of the report's judgement group still waiting for the user
    (``cut_trust``: none once the judge is released)."""
    from backend.core import cut_trust  # it reads this store

    return cut_trust.waiting(survey)


def _agent_cut_summary(state: Any) -> dict[str, Any] | None:
    if not isinstance(state, dict) or not state.get("status"):
        return None
    return {key: state.get(key) for key in ("status", "since", "fallback_reason", "judged_by") if state.get(key)}


def _debreath_summary(state: Any) -> dict[str, Any] | None:
    """The cut's counts for a list row, without its thousands of ranges.

    Absence has to keep meaning "never cut", so this returns None for a task that
    has no cut rather than an empty object — the records page distinguishes the two
    and says so in words.
    """
    if not isinstance(state, dict) or not state:
        return None
    plan = state.get("plan") if isinstance(state.get("plan"), dict) else {}
    survey = state.get("survey") if isinstance(state.get("survey"), dict) else {}
    return {
        # The few cuts the user is asked to confirm (``survey_cut``), with their
        # answers; the model's other decisions stay in the full result.
        # The processing report is read with the task itself; the row says
        # there is one and how many of its items still wait for the user.
        "survey": {
            "has_report": True,
            "to_judge": _to_judge(survey),
            "rerendering": bool(survey.get("rerendering")),
        } if survey.get("report") else None,
        "status": state.get("status"),
        "stage": state.get("stage"),
        "used_for_transcription": state.get("used_for_transcription"),
        "already_cut": bool(state.get("already_cut")) or None,
        "not_worth_rendering": bool(state.get("not_worth_rendering")) or None,
        "not_used_reason": state.get("not_used_reason"),
        "ran_before_transcription": state.get("ran_before_transcription"),
        "render_verified": state.get("render_verified"),
        # Three states, and the card says something for only two of them. None
        # means an upload, where there is no "beside the original" to deliver to
        # and nothing to report. True is the ordinary outcome of the in-place
        # entry — also nothing to report, because a line saying it on every card
        # is a column of the same words. False is the one worth a warning, and
        # the reason has to travel with it or the card can only say "something
        # went wrong".
        "delivered": state.get("delivered"),
        "delivered_name": state.get("delivered_name"),
        "delivery_error": state.get("delivery_error"),
        "plan": {
            "cut_count": plan.get("cut_count"),
            "removed_seconds": plan.get("removed_seconds"),
            "removed_percent": plan.get("removed_percent"),
            "kept_seconds": plan.get("kept_seconds"),
            "source_duration_seconds": plan.get("source_duration_seconds"),
        },
    }


def _note_title(markdown: Any) -> str:
    """The note's first heading line, without its ``#``s; "" when it has none.

    The title an agent's list reports and searches (``note_title_of``). It is
    deliberately not ``note_title.extract_note_title_from_markdown``: that rule
    picks the title a Feishu document gets and skips template section headings,
    while the list shows the note's own first heading, as it always has.
    """
    for line in str(markdown or "").splitlines():
        line = line.strip()
        if line.startswith("#"):
            return line.lstrip("#").strip()
    return ""


def note_title_of(result: Any) -> str:
    """The note's title a list row shows and an agent searches
    (``list_tasks``'s ``note_title``).

    A row read from its list part carries it (``_result_summary``); one built
    from a result passed in by hand is titled from the note it carries.
    """
    if not isinstance(result, dict):
        return ""
    stored = result.get("note_title")
    if isinstance(stored, str):
        return stored
    return _note_title(result.get("summary_markdown"))


def _result_summary(result: Any) -> dict[str, Any] | None:
    result = normalize_result_for_read(result)
    if not isinstance(result, dict):
        return None
    lark_response = result.get("lark_response") if isinstance(result.get("lark_response"), dict) else None
    summary_markdown = result.get("summary_markdown") or ""
    transcript_text = result.get("transcript_text") or result.get("transcript_text_preview") or ""
    # The note's length: kept beside the note when the result has it, else the
    # note's own length (``task_records.note_chars``, the page's ``noteCharsOf``).
    note_chars = result.get("summary_chars")
    if not isinstance(note_chars, (int, float)) or isinstance(note_chars, bool):
        note_chars = len(str(summary_markdown).strip()) if summary_markdown else 0
    return {
        "task_id": result.get("task_id"),
        "status": result.get("status"),
        "filename": result.get("filename"),
        "raw_title": result.get("raw_title"),
        "display_title": result.get("display_title"),
        "audio_duration_seconds": result.get("audio_duration_seconds"),
        "stt_elapsed_seconds": result.get("stt_elapsed_seconds"),
        "stt_realtime_factor": result.get("stt_realtime_factor"),
        "stt_provider": result.get("stt_provider"),
        "stt_provider_label": result.get("stt_provider_label"),
        "stt_model": result.get("stt_model"),
        "stt_speed": result.get("stt_speed"),
        "stt_language": result.get("stt_language"),
        "detected_language": result.get("detected_language"),
        "source_language": result.get("source_language"),
        "subtitle_mode": result.get("subtitle_mode"),
        "translation_status": result.get("translation_status"),
        "translation_error": result.get("translation_error"),
        "summary_status": result.get("summary_status"),
        "summary_error": result.get("summary_error"),
        "summary_skipped": result.get("summary_skipped"),
        # Only the video was asked for: the card says 已下载, not 笔记没生成.
        "download_only": bool(result.get("download_only")),
        # The agent asked for the transcript only (``note_declined``): the list
        # keeps these out of the records above, in their own group.
        "note_declined": bool(result.get("note_declined")),
        "downloaded_file": result.get("downloaded_file"),
        # Why it was skipped (no_model_key): the card says "add a key", not
        # "skipped", for a task that had no model rather than chose none.
        "summary_skipped_reason": result.get("summary_skipped_reason"),
        "summary_markdown": str(summary_markdown)[:240] if summary_markdown else "",
        # The preview above is cut; the list card shows the note's real length.
        "summary_chars": int(note_chars),
        "summary_preview": str(summary_markdown)[:240] if summary_markdown else "",
        # The note's first heading: the title an agent's list shows and
        # searches (``list_tasks``'s ``note_title``). Read from the whole note,
        # not the preview above, so a heading past those 240 characters is
        # still found.
        "note_title": _note_title(summary_markdown),
        "transcript_text": str(transcript_text)[:240] if transcript_text else "",
        "transcript_text_preview": str(transcript_text)[:240] if transcript_text else "",
        "artifacts": result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {},
        # The cut, in counts only. The list is an allowlist on purpose — a result
        # carries megabytes of segments and every list query would read them — but
        # leaving the cut out entirely made the records page report "未剪（旧任务）"
        # for a task that had just been cut, because absence read as "never ran".
        # The ranges stay in the artifact; these are the numbers a card shows.
        "debreath": _debreath_summary(result.get("debreath")),
        # Waiting for the user's agent to judge the cut, or why it stopped
        # waiting (``agent_cut``): the card and the task page say so.
        "agent_cut": _agent_cut_summary(result.get("agent_cut")),
        # Whether Claude is writing the note again: without it the list read a
        # finished task as idle while its note was being rewritten
        # (``task_activity``), and so did the restart guard.
        "visual_note": ({"status": result["visual_note"]["status"]}
                        if isinstance(result.get("visual_note"), dict) and result["visual_note"].get("status")
                        else None),
        # Where the outputs went. A link's cut goes into its folder under the
        # Videos folder and is recorded here, not on the cut; without it the
        # card called that cut "uploaded, left in the app".
        "output_folder": _output_folder_summary(result.get("output_folder")),
        # Which file the transcript and the note belong to. One line each, and the
        # only way a list row can say the note describes the shortened version.
        "transcript_media": result.get("transcript_media"),
        "summary_written_from": result.get("summary_written_from"),
        "note_from_frames": bool(result.get("note_from_frames")),
        # Who wrote the note when it was not the planned writer, and why: the
        # card says "the text model wrote this one (no screenshots)" from these.
        "note_written_by": result.get("note_written_by"),
        "note_fallback_reason": result.get("note_fallback_reason"),
        "lark_response": {"url": lark_response.get("url")} if lark_response and lark_response.get("url") else None,
        "feishu_doc_url": result.get("feishu_doc_url"),
        "lark_error": result.get("lark_error"),
        "source_fingerprint": result.get("source_fingerprint"),
        "playback_audio_available": result.get("playback_audio_available"),
        "source_file_available": result.get("source_file_available"),
        "requested_note_mode": result.get("requested_note_mode"),
        "resolved_note_mode": result.get("resolved_note_mode"),
        "note_mode_chunk_count": result.get("note_mode_chunk_count"),
        "note_mode_segment_count": result.get("note_mode_segment_count"),
        "note_mode_evidence_count": result.get("note_mode_evidence_count"),
        "note_mode_chapter_count": result.get("note_mode_chapter_count"),
        "note_mode_important_evidence_count": result.get("note_mode_important_evidence_count"),
        "note_mode_covered_important_evidence_count": result.get("note_mode_covered_important_evidence_count"),
        "note_mode_coverage_missing_count": result.get("note_mode_coverage_missing_count"),
        "note_mode_plan_reason": result.get("note_mode_plan_reason"),
        "note_mode_plan_confidence": result.get("note_mode_plan_confidence"),
        "note_mode_plan_warnings": result.get("note_mode_plan_warnings"),
        "note_mode_plan_provider": result.get("note_mode_plan_provider"),
        "note_mode_plan_model": result.get("note_mode_plan_model"),
        "note_mode_plan_fallback": result.get("note_mode_plan_fallback"),
        "note_mode_plan_error": result.get("note_mode_plan_error"),
        "note_mode_plan_selected_mode": result.get("note_mode_plan_selected_mode"),
        "prompt_preset": result.get("prompt_preset"),
        "prompt_preset_label": result.get("prompt_preset_label"),
        "imported_from_local_history": result.get("imported_from_local_history"),
    }


def _output_folder_summary(folder: Any) -> dict[str, Any] | None:
    if not isinstance(folder, dict):
        return None
    return {key: folder.get(key) for key in ("path", "cut_path", "error") if folder.get(key)}


def _row_to_summary_dict(row: sqlite3.Row) -> dict[str, Any]:
    listed = row["list_result_json"] if "list_result_json" in row.keys() else None
    if listed is not None:
        stored = _json_loads(listed)
    else:
        stored = _json_loads(row["result_json"])
        if isinstance(stored, dict) and not stored.get("subtitle_mode") and "has_text_zh" in row.keys():
            stored["subtitle_mode"] = "bilingual_zh" if row["has_text_zh"] else "source_only"
    result = _result_summary(stored)
    metadata = _json_loads(row["metadata_json"])
    return {
        "task_id": row["task_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "status": row["status"],
        "client_id": row["client_id"],
        "stage": row["stage"],
        "progress": row["progress"],
        "source_type": row["source_type"],
        "source_filename": row["source_filename"],
        "source_file_size_mb": row["source_file_size_mb"],
        "summary_status": _note_status(row["summary_status"]),
        "error_reason": row["error_reason"],
        "result": result,
        "metadata": metadata,
        "progress_message": _progress_message(row["status"], row["stage"], metadata),
    }


def save_folder_location(job: dict[str, Any], result: dict[str, Any], metadata_changes: dict[str, Any],
                         db_path: Path | str = DEFAULT_DB_PATH) -> bool:
    """Commit paths and their display name together, rejecting a concurrent edit."""
    with sqlite_connection(Path(db_path), timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM jobs WHERE task_id = ?", (job["task_id"],)).fetchone()
        if not row or _row_to_dict(row) != job:
            return False
        metadata = {**(job.get("metadata") or {}), **metadata_changes, MARKS_CHANGED_AT_KEY: marks_changed_stamp()}
        stored = _json_loads(row["result_json"]) or {}
        for key in ("output_folder", "debreath", "compressed_copy", "review_note"):
            if key in result:
                stored[key] = result[key]
        conn.execute(
            "UPDATE jobs SET metadata_json = ?, result_json = ?, list_result_json = ?, list_result_at = ? WHERE task_id = ?",
            (json.dumps(metadata, ensure_ascii=False), *_stored_result(stored), job["task_id"]),
        )
    return True
