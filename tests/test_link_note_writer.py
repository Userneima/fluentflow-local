import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import link_note_writer as writer, local_config, local_intake_flow as flow
from backend.routers import local_video_sources as links


def test_link_binding_survives_reload_and_cannot_be_switched_by_submission(tmp_path, monkeypatch):
    file = tmp_path / "preferences.json"
    save = local_config.save_preferences
    read = local_config.get_preference
    monkeypatch.setattr(local_config, "save_preferences", lambda patch: save(patch, file))
    monkeypatch.setattr(local_config, "get_preference", lambda key: read(key, file))
    monkeypatch.setattr(writer, "readiness", lambda agent: None if agent == "codex" else "offline")
    calls = []

    async def submit(**kw):
        from backend.core.queue_options import _queue_options_from_mapping
        options = _queue_options_from_mapping(kw["raw_options"])
        if kw["bound_writer"]:
            options["link_note_writer"] = kw["bound_writer"]
        calls.append(options)
        return {"task_id": "x"}

    monkeypatch.setattr(links, "submit_video_source_job", submit)
    app = FastAPI()
    app.include_router(links.router)
    client = TestClient(app, client=("127.0.0.1", 123))
    path = "/video-sources/note-writer"
    assert "link_note_writer" not in local_config.LOCAL_PREFERENCE_FIELDS
    remote = TestClient(app, client=("192.168.1.7", 123))
    assert not remote.get(path).json()["can_bind"]
    assert remote.put(path, json={"writer": "codex"}).status_code == 403
    assert remote.post("/video-sources/jobs", json={"writer": "configured"}).status_code == 200
    assert calls.pop() == {}
    assert not client.get(path).json()["writer"]
    assert client.put(path, json={"writer": "codex"}).status_code == 200
    assert client.put(path, json={"writer": "claude"}).status_code == 409
    assert client.get(path).json()["writer"] == "codex"
    job = "/video-sources/jobs"
    assert client.post(job, json={"writer": "claude"}).status_code == 409
    for field in ["", "skip_summary", "download_only"]:
        options = {"link_note_writer": "claude"}
        if field:
            options[field] = "true"
        assert client.post(job, json={"options": options}).status_code == 200
    assert calls == [{"link_note_writer": "codex"}, {"skip_summary": "true"}, {"download_only": "true"}]
    client.put(path, json={"writer": "configured"})
    assert client.post(job, json={"writer": "codex"}).status_code == 409
    assert len(calls) == 3
    client.post(job, json={})
    assert calls[-1] == {} and calls[0]["link_note_writer"] == "codex"
    assert client.put(path, json={"writer": "transcript"}).status_code == 200
    assert client.get(path).json()["writer"] == "transcript"
    assert client.post(job, json={"writer": "configured"}).status_code == 409
    assert client.post(job, json={"writer": "transcript"}).status_code == 200
    assert calls[-1] == {"skip_summary": "true"}
    client.post(job, json={"options": {"download_only": "true"}})
    assert calls[-1] == {"download_only": "true"}


def test_clean_codex_process_for_each_link(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "ignored")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "AGENTS.md").write_text("private rules")
    (tmp_path / "auth.json").write_text("{}")
    monkeypatch.setattr(writer, "_binary", lambda: "codex")
    monkeypatch.setattr(writer, "_check_login", lambda *args: None)
    monkeypatch.setattr(writer.test_copy, "enabled", lambda: False)
    records = []
    monkeypatch.setattr(writer.model_usage, "_record", lambda call, *a, **k: records.append(call))
    roots = []

    def fake(cmd, **kw):
        home = Path(kw["env"]["CODEX_HOME"])
        assert not (home / "AGENTS.md").exists()
        assert "OPENAI_API_KEY" not in kw["env"]
        assert "--ephemeral" in cmd and "--ignore-user-config" in cmd and "resume" not in cmd
        assert {"apps", "hooks", "plugins", "shell_tool", "memories", "read-only"} <= set(cmd)
        assert "prior video" not in kw["input"] or not roots
        roots.append(home)
        Path(cmd[cmd.index("--output-last-message")+1]).write_text(json.dumps({"note_markdown": "Note"}))
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "type": "turn.completed", "usage": {"input_tokens": 101, "cached_input_tokens": 80, "output_tokens": 3},
        }))

    monkeypatch.setattr(writer.native, "_run_tracked", fake)
    for text in ["prior video", "second video"]:
        assert writer.write_codex(text, []).markdown == "Note"
    assert [(r.input_tokens, r.cached_input_tokens, r.output_tokens) for r in records] == [(101, 80, 3)] * 2
    assert roots[0] != roots[1] and not any(path.exists() for path in roots)
    assert (tmp_path / "auth.json").read_text() == "{}"


