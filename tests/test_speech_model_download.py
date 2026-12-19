"""Requirements for the transcription model's download as the page sees it.

- A download this service makes (a first transcription, or the start page's
  button) is reported as under way while it runs, and as nothing once done.
- A failed one keeps its reason until the next attempt, which clears it.
- Starting while one runs, or with the model on disk, starts nothing more.
- The page's button reaches it: POST /speech-model/download.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.core import local_stt_assets, speech_model_download as smd
from backend.core.local_stt import PlannedModel

PLAN = PlannedModel(engine="faster_whisper", model_size="medium", repo_id="Systran/faster-whisper-medium",
                    weights_filename="model.bin", requested_size="medium")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    smd._state.clear()
    smd._errors.clear()
    monkeypatch.setattr(local_stt_assets, "planned_model", lambda *a, **k: PLAN)
    yield
    smd._state.clear()
    smd._errors.clear()


def test_a_download_is_under_way_while_it_runs_and_gone_when_done(monkeypatch):
    here = {"done": False}
    seen = []
    monkeypatch.setattr(local_stt_assets, "is_downloaded", lambda plan: here["done"])

    def ensure(plan):
        seen.append(smd.status())
        here["done"] = True
        return Path("/model.bin")

    monkeypatch.setattr(local_stt_assets, "ensure_downloaded", ensure)
    smd.fetch(PLAN)
    assert seen[0]["downloading"] is True and seen[0]["ready"] is False
    assert smd.status() == {"ready": True, "downloading": False, "error": "", "model": "medium"}


def test_a_failure_keeps_its_reason_until_the_next_attempt(monkeypatch):
    monkeypatch.setattr(local_stt_assets, "is_downloaded", lambda plan: False)
    monkeypatch.setattr(local_stt_assets, "ensure_downloaded", lambda plan: (_ for _ in ()).throw(OSError("No space left on device")))
    with pytest.raises(OSError):
        smd.fetch(PLAN)
    assert smd.status()["error"] == "No space left on device"
    assert smd.status()["downloading"] is False

    gate = threading.Event()
    monkeypatch.setattr(local_stt_assets, "ensure_downloaded", lambda plan: gate.wait(5) and Path("/model.bin"))
    state = smd.start()
    assert state["downloading"] is True and state["error"] == ""
    gate.set()


def test_starting_twice_or_with_the_model_here_starts_nothing_more(monkeypatch):
    calls = []
    gate = threading.Event()
    monkeypatch.setattr(local_stt_assets, "is_downloaded", lambda plan: False)

    def ensure(plan):
        calls.append(plan.repo_id)
        gate.wait(5)
        return Path("/model.bin")

    monkeypatch.setattr(local_stt_assets, "ensure_downloaded", ensure)
    smd.start()
    smd.start()
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "speech-model-download":
            thread.join(5)
    assert calls == [PLAN.repo_id]

    monkeypatch.setattr(local_stt_assets, "is_downloaded", lambda plan: True)
    assert smd.start()["ready"] is True
    assert calls == [PLAN.repo_id]


def test_the_page_starts_it_through_the_service(monkeypatch):
    from backend.local_main import create_local_app

    started = []
    monkeypatch.setattr(smd, "start", lambda: started.append(1) or {"ready": False, "downloading": True, "error": "", "model": "medium"})
    client = TestClient(create_local_app())
    response = client.post("/speech-model/download")
    assert response.status_code == 200
    assert response.json()["downloading"] is True
    assert started == [1]


def test_two_pages_starting_together_start_one_download(monkeypatch):
    calls = []
    gate = threading.Event()
    monkeypatch.setattr(local_stt_assets, "is_downloaded", lambda plan: False)

    def ensure(plan):
        calls.append(plan.repo_id)
        gate.wait(5)
        return Path("/model.bin")

    monkeypatch.setattr(local_stt_assets, "ensure_downloaded", ensure)
    barrier = threading.Barrier(4)

    def page():
        barrier.wait(5)
        smd.start()

    pages = [threading.Thread(target=page) for _ in range(4)]
    for thread in pages:
        thread.start()
    for thread in pages:
        thread.join(5)
    gate.set()
    for thread in threading.enumerate():
        if thread.name == "speech-model-download":
            thread.join(5)
    assert calls == [PLAN.repo_id]


def test_agent_download_requires_access_and_shares_a_running_page_download(monkeypatch):
    from backend.local_main import create_local_app
    from scripts import fluentflow_mcp_server as mcp
    from scripts.fluentflow_mcp import core

    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", "test-model-token")
    monkeypatch.setattr(local_stt_assets, "is_downloaded", lambda plan: False)
    calls = []
    gate = threading.Event()

    def ensure(plan):
        calls.append(plan.repo_id)
        gate.wait(5)
        return Path("/model.bin")

    monkeypatch.setattr(local_stt_assets, "ensure_downloaded", ensure)
    client = TestClient(create_local_app())
    headers = {"x-fluentflow-access-token": "test-model-token"}

    def bridge(method, path, **kwargs):
        response = client.request(method, path, headers=headers)
        assert response.status_code == 200
        return response.json()

    monkeypatch.setattr(core, "_agent_request", bridge)
    try:
        assert client.post("/agent/v1/speech-model/download").status_code == 401
        assert not smd.status()["downloading"]
        smd._state[PLAN.repo_id] = "failed"
        smd._errors[PLAN.repo_id] = "offline"
        assert any("download_speech_model" in line for line in mcp.get_status()["attention"])
        assert mcp.download_speech_model()["downloading"]
        assert client.post("/speech-model/download").json()["downloading"]
        assert mcp.download_speech_model()["error"] == ""
    finally:
        gate.set()
        for thread in threading.enumerate():
            if thread.name == "speech-model-download":
                thread.join(5)
    assert calls == [PLAN.repo_id]
