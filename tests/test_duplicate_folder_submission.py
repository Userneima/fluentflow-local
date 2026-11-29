"""One folder submitted twice at the same moment is one batch, not two.

Requirement (2026-11-30, ``docs/01-待办.md``「可靠」): two requests for the same
folder both read "no task for these files yet" before either had queued one, so
every recording in it was transcribed twice and two identical records appeared.

The check for an active task and the queueing are one step: a second caller that
arrives while the first is still queueing waits its turn and is answered with the
first one's tasks (``duplicate_of_active``), never with new ones.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from backend.core import job_store, task_submission
from backend.core.media_preflight import MediaPreflightResult

_CLIENT = "dup-folder-client"


@pytest.fixture(autouse=True)
def remove_the_tasks_this_file_queues():
    """The job database is shared by the session; leave nothing behind that a
    later test could pick up as interrupted work."""
    before = {job["task_id"] for job in job_store.list_jobs(limit=None)}
    yield
    after = {job["task_id"] for job in job_store.list_jobs(limit=None)}
    job_store.delete_jobs(sorted(after - before))


@pytest.fixture(autouse=True)
def pipeline_never_starts(monkeypatch):
    """The task stays ``queued`` — what the duplicate check looks at."""

    async def start_behind_queue(*args, **kwargs):
        return False

    monkeypatch.setattr(task_submission, "start_media_job_behind_queue", start_behind_queue)


def _passed_preflight():
    return MediaPreflightResult(
        format_name="mov", audio_stream_count=1, duration_seconds=60.0, enabled_guards=()
    )


class _HeldPreflight:
    """Hold every submission at its first await until released.

    That await is inside ``queue_local_media_file``, after the duplicate check
    has already read the job store: holding here keeps the window the bug lived
    in open until both submissions are inside it. Releasing only after the
    second one arrived (or, under the fix, after it can no longer arrive) is
    what makes the race the same on every run instead of a coin toss.
    """

    def __init__(self) -> None:
        self.arrived = 0
        self._release = threading.Event()

    def preflight(self, _path):
        self.arrived += 1
        self._release.wait(timeout=5)
        return _passed_preflight()

    async def release_once_both_are_here(self) -> None:
        for _ in range(100):
            if self.arrived >= 2:
                break
            await asyncio.sleep(0.01)
        self._release.set()


def _folder(tmp_path: Path, *names: str) -> Path:
    folder = tmp_path / "讲座"
    folder.mkdir()
    for name in names:
        (folder / name).write_bytes(b"not really a video, the preflight is faked")
    return folder


def _tasks_for(folder: Path) -> list[dict]:
    """This folder's tasks as the duplicate check reads them."""
    found = []
    for job in job_store.list_jobs(limit=None, client_id=_CLIENT, include_result=False):
        intake = (job.get("metadata") or {}).get("folder_intake") or {}
        if str(intake.get("folder") or "") == str(folder):
            found.append(job)
    return found


def _submit_twice_at_once(folder: Path, held: _HeldPreflight) -> tuple[dict, dict]:
    async def submit():
        return await task_submission.queue_local_folder(
            folder, client_id=_CLIENT, raw_options={}, route="/agent/v1/tasks/local-folder"
        )

    async def scenario():
        both = asyncio.gather(submit(), submit())
        await held.release_once_both_are_here()
        return await both

    first, second = asyncio.run(scenario())
    return first, second


def test_two_submissions_of_one_recording_at_the_same_moment_queue_it_once(monkeypatch, tmp_path):
    held = _HeldPreflight()
    monkeypatch.setattr(task_submission, "preflight_media_file", held.preflight)
    folder = _folder(tmp_path, "第一节.mp4")

    first, second = _submit_twice_at_once(folder, held)

    tasks = _tasks_for(folder)
    assert len(tasks) == 1, "the recording was queued twice"
    assert first["tasks"][0]["status"] == "queued"
    # Whichever arrived second was answered with the task the first created.
    assert second["tasks"][0]["status"] == "duplicate_of_active"
    assert second["tasks"][0]["task_id"] == first["tasks"][0]["task_id"] == tasks[0]["task_id"]


def test_every_recording_in_a_folder_that_arrives_twice_is_queued_once(monkeypatch, tmp_path):
    held = _HeldPreflight()
    monkeypatch.setattr(task_submission, "preflight_media_file", held.preflight)
    folder = _folder(tmp_path, "第一节.mp4", "第二节.mp4")

    first, second = _submit_twice_at_once(folder, held)

    tasks = _tasks_for(folder)
    assert sorted(job["source_filename"] for job in tasks) == ["第一节.mp4", "第二节.mp4"]
    assert len(tasks) == 2, "a recording was queued twice"
    queued_ids = {row["filename"]: row["task_id"] for row in first["tasks"]}
    duplicates = {row["filename"]: row["task_id"] for row in second["tasks"]}
    assert set(duplicates) == set(queued_ids)
    assert duplicates == queued_ids, "the second submission started its own tasks"


def test_a_second_submission_after_the_first_finished_is_still_answered_with_it(monkeypatch, tmp_path):
    """The change must not turn the existing sequential duplicate answer off."""
    monkeypatch.setattr(task_submission, "preflight_media_file", lambda _path: _passed_preflight())
    folder = _folder(tmp_path, "第一节.mp4")

    first = asyncio.run(task_submission.queue_local_folder(
        folder, client_id=_CLIENT, raw_options={}, route="/agent/v1/tasks/local-folder"
    ))
    again = asyncio.run(task_submission.queue_local_folder(
        folder, client_id=_CLIENT, raw_options={}, route="/agent/v1/tasks/local-folder"
    ))

    assert len(_tasks_for(folder)) == 1
    assert again["tasks"][0]["status"] == "duplicate_of_active"
    assert again["tasks"][0]["task_id"] == first["tasks"][0]["task_id"]
