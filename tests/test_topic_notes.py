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


def test_only_ten_new_studied_notes_trigger_a_read_only_reminder(setup):
    rows, workers, published = setup
    for i in range(9):
        rows[str(i)] = {**rows["done"], "task_id": str(i), "metadata": {**rows["done"]["metadata"], "record_name": f"Lesson {i}"}}
    def tools():
        return next(group for group in notes.states("owner") if group["title"] == "Tools")

    state = tools()
    assert state["remind"] and state["studied_count"] == 10 and state["count"] == 11
    assert {"title": "Lesson 8", "studied": True} in state["additions"]
    assert {"title": "first", "studied": False} in state["additions"]
    rows["8"]["metadata"].pop("studied")
    assert not tools()["remind"]
    rows["8"]["metadata"]["studied"] = {"at": "2026"}
    rows["8"]["metadata"]["study_skipped"] = True
    assert not tools()["remind"]
    rows["8"]["metadata"]["study_skipped"] = False
    notes._root("Tools").mkdir(parents=True)
    fs.store(notes._root("Tools") / "published.json", {"url": "https://example.org/n", "sources": ["done"]})
    assert not tools()["remind"] and tools()["studied_count"] == 9
    assert not workers and not published


def test_card_route_and_one_worker_per_topic(setup):
    rows, workers, published = setup
    from backend.routers.local_jobs import router
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    item = client.get("/study-topics").json()["topics"][0]
    assert item["count"] == 2
    for _ in range(2):
        assert client.post("/study-topics", json={**item, "writer": "claude"}).json()["stage"]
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
        notes.start("owner", "Tools", item["revision"], writer="claude")


def test_update_includes_only_new_source_and_reads_existing(setup, tmp_path, monkeypatch):
    rows, workers, published = setup
    (tmp_path / "study-topics.json").write_text(json.dumps([
        dict(title="Tools", task_ids=["first"], url="https://my.feishu.cn/docx/old")
    ]))
    monkeypatch.setattr(topic_writing, "synthesize", lambda title, inputs, prev, *args: inputs[0]["id"] + prev)
    state = notes.states("owner")[0]
    assert state["count"] == 1
    notes.start("owner", "Tools", state["revision"], writer="claude")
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
    notes.start("owner", "Tools", revision, writer="claude")
    workers.pop().run()
    assert not published and "修改" in notes.states("owner")[0]["error"]
    monkeypatch.setattr(notes.test_copy, "enabled", lambda: True)
    with pytest.raises(notes.TopicError):
        notes.start("owner", "Tools", revision, writer="claude")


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
    notes.start("owner", "Tools", notes.states("owner")[0]["revision"], writer="claude")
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
    notes.start("owner", "Tools", item["revision"], writer="claude")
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


def test_agent_topic_workflow_uses_the_current_writer_and_resumes(setup, monkeypatch):
    from backend.routers.agent_v1.agent_material import router
    from backend.core.local_request_scope import require_local_agent_access
    from scripts.fluentflow_mcp import agent_material
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_local_agent_access] = lambda: None
    client = TestClient(app)
    monkeypatch.setattr(agent_material.core, "_require_local_edition", lambda _: None)
    monkeypatch.setattr(agent_material.core, "_agent_request",
                        lambda method, path, payload, **_: client.post(path, json=payload).json())
    monkeypatch.setattr(notes.claude_text, "subscription_chat", lambda: pytest.fail("unexpected model call"))
    _, workers, sent = setup
    call = agent_material.topic_note
    item = call()["topics"][0]
    assert not workers
    run = call(title=item["title"], revision=item["revision"], publish=True)["run"]
    for answer in ['{"points":[{"line":1,"text":"Read"}]}'] * 2 + [
        "Plan", "Read.〔1.1、2.1〕", '{"passed":true,"issues":[]}']:
        assert not sent
        workers.pop().run()
        assert not notes._active
        prompt = call(run=run)
        assert prompt["status"] == "needs_answer" and prompt["prompt"]
        assert call(run=run, step="stale", answer=answer)["ok"] is False
        assert call(run=run, step=prompt["step"], answer=answer)["status"] == "working"
    workers.pop().run()
    assert call(run=run)["url"].endswith("/abc")
    assert len(sent) == 1 and "Read.〔1.1、2.1〕" in sent[0][-1]


