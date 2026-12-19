"""The per-step status Settings opens with, the start page and MCP read too.

Requirements (decision 6.24, owner 2026-10-22):
- each step says who does it now, from the same choice the pipeline makes, so
  the page can never disagree with what a job will do;
- something the person has to fix is listed once at the top and its step is
  marked: an expired Claude login, nothing able to write a note, speaker
  labels switched on without the component;
- an agent asking gets the steps for a task it submits: the cut falls to that
  agent when FluentFlow has no model of its own;
- an environment override of the preset is what is reported, since it wins;
- what stands between a new install and its first recording is listed too: a
  required component missing blocks submitting video and audio, and the
  transcription model not on disk says whether it is missing, downloading or
  failed (with the reason), offering the download where one can start.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.core import claude_code_note, cut_judge, local_intake_flow, visual_note_channel, workflow_status as ws
from backend.local_main import create_local_app


def _channel(name: str, available: bool) -> visual_note_channel.Channel:
    return visual_note_channel.Channel(
        name=name, label=name, model="", unavailable_reason=None if available else "no", write=lambda *a, **k: None,
    )


@pytest.fixture
def no_models(monkeypatch):
    """Nothing configured: no Claude, no picture model, no text key."""
    monkeypatch.setattr(cut_judge, "choose", lambda *a, **k: None)
    monkeypatch.setattr(visual_note_channel, "resolve_channel", lambda *a, **k: _channel(visual_note_channel.CHANNEL_ANTHROPIC_KEY, False))
    monkeypatch.setattr(ws, "local_ai_kwargs", lambda **k: {})
    monkeypatch.setattr(ws, "diarization_status", lambda: {"available": True})
    monkeypatch.setattr(ws, "load_project_env", lambda: None)
    monkeypatch.setattr(ws, "_lark_cli_ready", lambda: True)
    monkeypatch.setattr(ws, "get_preference", lambda name: None)
    monkeypatch.setattr(ws, "_last_note_model", lambda channel: "")
    monkeypatch.setattr(ws, "_missing_components", lambda: [])
    monkeypatch.setattr(ws.speech_model_download, "status", lambda: {"ready": True, "downloading": False, "error": "", "model": "medium"})
    for name in ("YT_DLP_COOKIES_FROM_BROWSER", "YT_DLP_COOKIES_FILE", "FLUENTFLOW_LOCAL_CUT_FIRST", "FLUENTFLOW_SURVEY_FIRST"):
        monkeypatch.delenv(name, raising=False)


def _step(overview, step_id):
    return next(step for step in overview["steps"] if step["id"] == step_id)


def test_lists_every_step_in_the_order_a_recording_goes(no_models):
    ids = [step["id"] for step in ws.workflow_status()["steps"]]
    assert ids == ["intake", "cutting", "transcription", "notes", "outputs", "agent"]


def test_says_claude_decides_the_cut_when_the_pipeline_picks_it(no_models, monkeypatch):
    monkeypatch.setattr(cut_judge, "choose", lambda *a, **k: cut_judge.Judge(visual_note_channel.CHANNEL_SUBSCRIPTION, True, lambda *a: ""))
    summary = _step(ws.workflow_status(), "cutting")["summary"]["zh"]
    assert summary.startswith("Claude（本机已登录的订阅）判断剪哪里，会看截图")


def test_names_the_picture_model_when_that_decides(no_models, monkeypatch):
    monkeypatch.setattr(cut_judge, "choose", lambda *a, **k: cut_judge.Judge("vision:kimi-k2.6", True, lambda *a: ""))
    assert "看图模型 kimi-k2.6" in _step(ws.workflow_status(), "cutting")["summary"]["zh"]


def test_without_a_model_the_page_says_loudness_and_an_agent_hears_it_decides(no_models):
    assert "只按音量剪" in _step(ws.workflow_status(), "cutting")["summary"]["zh"]
    assert "由你正在使用的 agent" in _step(ws.workflow_status(for_agent=True), "cutting")["summary"]["zh"]


def test_reports_the_preset_an_environment_override_sets(no_models, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_PROCESSING_PRESET", "size")
    assert "省空间" in _step(ws.workflow_status(), "cutting")["summary"]["zh"]


def test_claude_writes_the_note_when_its_channel_works(no_models, monkeypatch):
    monkeypatch.setattr(visual_note_channel, "resolve_channel", lambda *a, **k: _channel(visual_note_channel.CHANNEL_SUBSCRIPTION, True))
    monkeypatch.setattr(local_intake_flow, "auto_note_enabled", lambda: True)
    monkeypatch.setattr(claude_code_note, "cli_available", lambda: True)
    monkeypatch.setattr(claude_code_note, "login_state", lambda **k: True)
    overview = ws.workflow_status({"ai_provider": "deepseek"})
    assert _step(overview, "notes")["summary"]["zh"] == "Claude（本机已登录的订阅）结合画面写，照你的笔记风格。"
    # Settings marks the Anthropic key unused on the subscription by this value.
    assert (_step(overview, "notes")["writer"], _step(overview, "notes")["claude_channel"]) == ("claude", "subscription")
    assert overview["attention"] == []


def test_the_note_line_names_the_model_that_wrote_the_last_note(no_models, monkeypatch, tmp_path):
    """The subscription asks for the newest Opus by alias; the model of the
    last finished note on that channel is what the line names, not one whose
    note failed after the model answered (owner, 2026-12-17)."""
    from backend.core import job_store

    db = tmp_path / "jobs.sqlite3"
    channel = visual_note_channel.CHANNEL_SUBSCRIPTION

    def save(task_id, model, status, finished_at, channel=channel):
        job_store.upsert_job(task_id=task_id, status="completed", db_path=db, result={"visual_note": {
            "channel": channel, "model": model, "status": status, "finished_at": finished_at}})

    # Finished last, in another UTC offset; saved (updated) first.
    save("a", "claude-opus-5-5", "completed", "2026-12-10T10:00:00-08:00")
    # Finished earlier, but its task was touched later (an export).
    save("d", "claude-opus-4-9", "completed", "2026-12-10T20:00:00+08:00")
    save("b", "claude-opus-6-0", "failed", "2026-12-11T10:00:00+08:00")
    save("c", "claude-sonnet-5-5", "completed", "2026-12-12T10:00:00+08:00", channel="anthropic_api_key")
    assert job_store.latest_note_model(channel, db_path=db) == "claude-opus-5-5"
    assert job_store.latest_note_model("nobody", db_path=db) == ""
    assert ws._model_name("claude-opus-5-5") == "Opus 5.5"

    monkeypatch.setattr(ws, "_last_note_model", lambda channel: "Opus 5.5")
    monkeypatch.setattr(visual_note_channel, "resolve_channel", lambda *a, **k: _channel(visual_note_channel.CHANNEL_SUBSCRIPTION, True))
    monkeypatch.setattr(local_intake_flow, "auto_note_enabled", lambda: True)
    monkeypatch.setattr(claude_code_note, "cli_available", lambda: True)
    monkeypatch.setattr(claude_code_note, "login_state", lambda **k: True)
    summary = _step(ws.workflow_status({}), "notes")["summary"]["zh"]
    assert summary == "Claude（本机已登录的订阅）结合画面写，照你的笔记风格。上一份笔记用的是 Opus 5.5。"


def test_an_expired_claude_login_is_put_first(no_models, monkeypatch):
    monkeypatch.setattr(visual_note_channel, "resolve_channel", lambda *a, **k: _channel(visual_note_channel.CHANNEL_SUBSCRIPTION, False))
    monkeypatch.setattr(claude_code_note, "cli_available", lambda: True)
    monkeypatch.setattr(claude_code_note, "login_state", lambda **k: False)
    overview = ws.workflow_status()
    assert [item["id"] for item in overview["attention"]] == ["claude-login", "no-writer"]
    assert _step(overview, "notes")["level"] == "attention"


def test_a_text_model_writes_from_the_transcript_only(no_models, monkeypatch):
    # The provider saved in Settings, which local_ai_kwargs falls back to.
    monkeypatch.setattr(ws, "local_ai_kwargs", lambda **k: {"provider": "kimi", "api_key": "sk"})
    summary = _step(ws.workflow_status(), "notes")["summary"]["zh"]
    assert summary == "Kimi（月之暗面）只按转录稿写，不看画面。"


def test_nothing_to_write_a_note_needs_the_person(no_models):
    overview = ws.workflow_status()
    assert _step(overview, "notes")["level"] == "attention"
    assert overview["attention"][0]["target"] == "accounts"


def test_transcript_only_is_a_choice_not_a_problem(no_models):
    overview = ws.workflow_status({"skip_ai_summary": "1"})
    assert _step(overview, "notes")["summary"]["zh"] == "只转录，不写笔记。"
    assert overview["attention"] == []


def test_speaker_labels_on_without_the_component_needs_the_person(no_models, monkeypatch):
    monkeypatch.setattr(ws, "diarization_status", lambda: {"available": False})
    monkeypatch.setattr(ws, "get_preference", lambda name: True if name == "speaker_diarization" else None)
    overview = ws.workflow_status({"skip_ai_summary": "1"})
    assert [item["id"] for item in overview["attention"]] == ["speakers"]
    assert "不区分讲话人" in _step(overview, "transcription")["summary"]["zh"]
    monkeypatch.setattr(ws, "get_preference", lambda name: None)
    assert ws.workflow_status({"skip_ai_summary": "1"})["attention"] == []


def test_the_page_and_an_agent_read_it_over_http(no_models, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", "secret")
    client = TestClient(create_local_app())
    page = client.get("/workflow-status", params={"skip_ai_summary": "1", "default_source": "upload"}).json()
    assert "首页默认停在「本机文件」" in _step(page, "intake")["summary"]["zh"]
    assert client.get("/agent/v1/status").status_code == 401
    agent = client.get("/agent/v1/status", headers={"Authorization": "Bearer secret"}).json()
    assert [row["step"] for row in agent["steps"]][:2] == ["拿到素材", "剪辑"]
    assert "首页默认" not in agent["steps"][0]["now"]


# Review 2026-10-22: each line must match what processing will actually do.

def test_transcript_only_wins_even_when_claude_could_write(no_models, monkeypatch):
    monkeypatch.setattr(visual_note_channel, "resolve_channel", lambda *a, **k: _channel(visual_note_channel.CHANNEL_SUBSCRIPTION, True))
    monkeypatch.setattr(local_intake_flow, "auto_note_enabled", lambda: True)
    monkeypatch.setattr(claude_code_note, "cli_available", lambda: True)
    monkeypatch.setattr(claude_code_note, "login_state", lambda **k: True)
    assert _step(ws.workflow_status({"skip_ai_summary": "1"}), "notes")["summary"]["zh"] == "只转录，不写笔记。"


def test_the_download_login_falls_back_to_the_environment_like_the_download(no_models, monkeypatch):
    assert "不借用浏览器登录" in _step(ws.workflow_status(), "intake")["summary"]["zh"]
    monkeypatch.setenv("YT_DLP_COOKIES_FROM_BROWSER", "chrome:Profile 1")
    assert "借用 Chrome 的登录状态" in _step(ws.workflow_status(), "intake")["summary"]["zh"]
    monkeypatch.setattr(ws, "get_preference", lambda name: "safari" if name == "video_cookies_browser" else None)
    assert "借用 Safari 的登录状态" in _step(ws.workflow_status(), "intake")["summary"]["zh"]


def test_the_cut_line_follows_the_cut_order_processing_uses(no_models, monkeypatch):
    monkeypatch.setattr(cut_judge, "choose", lambda *a, **k: cut_judge.Judge(visual_note_channel.CHANNEL_SUBSCRIPTION, True, lambda *a: ""))
    monkeypatch.setenv("FLUENTFLOW_SURVEY_FIRST", "0")
    assert _step(ws.workflow_status(), "cutting")["summary"]["zh"].startswith("转录前先按音量剪掉空白")
    monkeypatch.setenv("FLUENTFLOW_LOCAL_CUT_FIRST", "0")
    assert _step(ws.workflow_status(), "cutting")["summary"]["zh"].startswith("不自动剪空白")


def test_a_feishu_route_missing_what_it_needs_needs_the_person(no_models, monkeypatch):
    monkeypatch.setattr(ws, "get_preference", lambda name: "openapi" if name == "lark_export_route" else None)
    monkeypatch.setattr(ws, "resolve_secret", lambda value, name: "")
    overview = ws.workflow_status({"skip_ai_summary": "1"})
    assert [item["id"] for item in overview["attention"]] == ["lark-app"]
    assert overview["attention"][0]["target"] == "accounts"
    assert _step(overview, "outputs")["level"] == "attention"


def test_the_automatic_feishu_route_is_fine_with_lark_cli_signed_in(no_models, monkeypatch):
    monkeypatch.setattr(ws, "resolve_secret", lambda value, name: "")
    assert ws.workflow_status({"skip_ai_summary": "1"})["attention"] == []
    monkeypatch.setattr(ws, "_lark_cli_ready", lambda: False)
    assert [item["id"] for item in ws.workflow_status({"skip_ai_summary": "1"})["attention"]] == ["lark-app"]


def test_agent_status_never_requires_a_configured_claude_or_text_model(no_models, monkeypatch):
    def forbidden(*_a, **_k):
        pytest.fail("agent workflow should not resolve a background model")
    monkeypatch.setattr(cut_judge, "choose", forbidden)
    monkeypatch.setattr(visual_note_channel, "resolve_channel", forbidden)
    monkeypatch.setattr(ws, "local_ai_kwargs", forbidden)
    overview = ws.workflow_status(for_agent=True)
    assert _step(overview, "cutting")["judge"] == "agent"
    assert _step(overview, "notes")["writer"] == "agent"


def _model(monkeypatch, **state):
    monkeypatch.setattr(ws.speech_model_download, "status", lambda: {"ready": False, "downloading": False, "error": "", "model": "medium", **state})
    return {item["id"]: item for item in ws.workflow_status()["attention"]}


def test_a_missing_speech_model_offers_the_download_without_blocking(no_models, monkeypatch):
    item = _model(monkeypatch)["speech-model"]
    assert (item["state"], item["action"]) == ("missing", "download_speech_model")
    assert not item.get("blocks_submit")
    assert _step(ws.workflow_status(), "transcription")["level"] == "attention"


def test_a_downloading_speech_model_says_a_recording_can_wait_for_it(no_models, monkeypatch):
    item = _model(monkeypatch, downloading=True)["speech-model"]
    assert (item["state"], item["action"]) == ("downloading", "none")
    assert "现在提交也行" in item["text"]["zh"]


def test_a_failed_download_says_why_and_offers_it_again(no_models, monkeypatch):
    item = _model(monkeypatch, error="Connection refused")["speech-model"]
    assert (item["state"], item["action"]) == ("failed", "download_speech_model")
    assert "Connection refused" in item["text"]["zh"]


@pytest.mark.parametrize("link", [False, True])
def test_readiness_preserves_existing_files(tmp_path, monkeypatch, link):
    root = tmp_path / "data"
    root.mkdir()
    old = root / ".fluentflow-write-check"
    original = tmp_path / "original" if link else old
    original.write_bytes(b"keep")
    if link:
        try:
            old.symlink_to(original)
        except OSError:
            pytest.skip("Cannot create symlinks here")
    monkeypatch.setattr(ws.local_readiness, "app_data_root", lambda: root)
    assert ws.local_readiness._data_dir_writable()[0]
    assert list(root.iterdir()) == [old]
    assert old.is_symlink() == link
    assert original.read_bytes() == b"keep"


def test_readiness_reports_unusable_data_directory(tmp_path, monkeypatch):
    path = tmp_path / "file"
    path.write_bytes(b"keep")
    monkeypatch.setattr(ws.local_readiness, "app_data_root", lambda: path)
    ok, detail = ws.local_readiness._data_dir_writable()
    assert not ok and "FLUENTFLOW_DATA_DIR" in detail
    assert path.read_bytes() == b"keep"


@pytest.mark.parametrize(("platform", "hint"), [("win32", "setup-local.ps1"), ("darwin", "brew install ffmpeg")])
@pytest.mark.parametrize("missing", [{"ffmpeg", "ffprobe"}, {"ffprobe"}, {"ffmpeg"}])
def test_a_missing_required_component_blocks_submitting(no_models, monkeypatch, tmp_path, platform, hint, missing):
    readiness = ws.local_readiness
    monkeypatch.setattr(readiness, "app_data_root", lambda: tmp_path)
    monkeypatch.setattr(readiness, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(readiness, "shutil", SimpleNamespace(which=lambda name: None if name in missing else name))
    monkeypatch.setattr(readiness, "_transcription_checks", lambda: [])
    monkeypatch.setattr(readiness, "_module_available", lambda name: True)
    monkeypatch.setattr(readiness, "_av_conflict", lambda: None)
    monkeypatch.setattr(readiness, "inspect_windows_gpu_runtime", lambda: SimpleNamespace(ready=True))
    failures = readiness.failed_required_checks(readiness.run_readiness_checks())
    assert {check.name for check in failures} == missing
    monkeypatch.setattr(ws, "_missing_components", lambda: failures)
    overview = ws.workflow_status()
    [item] = [item for item in overview["attention"] if item.get("blocks_submit")]
    component = "ffmpeg" if "ffmpeg" in missing else "ffprobe"
    assert item["id"] == f"missing-{component}"
    assert item["blocks_download"] is True
    assert hint in item["text"]["zh"]
    assert f"未找到 {component}" in item["text"]["zh"]
    if "ffmpeg" not in missing:
        assert "未找到 ffmpeg" not in item["text"]["zh"]
    assert _step(overview, "transcription")["level"] == "attention"


def test_a_missing_engine_leaves_the_download_open(no_models, monkeypatch):
    from backend.core.local_readiness import ReadinessCheck

    engine = ReadinessCheck(name="faster-whisper", ok=False, required=True, detail="未安装 faster-whisper。")
    monkeypatch.setattr(ws, "_missing_components", lambda: [engine])
    item = next(item for item in ws.workflow_status()["attention"] if item["id"] == "missing-faster-whisper")
    assert item["blocks_submit"] is True and item["blocks_download"] is False


def test_readers_at_the_same_time_run_the_readiness_check_once(monkeypatch):
    """The data-folder probe is one file; two checks at once delete each
    other's and call a writable folder unwritable."""
    import threading
    import time as clock

    runs = []

    def slow_checks():
        runs.append(1)
        clock.sleep(0.2)
        return []

    monkeypatch.setattr(ws, "_readiness_cache", None)
    monkeypatch.setattr(ws.local_readiness, "run_readiness_checks", slow_checks)
    readers = [threading.Thread(target=ws._missing_components) for _ in range(2)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join(5)
    assert runs == [1]