def test_no_fallback_after_disconnect(monkeypatch):
    monkeypatch.setattr(flow, "get_job", lambda *a, **k: {"metadata": {"queue_options": {"link_note_writer": "codex"}}})
    monkeypatch.setattr(writer, "readiness", lambda _: "offline")
    monkeypatch.setattr(flow, "_write_text_note_instead", lambda *a, **k: pytest.fail("fallback"))
    monkeypatch.setattr(flow, "resolve_secret", lambda *a: pytest.fail("api key"))
    changes = []
    monkeypatch.setattr(flow, "_patch_result", lambda task, owner, patch: changes.append(patch))
    monkeypatch.setattr(flow, "upsert_job", lambda **kw: None)
    flow.write_note("x", "local")
    assert changes[-1]["summary_status"] == "failed" and "offline" in changes[-1]["summary_error"]


def test_video_draft_and_review_use_the_bound_writer(monkeypatch):
    monkeypatch.setattr(flow, "get_job", lambda *a, **k: {"metadata": {"queue_options": {"link_note_writer": "codex"}}})
    monkeypatch.setattr(writer, "readiness", lambda _: None)
    monkeypatch.setattr(flow, "resolve_secret", lambda *a: pytest.fail("unexpected key lookup"))
    monkeypatch.setattr(flow, "upsert_job", lambda **kw: None)
    routed = []
    monkeypatch.setattr(flow.visual_note_job, "run_visual_note", lambda task, **kw: routed.append(kw))
    flow.write_note("x", "local")
    assert routed[0]["writer"] is writer.write_codex
    assert routed[0]["checker"][0] is routed[0]["reviser"] is writer.codex
    assert routed[0]["api_key"] is None


def test_captions_keep_the_writer_without_a_text_model(monkeypatch):
    from backend.core import visual_note_job
    monkeypatch.setattr(writer, "readiness", lambda _: None)
    calls = []

    def reply(system, user, frames, *, structured):
        calls.append((user, frames, structured))
        return json.dumps({"note_markdown": "# Testing\n\nObserve the first pause."})

    monkeypatch.setattr(writer, "codex", reply)
    monkeypatch.setattr(visual_note_job, "_covered_draft", lambda draft, *a, **k: (draft, {"checked": True, "revised": True}))
    note = writer.captions("codex", "Observe the first pause.")
    assert note.coverage_checked and note.coverage_revision_used
    assert "first pause" in note.markdown and calls[0][1:] == ([], True)


def test_uncut_link_uses_original_only_when_cutting_disabled(tmp_path, monkeypatch):
    from backend.core import visual_note_job as vn

    source = tmp_path / "clip.mp4"
    source.touch()
    job = {"metadata": {"queue_options": {"link_note_writer": "codex"}}}
    monkeypatch.setattr(vn, "get_job", lambda task: job)
    monkeypatch.setattr(vn, "find_source_file", lambda task: source)
    monkeypatch.setattr(flow, "cut_first_enabled", lambda: False)
    assert vn.cut_media("link", {}).path == source
    monkeypatch.setattr(flow, "cut_first_enabled", lambda: True)
    assert vn.cut_media("link", {}) is None


def test_untrusted_options_cannot_choose_local_subscription():
    from backend.core.queue_options import _queue_options_from_mapping
    options = {"link_note_writer": "codex"}
    assert not _queue_options_from_mapping(options)
    assert _queue_options_from_mapping(options, stored_task=True) == options


def test_fake_and_denied_calls_never_start_codex(monkeypatch):
    monkeypatch.setattr(writer, "_binary", lambda: pytest.fail("no real CLI"))
    monkeypatch.setattr(writer.model_usage, "_record", lambda *a, **k: None)
    monkeypatch.setattr(writer.fake_model, "enabled", lambda: True)
    assert writer.readiness("codex") is None
    assert writer.write_codex("fake", []).markdown
    monkeypatch.setattr(writer.fake_model, "enabled", lambda: False)

    def deny(*args):
        raise writer.model_usage.BudgetExceeded("limit")

    monkeypatch.setattr(writer.model_usage, "_admit", deny)
    with pytest.raises(writer.model_usage.BudgetExceeded):
        writer.codex("check", "test")
