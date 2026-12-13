import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

import pytest

from backend.core import topic_feishu as fs, topic_notes as notes, topic_writing, task_activity


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(notes.runtime_paths, "app_data_root", lambda: tmp_path)
    monkeypatch.setattr(notes.test_copy, "enabled", lambda: False)
    monkeypatch.setattr(notes, "_artifact_storage_dir", lambda: tmp_path)
    monkeypatch.setattr(task_activity.task_steps, "steps_of", lambda ids: {})
    rows = {}
    for name in ["first", "done", "skip", "long", "other"]:
        rows[name] = {"task_id": name, "status": "completed", "metadata": {
            "study_topic": "Other" if name == "other" else "Tools",
            "study_skipped": name == "skip", "studied": {"at": "2026"} if name == "done" else None,
        }, "result": {"note_title": name, "audio_duration_seconds": 901 if name == "long" else 900,
                      "summary_markdown": "Read the instructions."}}
    monkeypatch.setattr(notes.job_store, "list_job_summaries", lambda **kwargs: list(rows.values()))
    monkeypatch.setattr(notes.job_store, "get_job", lambda key, **kwargs: rows.get(key))
    monkeypatch.setattr(fs, "current", lambda url: "User text" if url else "")
    monkeypatch.setattr(notes, "_active", {})
    def chat(system, user):
        if "逐条提取" in system:
            return '{"points":[{"line":1,"text":"Read"}]}'
        if "独立审查" in system:
            return '{"passed":true,"issues":[]}'
        return "## Read\nRead the instructions.〔1.1、2.1〕"
    monkeypatch.setattr(notes.claude_text, "subscription_chat", lambda: (chat, notes.claude_text.CHANNEL_SUBSCRIPTION))
    published = []
    def publish(*args):
        published.append(args)
        return "https://my.feishu.cn/docx/abc"
    monkeypatch.setattr(fs, "publish", publish)
    workers = []
    class Worker(notes.threading.Thread):
        def start(self):
            workers.append(self)
    monkeypatch.setattr(notes, "threading", SimpleNamespace(Thread=Worker))
    return rows, workers, published


def test_card_route_and_one_worker_per_topic(setup):
    rows, workers, published = setup
    from backend.routers.local_jobs import router
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    item = client.get("/study-topics").json()["topics"][0]
    assert item["count"] == 2
    for _ in range(2):
        assert client.post("/study-topics", json=item).json()["stage"]
    assert len(workers) == 1
    assert task_activity.activity(rows["first"]).busy
    workers.pop().run()
    assert not task_activity.activity(rows["first"]).busy
    assert len(published) == 1
    assert "task=first" in published[0][-1] and "task=done" in published[0][-1]
    assert client.get("/study-topics").json()["topics"][0]["count"] == 0
    rows["other"]["metadata"]["study_topic"] = "Tools"
    updated = client.get("/study-topics").json()["topics"][0]
    assert updated["url"].endswith("/abc")
    assert updated["count"] == 1
    with pytest.raises(notes.TopicError, match="变化"):
        notes.start("owner", "Tools", item["revision"])


def test_update_includes_only_new_source_and_reads_existing(setup, tmp_path, monkeypatch):
    rows, workers, published = setup
    (tmp_path / "study-topics.json").write_text(json.dumps([
        dict(title="Tools", task_ids=["first"], url="https://my.feishu.cn/docx/old")
    ]))
    monkeypatch.setattr(topic_writing, "synthesize", lambda title, inputs, prev, *args: inputs[0]["id"] + prev)
    state = notes.states("owner")[0]
    assert state["count"] == 1
    notes.start("owner", "Tools", state["revision"])
    workers.pop().run()
    assert "doneUser text" in published[0][-1] and "task=first" not in published[0][-1]
    assert published[0][2].endswith("/old")


def test_blocks_changed_sources_and_test_copies(setup, monkeypatch):
    rows, workers, published = setup
    def changed(*args):
        rows["first"]["result"]["summary_markdown"] = "edited"
        return "draft"
    monkeypatch.setattr(topic_writing, "synthesize", changed)
    revision = notes.states("owner")[0]["revision"]
    notes.start("owner", "Tools", revision)
    workers.pop().run()
    assert not published and "修改" in notes.states("owner")[0]["error"]
    monkeypatch.setattr(notes.test_copy, "enabled", lambda: True)
    with pytest.raises(notes.TopicError):
        notes.start("owner", "Tools", revision)


def test_uncovered_point_cannot_pass_even_if_reviewer_accepts(tmp_path):
    src = [{"title": "Title", "note": "Example", "figures": {}}]
    audit = '{"passed":true,"issues":[]}'
    responses = iter(['{"points":[{"line":1,"text":"point"}]}', "plan", "draft", audit, "draft", audit, "draft", audit])
    with pytest.raises(notes.TopicError, match="修订"):
        topic_writing.synthesize("Title", src, "", tmp_path, lambda *_: next(responses), lambda _: None)


def test_increment_never_overwrites_and_retry_does_not_duplicate(tmp_path, monkeypatch):
    monkeypatch.setattr(notes.test_copy, "enabled", lambda: False)
    doc = ["Manual edits"]
    monkeypatch.setattr(fs, "current", lambda url: doc[0])
    calls = []
    def run(*args, text=None):
        if "+update" in args:
            assert "append" in args
            doc[0] += text
            calls.append(text)
            raise fs.lark_cli_run.LarkCliError("timeout")
        return {"document": {"content": doc[0]}}
    monkeypatch.setattr(fs, "_run", run)
    url = "https://my.feishu.cn/docx/abc"
    with pytest.raises(notes.TopicError, match="修改"):
        fs.publish(tmp_path, "Topic", url, "older", "addition")
    with pytest.raises(fs.lark_cli_run.LarkCliError):
        fs.publish(tmp_path, "Topic", url, "Manual edits", "addition")
    assert fs.publish(tmp_path, "Topic", url, "Manual edits", "addition") == url
    assert len(calls) == 1 and doc[0].startswith("Manual edits")


