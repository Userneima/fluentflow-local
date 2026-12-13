import json

from backend.core import study_topics as topics
from backend.routers.agent_v1 import agent_material


def test_study_topics_preserve_published_sources_and_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(topics.runtime_paths, "app_data_root", lambda: tmp_path)
    index = tmp_path / "study-topics.json"
    index.write_text(json.dumps([
        {"title": "Design", "guide": "Review", "url": "https://my.feishu.cn/docx/test", "task_ids": ["a", "b"]},
        {"title": "Other", "url": "javascript:alert(1)", "task_ids": ["d"]},
    ]))
    data = topics.topics_for([{"task_id": "a"}, {"task_id": "c", "metadata": {"study_topic": "Design"}},
                              {"task_id": "d"}, {"task_id": "e"}])
    assert set(data) == {"a", "c", "d"}
    assert data["a"]["covered"] and not data["c"]["covered"]
    assert data["a"]["url"] == data["c"]["url"] == "https://my.feishu.cn/docx/test"
    assert not data["d"]["url"]
    index.write_text("invalid")
    assert topics.topics_for([{"task_id": "a"}]) == {}


def test_agent_chooses_topic_only_for_short_recordings(tmp_path, monkeypatch):
    monkeypatch.setattr(topics.runtime_paths, "app_data_root", lambda: tmp_path)
    rows = [{"metadata": {"study_topic": "Design"}}]
    monkeypatch.setattr(topics.job_store, "list_job_summaries", lambda **kwargs: rows)
    saved = []
    monkeypatch.setattr(topics.job_store, "update_job_metadata", lambda key, meta: saved.append((key, meta)))
    job = {"task_id": "a", "result": {"audio_duration_seconds": 900}}
    assert topics.guidance(job)["study_topic"]["existing"] == ["Design"]
    monkeypatch.setattr(agent_material.agent_note, "save", lambda *args, **kw: job)
    monkeypatch.setattr(agent_material, "_current_versions", lambda *args: {})
    monkeypatch.setattr(agent_material, "_alignment_next", lambda *args: None)
    for seconds in [900, 901, 0]:
        job["result"]["audio_duration_seconds"] = seconds
        agent_material.save_agent_note(None, "a", {"study_topic": "Design"})
    assert saved == [("a", {"study_topic": "Design"})]
    assert topics.guidance(job) == {}
