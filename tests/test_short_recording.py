"""A short recording takes the light way through (owner, 2026-12-11: a
few-minute clip went through everything a three-hour lesson does). In the
user's terms:

- A recording of 30 minutes or less is not cut: nothing waits for the agent to
  judge a cut, FluentFlow does not cut it, the cut step reads skipped
  (2026-12-15; it was 15 minutes before).
- A longer one is cut as before.
- A submission that asked for a cut (cut=true) is cut however short, and so is
  its retry.
- Whoever writes the note (the agent, Claude, a text model) is told the
  recording is short and writes it by the skill's 「短录像」 section; a long
  one's rules say nothing of it.
- An agent sees the length (``minutes``) on the task.
"""

from __future__ import annotations

import asyncio

import pytest

from backend.core import agent_cut, correction_notes, job_store, note_prompt, note_skills, short_recording, task_submission
from backend.routers.agent_v1 import common

from tests.test_transcript_only_no_cut import _run, _steps

_counter = iter(range(10_000))


@pytest.fixture()
def task_id():
    found = f"short-{next(_counter)}"
    yield found
    job_store.delete_jobs([found])


def _transcribed(task_id, seconds, metadata=None):
    job_store.upsert_job(task_id=task_id, status="queued", stage="queued", progress=0,
                         metadata={"cut_judge": "agent", **(metadata or {})},
                         result={"task_id": task_id, "audio_duration_seconds": seconds})


@pytest.mark.parametrize("seconds", [180, 900, 1200, 1800])
def test_a_short_recording_is_not_cut_and_never_waits_for_the_agent(monkeypatch, task_id, seconds):
    _transcribed(task_id, seconds)
    assert short_recording.skip_cut_if_short(task_id, seconds)
    called = _run(monkeypatch, task_id, note=False)
    assert called == {"cut": 0, "agent": 0}
    assert _steps(task_id)["cut"]["status"] == "skipped"
    assert job_store.get_job(task_id)["metadata"]["too_short_to_cut"] is True


def test_a_longer_recording_is_cut_as_before(monkeypatch, task_id):
    _transcribed(task_id, 1801, {"cut_judge": "fluentflow"})
    assert not short_recording.skip_cut_if_short(task_id, 1801)
    called = _run(monkeypatch, task_id, note=False)
    assert called["cut"] == 1
    assert "cut" not in job_store.get_job(task_id)["metadata"]


@pytest.mark.parametrize("metadata", [{"cut": True}, {"folder_intake": {"original_path": "/x/a.mp4", "cut": True}}])
def test_a_short_recording_asked_to_be_cut_is_cut(task_id, metadata):
    _transcribed(task_id, 120, metadata)
    assert not short_recording.skip_cut_if_short(task_id, 120)
    assert not agent_cut.cut_declined(job_store.get_job(task_id))


def test_an_asked_for_cut_goes_with_a_retry(monkeypatch):
    job = {"task_id": "t-cut", "status": "failed", "source_type": "video_link",
           "metadata": {"cut_judge": "agent", "cut": True, "video_source_url": "https://example.com/v/1"}}
    monkeypatch.setattr(task_submission, "get_job", lambda *_a, **_k: job)
    monkeypatch.setattr(task_submission, "_in_place_origin", lambda _job: None)
    monkeypatch.setattr(task_submission, "find_source_file", lambda _task_id: None)
    seen = {}

    async def link_retry(**kwargs):
        seen.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(task_submission, "_retry_link_task", link_retry)
    asyncio.run(task_submission.retry_task("t-cut", client_id=None, local_caller=True))
    assert seen["carry"]["cut"] is True


def test_every_note_writer_is_told_a_short_recording_is_short(task_id):
    _transcribed(task_id, 200)
    rules = note_skills.load_note_skill().rules
    told = "这段录像约 3 分钟，按上面「短录像」一节写"
    assert told in correction_notes.rules_for(task_id, rules)  # the agent and Claude
    assert told in note_prompt.for_text_model(task_id)  # a text model
    assert "## 短录像" in note_skills.default_skill().rules


@pytest.mark.parametrize("seconds", [1200, 3600])
def test_a_long_recordings_rules_say_nothing_of_it(task_id, seconds):
    # 20 minutes is not cut (30 or less) but is written the long way (over 15).
    _transcribed(task_id, seconds)
    assert "短录像」一节写" not in correction_notes.rules_for(task_id, "规则")
    assert "短录像」一节写" not in note_prompt.for_text_model(task_id)


def test_the_agent_sees_the_length(task_id):
    _transcribed(task_id, 200)
    assert common._minutes(job_store.get_job(task_id)) == 3.3
    assert common._minutes({"result": {}}) is None


def test_the_done_answer_says_to_do_a_short_ones_steps_in_the_conversation(task_id):
    _transcribed(task_id, 200)
    assert "without subagents" in common._short_next(job_store.get_job(task_id))
    other = f"{task_id}-long"
    _transcribed(other, 3600)
    try:
        assert common._short_next(job_store.get_job(other)) == ""
    finally:
        job_store.delete_jobs([other])