def test_create_in_personal_library(tmp_path, monkeypatch):
    monkeypatch.setattr(notes.test_copy, "enabled", lambda: False)
    doc = []
    url = "https://my.feishu.cn/docx/abc"
    def run(*args, text=None):
        if "+create" in args:
            assert "my_library" in args
            doc.append(text)
            return {"document": {"url": url}}
        return {"document": {"content": doc[0]}}
    monkeypatch.setattr(fs, "_run", run)
    assert fs.publish(tmp_path, "Topic", "", "", "note") == url
    assert len(doc) == 1


def test_agent_save_joins_published_topic_without_marking_it_covered(setup, monkeypatch, tmp_path):
    from backend.routers.agent_v1 import agent_material
    rows, workers, published = setup
    (tmp_path / "study-topics.json").write_text(json.dumps([
        dict(title="Tools", task_ids=["first", "done"], url="https://my.feishu.cn/docx/old")
    ]))
    assert notes.states("owner")[0]["count"] == 0
    row = rows["other"]
    assert "Tools" in notes.study_topics.guidance(row)["study_topic"]["existing"]
    monkeypatch.setattr(agent_material.agent_note, "save", lambda *args, **kwargs: row)
    monkeypatch.setattr(agent_material, "_current_versions", lambda *args: {})
    monkeypatch.setattr(agent_material, "_alignment_next", lambda *args: None)
    monkeypatch.setattr(notes.job_store, "update_job_metadata", lambda key, meta: rows[key]["metadata"].update(meta))
    agent_material.save_agent_note(None, "other", {"study_topic": "Tools"})
    items = notes.states("owner")
    assert len(items) == 1 and items[0]["count"] == 1 and items[0]["url"].endswith("/old")
    assert not workers and not published


def test_frames_only_from_the_source_job(setup, tmp_path):
    rows, _, _ = setup
    frames = tmp_path / "first" / "frames"
    frames.mkdir(parents=True)
    (frames / "example.png").write_bytes(b"frame")
    rows["first"]["result"]["summary_markdown"] = (
        "![Caption](/jobs/first/artifacts/frame?file=example.png)\n"
        "![Other](/jobs/done/artifacts/frame?file=example.png)\n"
        "![Unsafe](/jobs/first/artifacts/frame?file=../example.png)"
    )
    folder = tmp_path / "abcd"
    folder.mkdir()
    src, = notes._sources("owner", ["first"], folder)
    assert list(src["figures"]) == ["1-1"]
    assert src["note"].count("未取到原图") == 2
    body, pending, missing = fs.lark_cli_images._prepare_images(
        src["figures"]["1-1"], task_id=folder.name, artifact_root=tmp_path, push=folder.name)
    assert not missing and len(pending) == 1 and "⟦FFIMG-abcd-" in body


def test_review_can_fix_a_misleading_qualification(tmp_path):
    src = [{"title": "Observe", "note": "Do not teach immediately.", "figures": {}}]
    draft = "Do not teach immediately.〔1.1〕"
    responses = iter(['{"points":[{"line":1,"text":"Pause"}]}', "plan", "Never teach.〔1.1〕",
                      '{"passed":false,"issues":["Missing immediately"]}', draft, '{"passed":true,"issues":[]}'])
    result = topic_writing.synthesize("Observe", src, "", tmp_path, lambda *_: next(responses), lambda _: None)
    assert result == draft
    assert json.loads((tmp_path / "points.json").read_text())["1.1"]["original"] == src[0]["note"]


def test_no_fallback_to_billed_model(setup, monkeypatch):
    _, workers, published = setup
    monkeypatch.setattr(notes.claude_text, "subscription_chat", lambda: (None, "api"))
    notes.start("owner", "Tools", notes.states("owner")[0]["revision"])
    workers.pop().run()
    assert not published and "订阅" in notes.states("owner")[0]["error"]


def test_absent_delivery_needs_another_confirmation_and_fresh_check(setup, monkeypatch):
    _, workers, published = setup
    item = notes.states("owner")[0]
    folder = notes._root("Tools") / "abcd"
    folder.mkdir(parents=True)
    fs.store(folder.parent / "pending.json", {"run": "abcd", "ids": ["done", "first"], "url": ""})
    fs.store(folder / "delivery.json", {"url": ""})
    (folder / "previous.md").write_text("")
    (folder / "note.md").write_text("Old draft")
    calls = []
    monkeypatch.setattr(fs, "_library", lambda: calls.append(1) or [])
    with pytest.raises(notes.TopicError, match="确认未写入"):
        fs.check_receipt(folder, "Tools", "", "")
    assert not published
    notes.start("owner", "Tools", item["revision"])
    workers.pop().run()
    assert len(calls) == 2 and len(published) == 1
    assert published[0][0] != folder and (folder / "delivery.json").exists()


def test_late_append_is_recognized_instead_of_resent(tmp_path, monkeypatch):
    url = "https://my.feishu.cn/docx/abc"
    fs.store(tmp_path / "delivery.json", {"url": url})
    doc = ["Previous"]
    monkeypatch.setattr(fs, "current", lambda _: doc[0])
    with pytest.raises(notes.TopicError, match="确认未写入"):
        fs.check_receipt(tmp_path, "Title", url, "Previous")
    doc[0] += f"\n整理批次 {tmp_path.name}"
    assert fs.check_receipt(tmp_path, "Title", url, "Previous")["url"] == url
