"""边看边问: what the model is given, what comes back, and the route."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.routers.local_note_question as route
from backend.core import model_usage, note_question

SEGMENTS = [
    {"start": 0.0, "end": 40.0, "text": "开场介绍今天讲向量检索"},
    {"start": 300.0, "end": 340.0, "text": "召回率是找回来的相关文档占全部相关文档的比例"},
    {"start": 700.0, "end": 740.0, "text": "最后讲重排模型"},
]
JOB = {"task_id": "t1", "result": {"display_segments": SEGMENTS}}


class Recorder:
    """Answers like a model and keeps what it was asked and under which part."""

    def __init__(self, answer: str = "召回率是找回来的占全部相关的比例 [05:00]。") -> None:
        self.answer = answer
        self.asked: list[tuple[str, str, str | None, str | None]] = []

    def __call__(self, system: str, user: str) -> str:
        where = model_usage.current()
        self.asked.append((system, user, where.task_id, where.item))
        return self.answer


def test_the_question_is_answered_from_the_transcript_near_the_moment_asked():
    model = Recorder()
    out = note_question.ask(JOB, question="这里的召回率怎么算？", at=310, note="## 召回\n笔记正文", chat=(model, "deepseek/x"))

    assert out == {"answer": model.answer, "model": "deepseek/x"}
    assert len(model.asked) == 1
    system, user, task_id, item = model.asked[0]
    # The whole transcript, timed as the page writes times, and the note.
    assert "[00:00] 开场介绍" in system and "[05:00] 召回率" in system and "[11:40] 最后讲重排" in system
    assert "笔记正文" in system
    # The moment and only the talk around it in the question.
    assert "[05:10]" in user
    assert "召回率是找回来的" in user and "开场介绍" not in user and "重排" not in user
    assert user.endswith("他的问题：这里的召回率怎么算？")
    # Counted as the task's 边看边问.
    assert (task_id, item) == ("t1", "边看边问")


def test_a_follow_up_carries_the_earlier_turns_and_the_same_opening():
    model = Recorder()
    note_question.ask(JOB, question="召回率是什么", at=300, chat=(model, "m"))
    note_question.ask(
        JOB, question="那精确率呢", at=320, chat=(model, "m"),
        history=[{"question": "召回率是什么", "answer": "找回来的比例"}, {"question": "", "answer": "x"}, "junk"],
    )
    (first_system, _, _, _), (second_system, second_user, _, _) = model.asked
    # Same opening, so the provider's cache serves it on the follow-up.
    assert first_system == second_system
    assert "问：召回率是什么\n答：找回来的比例" in second_user
    assert second_user.count("问：") == 1


def test_only_the_last_turns_are_sent():
    model = Recorder()
    history = [{"question": f"问题{i}", "answer": f"回答{i}"} for i in range(10)]
    note_question.ask(JOB, question="再问", chat=(model, "m"), history=history)
    user = model.asked[0][1]
    assert "问题3" not in user and "问题4" in user and "问题9" in user


@pytest.mark.parametrize(("job", "question", "said"), [
    (JOB, "   ", "空"),
    (JOB, "长" * (note_question.MAX_QUESTION + 1), "太长"),
    ({"task_id": "t2", "result": {}}, "问", "还没有转录稿"),
])
def test_a_question_that_cannot_be_asked_is_refused_without_calling_the_model(job, question, said):
    model = Recorder()
    with pytest.raises(note_question.NoteQuestionError, match=said):
        note_question.ask(job, question=question, chat=(model, "m"))
    assert model.asked == []


def test_no_key_says_where_to_add_one(monkeypatch):
    monkeypatch.setattr(note_question, "_default_chat", lambda: None)
    with pytest.raises(note_question.NoteQuestionError, match="设置"):
        note_question.ask(JOB, question="问")


def test_a_failed_call_is_said_in_words():
    def broken(system, user):
        raise RuntimeError("connection reset")

    with pytest.raises(note_question.NoteQuestionError, match="模型没有回答"):
        note_question.ask(JOB, question="问", chat=(broken, "m"))


def test_the_fake_model_answers_it(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_FAKE_MODEL", "1")
    monkeypatch.setattr(model_usage.job_store, "insert_model_call", lambda **row: None)
    from backend.core import ai_summarizer

    chat = ai_summarizer.text_model_chat(provider="deepseek", api_key="sk-test")
    out = note_question.ask(JOB, question="问", chat=(chat, "deepseek/x"))
    assert "假模型" in out["answer"]


def test_clock_matches_the_page():
    assert note_question.clock(214) == "03:34"
    assert note_question.clock(3725) == "1:02:05"


def _client(monkeypatch, job, answer=None, error=None):
    def fake_ask(found, **kwargs):
        if error:
            raise note_question.NoteQuestionError(error)
        return {"answer": answer, "model": "m", "got": kwargs}

    monkeypatch.setattr(route, "get_job", lambda task_id, client_id=None: job)
    monkeypatch.setattr(route.note_question, "ask", fake_ask)
    app = FastAPI()
    app.include_router(route.router)
    return TestClient(app)


def test_route_passes_the_question_and_answers(monkeypatch):
    client = _client(monkeypatch, JOB, answer="答")
    response = client.post("/jobs/t1/ask", json={"question": "q", "at": 12.5, "note": "n", "history": []})
    assert response.status_code == 200
    assert response.json()["answer"] == "答"
    assert response.json()["got"] == {"question": "q", "at": 12.5, "note": "n", "history": []}


def test_route_unknown_task_and_refusal(monkeypatch):
    assert _client(monkeypatch, None).post("/jobs/x/ask", json={"question": "q"}).status_code == 404
    refused = _client(monkeypatch, JOB, error="没有能回答的模型").post("/jobs/t1/ask", json={"question": "q"})
    assert refused.status_code == 409 and "没有能回答的模型" in refused.json()["detail"]