def test_waiting_request_can_be_cancelled_and_rejects_late_answers(setup):
    _, workers, sent = setup
    run = notes.start("owner", "Tools", notes.states("owner")[0]["revision"])["run"]
    workers.pop().run()
    assert notes.states("owner")[0]["waiting"]
    notes.cancel("owner", "Tools", run)
    with pytest.raises(notes.TopicError):
        notes.agent_step("owner", {"run": run})
    assert not workers and not sent


def test_dispatch_only_to_explicit_project_thread(setup, monkeypatch):
    agent = notes.topic_agent
    calls = []
    monkeypatch.setattr(agent, "threads", lambda: [{"id": "chosen"}])
    monkeypatch.setattr(agent, "_cli", lambda: "t3")
    monkeypatch.setattr(agent.subprocess, "run", lambda args, **kw: calls.append(args))
    with pytest.raises(notes.TopicError):
        agent.send("wrong", "f" * 32)
    agent.send("chosen", "a" * 32)
    assert len(calls) == 1 and calls[0][:4] == ["t3", "thread", "send", "chosen"]
    assert "topic_note" in calls[0][-1]


def test_agent_pages_reassemble_long_material():
    prompt = {"step": "test", "prompt": "正文" * 40000}
    pages = [notes.topic_agent.page(prompt, i) for i in range(1, 15)]
    assert "".join(p["prompt"] for p in pages) == prompt["prompt"]
    assert all(len(json.dumps(p, ensure_ascii=False)) < 50000 for p in pages)


def test_card_delivers_ticket_to_selected_thread_once_without_note_content(setup, monkeypatch):
    from backend.routers.local_jobs import router
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app, client=("127.0.0.1", 12345))
    _, workers, published = setup
    calls = []
    monkeypatch.setattr(notes.topic_agent, "send", lambda target, ticket: calls.append((target, ticket)))
    item = client.get("/study-topics").json()["topics"][0]
    data = {"title": item["title"], "revision": item["revision"], "thread": "selected", "writer": "agent"}
    state = client.post("/study-topics", json=data).json()
    assert calls == [("selected", state["run"])]
    assert "Tools" not in state["instruction"] and "Read the instructions" not in state["instruction"]
    assert client.post("/study-topics", json=data).status_code == 409
    assert len(calls) == 1
    workers.pop().run()
    assert notes.agent_step("owner", {"run": state["run"]})["status"] == "needs_answer"
    assert not published


def test_agent_retry_after_invalid_answer_starts_a_clean_batch(setup):
    _, workers, sent = setup
    revision = notes.states("owner")[0]["revision"]
    old = notes.start("owner", "Tools", revision)["run"]
    workers.pop().run()
    original = notes.agent_step("owner", {"run": old})
    notes.agent_step("owner", {"run": old, "step": original["step"], "answer": "invalid JSON"})
    workers.pop().run()
    assert notes.states("owner")[0]["error"] and not sent
    new = notes.start("owner", "Tools", revision)["run"]
    workers.pop().run()
    retry = notes.agent_step("owner", {"run": new})
    assert new != old and retry["step"] != original["step"]
    assert retry["prompt"] == original["prompt"]
    notes.agent_step("owner", {"run": new, "step": retry["step"],
                               "answer": '{"points":[{"line":1,"text":"Read"}]}'})
    workers.pop().run()
    assert "2/2" in notes.agent_step("owner", {"run": new})["stage"]
    assert len(list(notes._root("Tools").glob("*/answer-1.json"))) == 2
    assert not sent
