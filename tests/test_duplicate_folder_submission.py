"""One folder submitted twice at the same moment is one batch, not two.

Requirement (2026-11-30, ``docs/01-待办.md``「可靠」): two requests for the same
folder both read "no task for these files yet" before either had queued one, so
every recording in it was transcribed twice and two identical records appeared.

The check and the queueing are one step per folder. While two requests overlap,
every recording the first one queued counts as a duplicate for the second — even
one that finished meanwhile, since the user did not ask for it again. A
submission made after the first one returned is the user's own new one and is
queued as such. Different folders never wait for each other.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from backend.core import job_store, task_submission
from backend.core.media_preflight import MediaPreflightResult

_CLIENT = "dup-folder-client"
_ROUTE = "/agent/v1/tasks/local-folder"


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
    """The task stays ``queued`` unless a test says otherwise — what the active
    duplicate check looks at."""

    async def start_behind_queue(*args, **kwargs):
        return False

    monkeypatch.setattr(task_submission, "start_media_job_behind_queue", start_behind_queue)


class _Preflight:
    """Answers preflight, optionally holding chosen paths until released.

    Holding a path keeps its submission at the await before that file's task
    row is written — the window two overlapping submissions share.
    """

    def __init__(self, hold: tuple[Path, ...] = ()) -> None:
        self._held = {str(path) for path in hold}
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, path):
        if str(path) in self._held:
            self.entered.set()
            self.release.wait(timeout=10)
        return MediaPreflightResult(
            format_name="mov", audio_stream_count=1, duration_seconds=60.0, enabled_guards=()
        )


def _folder(base: Path, *names: str) -> Path:
    base.mkdir(parents=True)
    for name in names:
        (base / name).write_bytes(b"not really a video, the preflight is faked")
    return base


def _tasks_for(folder: Path) -> list[dict]:
    """This folder's tasks as the duplicate check reads them."""
    found = []
    for job in job_store.list_jobs(limit=None, client_id=_CLIENT, include_result=False):
        intake = (job.get("metadata") or {}).get("folder_intake") or {}
        if str(intake.get("folder") or "") == str(folder):
            found.append(job)
    return found


def _rows_by_name(body: dict) -> dict[str, dict]:
    return {row["filename"]: row for row in body["tasks"]}


async def _submit(folder: Path) -> dict:
    return await task_submission.queue_local_folder(
        folder, client_id=_CLIENT, raw_options={}, route=_ROUTE
    )


def _watch_second_request(monkeypatch) -> dict:
    """An event set the moment a second request registers on the same folder.

    Waiting on it, instead of on a timer, is what makes the ordering below the
    same on every run: the second request is inside, at the duplicate check's
    door, before the test changes any task's status.
    """
    signal: dict = {"confirmed": None}
    original = task_submission.join_folder_submission

    def watched(client_id, folder):
        burst = original(client_id, folder)
        if burst.callers >= 2 and signal["confirmed"] is not None:
            signal["confirmed"].set()
        return burst

    monkeypatch.setattr(task_submission, "join_folder_submission", watched)
    return signal


def test_two_submissions_of_one_recording_at_the_same_moment_queue_it_once(monkeypatch, tmp_path):
    gate = _Preflight(hold=(tmp_path / "同时" / "第一节.mp4",))
    monkeypatch.setattr(task_submission, "preflight_media_file", gate)
    folder = _folder(tmp_path / "同时", "第一节.mp4")

    async def scenario():
        both = asyncio.gather(_submit(folder), _submit(folder))
        # The first request is at its preflight, which is the boundary the
        # second one used to pass as well; the fix makes it wait instead.
        await asyncio.wait_for(asyncio.to_thread(gate.entered.wait, 5), 5)
        gate.release.set()
        return await both

    first, second = asyncio.run(scenario())

    tasks = _tasks_for(folder)
    assert len(tasks) == 1, "the recording was queued twice"
    assert first["tasks"][0]["status"] == "queued"
    assert second["tasks"][0]["status"] == "duplicate_of_active"
    assert second["tasks"][0]["task_id"] == first["tasks"][0]["task_id"] == tasks[0]["task_id"]


def test_every_recording_in_a_folder_that_arrives_twice_is_queued_once(monkeypatch, tmp_path):
    gate = _Preflight(hold=(
        tmp_path / "一批" / "第一节.mp4",
        tmp_path / "一批" / "第二节.mp4",
    ))
    monkeypatch.setattr(task_submission, "preflight_media_file", gate)
    folder = _folder(tmp_path / "一批", "第一节.mp4", "第二节.mp4")

    async def scenario():
        both = asyncio.gather(_submit(folder), _submit(folder))
        await asyncio.wait_for(asyncio.to_thread(gate.entered.wait, 5), 5)
        gate.release.set()
        return await both

    first, second = asyncio.run(scenario())

    tasks = _tasks_for(folder)
    assert sorted(job["source_filename"] for job in tasks) == ["第一节.mp4", "第二节.mp4"]
    assert len(tasks) == 2, "a recording was queued twice"
    first_by_name = _rows_by_name(first)
    second_by_name = _rows_by_name(second)
    assert set(second_by_name) == set(first_by_name)
    assert {row["task_id"] for row in second_by_name.values()} == {
        row["task_id"] for row in first_by_name.values()
    }, "the second submission started its own tasks"
    assert {row["status"] for row in second["tasks"]} == {"duplicate_of_active"}


