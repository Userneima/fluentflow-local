"""What a quiet task gives back to the disk, and what it keeps.

Requirement (owner, 2026-12-15, decision 6.135): once a finished task has had
no change for ``FLUENTFLOW_SOURCE_RETENTION_DAYS`` days (7 by default, 0 keeps
everything) and its verified cut is on disk, the recording before the cut
goes: FluentFlow's own copy, the copy of a link download in its output
folder, and the whole uncut playback audio of a video. Screenshots the note
does not use go too. The note, the transcript, the cut and the used
screenshots stay; a recording read in place from the owner's folder is never
touched; a task without a cut keeps everything. The pass runs after every
finished job through ``task_submission._enforce_local_history_retention``.

``tests/test_job_store_concurrency.py`` checks what the pass *reads*; this
file checks what it does to the files and the record.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.core import job_store
from backend.core.sqlite_connection import sqlite_connection
from backend.core.storage_paths import _artifact_storage_dir, _source_storage_dir, find_source_file
from backend.routers import local_processing as lp  # noqa: F401
from backend.core import task_flow as tf, task_queue as tq, task_submission as ts  # noqa: F401

CLIENT = "retention-flow-test"
NOTE = "# 笔记\n\n![图](/jobs/x/artifacts/frame?file=note_0002_crop_ab12.jpg)\n\n正文"


def _age(task_id: str, days: float) -> None:
    """Make the task's last change ``days`` ago."""
    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with sqlite_connection(Path(job_store.DEFAULT_DB_PATH)) as conn:
        conn.execute("UPDATE jobs SET updated_at = ? WHERE task_id = ?", (when, task_id))


def _task(task_id: str, *, quiet_days: float, cut: bool = True, status: str = "completed",
          video: bool = True, metadata: dict | None = None) -> dict:
    """A finished task with a stored recording, a note, screenshots, the uncut
    playback audio and (unless ``cut=False``) a verified cut."""
    source_dir = _source_storage_dir() / task_id
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "source.mp4").write_bytes(b"the recording")
    artifact_dir = _artifact_storage_dir() / task_id
    frames = artifact_dir / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    for name in ("note_0001.jpg", "note_0002.jpg", "note_0002_crop_ab12.jpg", "note_0003.jpg"):
        (frames / name).write_bytes(b"jpg")
    (artifact_dir / "lecture_audio.mp3").write_bytes(b"uncut audio")
    (artifact_dir / "transcript.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n你好\n", encoding="utf-8")
    (artifact_dir / "过程文件").mkdir(exist_ok=True)
    (artifact_dir / "过程文件" / "写成时的笔记.md").write_text("![](frames/note_0003.jpg)", encoding="utf-8")
    artifacts = {
        "transcript_srt": {"filename": "transcript.srt"},
        "playback_audio": {"filename": "lecture_audio.mp3"},
    }
    result = {
        "task_id": task_id,
        "summary_markdown": NOTE,
        "transcript_text": "你好",
        "artifacts": artifacts,
        "playback_audio_available": True,
        "source_file_available": True,
        "source_file_storage": "local",
        "source_retention_status": "retained",
    }
    if cut:
        name = "debreath/lecture_debreath." + ("mp4" if video else "m4a")
        (artifact_dir / "debreath").mkdir(exist_ok=True)
        (artifact_dir / name).write_bytes(b"cut")
        result["debreath"] = {"status": "completed", "rendered": True, "render_verified": True, "media_filename": name}
        result["transcript_media"] = "debreath_media"
        artifacts["debreath_media"] = {"filename": name}
    job_store.upsert_job(
        task_id=task_id, status=status, client_id=CLIENT, stage="done", progress=100,
        source_filename="lecture.mp4", metadata=metadata or {"route": "/process"}, result=result,
    )
    _age(task_id, quiet_days)
    return {"source_dir": source_dir, "artifact_dir": artifact_dir, "frames": frames}


@pytest.fixture(autouse=True)
def retention_window(monkeypatch):
    monkeypatch.delenv("FLUENTFLOW_SOURCE_RETENTION_DAYS", raising=False)
    yield
    for job in job_store.list_jobs(client_id=CLIENT, limit=100):
        from backend.core.storage_cleanup import cleanup_task_all_files
        cleanup_task_all_files(job["task_id"])
    job_store.delete_jobs([job["task_id"] for job in job_store.list_jobs(client_id=CLIENT, limit=100)], client_id=CLIENT)