def test_a_file_that_finished_during_an_overlapping_submission_still_counts_as_duplicate(
    monkeypatch, tmp_path
):
    """The reviewed gap: the second request only checked queued/running, so a
    file the first request queued and that finished while it waited was queued
    again under a new task id."""
    folder = _folder(tmp_path / "重叠", "a.mp4", "b.mp4")
    gate = _Preflight(hold=(folder / "b.mp4",))
    monkeypatch.setattr(task_submission, "preflight_media_file", gate)
    watch = _watch_second_request(monkeypatch)

    async def scenario():
        watch["confirmed"] = asyncio.Event()
        first = asyncio.create_task(_submit(folder))
        # b's preflight is reached only after a was queued and its row written.
        await asyncio.wait_for(asyncio.to_thread(gate.entered.wait, 5), 5)
        second = asyncio.create_task(_submit(folder))
        await asyncio.wait_for(watch["confirmed"].wait(), 5)
        a_job = next(job for job in _tasks_for(folder) if job["source_filename"] == "a.mp4")
        # The first batch's a.mp4 is done, so the active check no longer sees it.
        job_store.upsert_job(task_id=a_job["task_id"], status="completed", client_id=_CLIENT)
        gate.release.set()
        return await first, await second

    try:
        first_result, second_result = asyncio.run(scenario())
    finally:
        gate.release.set()

    tasks = {job["source_filename"]: job for job in _tasks_for(folder)}
    assert sorted(tasks) == ["a.mp4", "b.mp4"], "the finished recording was queued again"
    assert tasks["a.mp4"]["status"] == "completed"
    first_ids = {row["task_id"] for row in first_result["tasks"]}
    second_by_name = _rows_by_name(second_result)
    assert second_by_name["a.mp4"]["status"] == "duplicate_of_active"
    assert second_by_name["a.mp4"]["task_id"] == tasks["a.mp4"]["task_id"]
    assert second_by_name["b.mp4"]["task_id"] == tasks["b.mp4"]["task_id"]
    assert {row["task_id"] for row in second_result["tasks"]} == first_ids


def test_resubmitting_the_folder_after_the_first_batch_returned_is_a_new_submission(
    monkeypatch, tmp_path
):
    """Overlap is the only thing that counts as duplicate. Once the first batch
    has returned and its tasks are done, submitting the folder again is the
    user asking for another run (decision 6.2)."""
    monkeypatch.setattr(task_submission, "preflight_media_file", _Preflight())
    folder = _folder(tmp_path / "重交", "第一节.mp4")

    first = asyncio.run(_submit(folder))
    first_id = first["tasks"][0]["task_id"]
    job_store.upsert_job(task_id=first_id, status="completed", client_id=_CLIENT)

    again = asyncio.run(_submit(folder))

    assert again["tasks"][0]["status"] == "queued"
    assert again["tasks"][0]["task_id"] != first_id
    assert len(_tasks_for(folder)) == 2


def test_a_second_submission_while_the_first_is_still_active_is_still_a_duplicate(
    monkeypatch, tmp_path
):
    """The sequential answer that already existed must not be lost."""
    monkeypatch.setattr(task_submission, "preflight_media_file", _Preflight())
    folder = _folder(tmp_path / "还排着", "第一节.mp4")

    first = asyncio.run(_submit(folder))
    again = asyncio.run(_submit(folder))

    assert len(_tasks_for(folder)) == 1
    assert again["tasks"][0]["status"] == "duplicate_of_active"
    assert again["tasks"][0]["task_id"] == first["tasks"][0]["task_id"]


def test_two_different_folders_do_not_wait_for_each_other(monkeypatch, tmp_path):
    """One batch must not hold up a submission for another folder."""
    slow = _folder(tmp_path / "慢", "一.mp4")
    quick = _folder(tmp_path / "快", "二.mp4")
    gate = _Preflight(hold=(slow / "一.mp4",))
    monkeypatch.setattr(task_submission, "preflight_media_file", gate)

    async def scenario():
        held = asyncio.create_task(_submit(slow))
        await asyncio.wait_for(asyncio.to_thread(gate.entered.wait, 5), 5)
        quick_result = await asyncio.wait_for(_submit(quick), timeout=2)
        gate.release.set()
        return quick_result, await held

    try:
        quick_result, held_result = asyncio.run(scenario())
    finally:
        gate.release.set()

    assert quick_result["tasks"][0]["status"] == "queued"
    assert held_result["tasks"][0]["status"] == "queued"