def test_a_week_quiet_task_loses_the_recording_and_unused_screenshots_and_keeps_the_rest():
    task = _task("ret-quiet", quiet_days=8)

    outcome = ts._enforce_local_history_retention(CLIENT)

    assert outcome["expired_source_count"] == 1
    assert find_source_file("ret-quiet") is None, "FluentFlow's copy of the recording is gone"
    assert not (task["artifact_dir"] / "lecture_audio.mp3").exists(), "the uncut audio is gone"
    assert (task["artifact_dir"] / "debreath" / "lecture_debreath.mp4").is_file(), "the cut stays"
    assert (task["artifact_dir"] / "transcript.srt").is_file()
    left = sorted(p.name for p in task["frames"].iterdir())
    assert left == ["note_0002.jpg", "note_0002_crop_ab12.jpg", "note_0003.jpg"], \
        "the crop in the note, the frame it was cut from, and a frame a kept md names stay"

    result = job_store.get_job("ret-quiet", client_id=CLIENT)["result"]
    assert result["summary_markdown"] == NOTE
    assert result["source_file_available"] is False
    assert result["source_retention_status"] == "expired"
    assert result["playback_audio_available"] is False
    assert "playback_audio" not in result["artifacts"] and "debreath_media" in result["artifacts"]
    assert result["space_cleanup"]["freed_bytes"] > 0


def test_a_task_changed_within_the_week_is_left_exactly_as_it_was():
    _task("ret-fresh", quiet_days=3)
    before = job_store.get_job("ret-fresh", client_id=CLIENT)

    ts._enforce_local_history_retention(CLIENT)

    assert job_store.get_job("ret-fresh", client_id=CLIENT) == before
    assert find_source_file("ret-fresh") is not None


def test_a_task_without_a_cut_keeps_everything():
    task = _task("ret-uncut", quiet_days=30, cut=False)

    ts._enforce_local_history_retention(CLIENT)

    assert find_source_file("ret-uncut") is not None, "nothing else plays this recording"
    assert (task["artifact_dir"] / "lecture_audio.mp3").is_file()
    assert len(list(task["frames"].iterdir())) == 4


def test_a_task_cut_by_hand_after_transcribing_keeps_the_original_it_plays():
    """Its transcript is on the original's clock, so the editor plays the original."""
    task = _task("ret-hand-cut", quiet_days=30)
    job = job_store.get_job("ret-hand-cut")
    result = {**job["result"], "transcript_media": "source"}
    job_store.upsert_job(task_id="ret-hand-cut", status="completed", client_id=CLIENT, result=result)
    _age("ret-hand-cut", 30)

    ts._enforce_local_history_retention(CLIENT)

    assert find_source_file("ret-hand-cut") is not None
    assert (task["artifact_dir"] / "lecture_audio.mp3").is_file()


def test_a_task_changed_while_the_pass_runs_is_left_alone():
    _task("ret-changed", quiet_days=30)

    def load_after_a_rerun(task_id, client_id=None):
        job = job_store.get_job(task_id, client_id=client_id)
        return {**job, "status": "running"}

    ts.enforce_history_retention(CLIENT, source_days=7, list_jobs=job_store.list_jobs_for_retention,
                                 update_result=ts._record_space_cleanup, load_job=load_after_a_rerun)

    assert find_source_file("ret-changed") is not None


def test_an_audio_task_keeps_its_playback_audio():
    task = _task("ret-audio", quiet_days=30, video=False)

    ts._enforce_local_history_retention(CLIENT)

    assert (task["artifact_dir"] / "lecture_audio.mp3").is_file()
    assert find_source_file("ret-audio") is None


def test_a_running_task_is_never_touched():
    _task("ret-running", quiet_days=30, status="running")

    ts._enforce_local_history_retention(CLIENT)

    assert find_source_file("ret-running") is not None


def test_each_quiet_spell_is_judged_once_and_again_after_a_change():
    task = _task("ret-once", quiet_days=8)
    first = ts._enforce_local_history_retention(CLIENT)
    assert first["expired_source_count"] == 1
    calls = []
    original = job_store.get_job

    def counting(task_id, **kwargs):
        calls.append(task_id)
        return original(task_id, **kwargs)

    second = ts.enforce_history_retention(
        CLIENT, source_days=7, list_jobs=job_store.list_jobs_for_retention,
        update_result=ts._record_space_cleanup, load_job=counting,
    )
    assert second["freed_bytes"] == 0 and calls == [], "a judged task is not loaded again"

    (task["frames"] / "note_0009.jpg").write_bytes(b"new")
    job_store.update_job_result("ret-once", job_store.get_job("ret-once")["result"], client_id=CLIENT)
    _age("ret-once", 9)
    ts._enforce_local_history_retention(CLIENT)
    assert not (task["frames"] / "note_0009.jpg").exists()


@pytest.mark.parametrize("days", ["0", "-3"])
def test_zero_days_keeps_everything(monkeypatch, days):
    monkeypatch.setenv("FLUENTFLOW_SOURCE_RETENTION_DAYS", days)
    task = _task("ret-forever", quiet_days=365)

    ts._enforce_local_history_retention(CLIENT)

    assert find_source_file("ret-forever") is not None
    assert (task["artifact_dir"] / "lecture_audio.mp3").is_file()
    assert len(list(task["frames"].iterdir())) == 4


def test_the_pass_only_looks_at_its_own_client():
    _task("ret-other", quiet_days=30)

    assert ts._enforce_local_history_retention("someone-else")["expired_source_count"] == 0
    assert find_source_file("ret-other") is not None
    assert ts._enforce_local_history_retention(None)["pruned_count"] == 0


# ── a link download: the copy in its output folder goes too, nothing else ───

def _link_task(task_id: str, tmp_path: Path, monkeypatch, *, same_file: bool = True) -> dict:
    root = tmp_path / "短视频"
    monkeypatch.setenv("FLUENTFLOW_LINK_OUTPUT_DIR", str(root))
    folder = root / "讲座"
    folder.mkdir(parents=True)
    task = _task(task_id, quiet_days=8, metadata={"route": "/video-sources"})
    original = folder / "讲座.mp4"
    if same_file:
        os.link(task["source_dir"] / "source.mp4", original)
    else:
        original.write_bytes(b"the recording")
    cut = folder / "讲座_去气口.mp4"
    cut.write_bytes(b"cut")
    job = job_store.get_job(task_id)
    job_store.upsert_job(task_id=task_id, status="completed", client_id=CLIENT,
                         metadata={**job["metadata"], "kept_original_path": str(original),
                                   "video_source_url": "https://example.com/v"},
                         result={**job["result"], "output_folder": {"path": str(folder), "cut_path": str(cut)}})
    _age(task_id, 8)
    return {**task, "original": original, "cut": cut}


def test_a_link_downloads_original_in_its_output_folder_goes_and_the_cut_stays(tmp_path, monkeypatch):
    task = _link_task("ret-link", tmp_path, monkeypatch)

    outcome = ts._enforce_local_history_retention(CLIENT)

    assert not task["original"].exists()
    assert task["cut"].is_file()
    assert outcome["freed_bytes"] >= len(b"the recording")


def test_a_file_in_the_output_folder_that_is_not_the_download_is_kept(tmp_path, monkeypatch):
    task = _link_task("ret-link-other", tmp_path, monkeypatch, same_file=False)

    ts._enforce_local_history_retention(CLIENT)

    assert task["original"].is_file(), "only the very file FluentFlow downloaded is ever removed there"
    assert find_source_file("ret-link-other") is None


def test_a_recording_read_in_place_is_never_touched(tmp_path):
    own = tmp_path / "我的录像.mp4"
    own.write_bytes(b"mine")
    task = _task("ret-inplace", quiet_days=30,
                 metadata={"route": "/process", "local_source": {"original_path": str(own)}})
    (task["source_dir"] / "source.mp4").unlink()
    task["source_dir"].rmdir()

    ts._enforce_local_history_retention(CLIENT)

    assert own.read_bytes() == b"mine"
