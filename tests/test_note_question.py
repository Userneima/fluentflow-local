"""边看边问: what the model is given, who answers, how the answer comes back
and is kept, and the route."""

from __future__ import annotations

import json
import sys
import threading
import time
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.routers.local_note_question as route
from backend.core import claude_code_note, claude_text, job_store, model_usage, note_question, note_question_long

SEGMENTS = [
    {"start": 0.0, "end": 40.0, "text": "开场介绍今天讲向量检索"},
    {"start": 300.0, "end": 340.0, "text": "召回率是找回来的相关文档占全部相关文档的比例"},
    {"start": 700.0, "end": 740.0, "text": "最后讲重排模型"},
]


def _job() -> dict:
    task_id = f"ask-{uuid.uuid4().hex[:8]}"
    job_store.upsert_job(task_id=task_id, status="completed")
    return {"task_id": task_id, "result": {"display_segments": SEGMENTS}}


class Model:
    """Answers in pieces like a streamed model; keeps what it was asked and
    under which task and item it was counted."""

    def __init__(self, pieces=("召回率是", "找回来的占全部相关的比例 [05:00]。")) -> None:
        self.pieces = list(pieces)
        self.asked: list[tuple[str, str, str | None, str | None]] = []

    def __call__(self, system, user, on_text, stopped, on_status=None):
        where = model_usage.current()
        self.asked.append((system, user, where.task_id, where.item))
        for piece in self.pieces:
            on_text(piece)
        return "".join(self.pieces)


def _ask(job, model, question="这里的召回率怎么算？", **kwargs):
    asked = note_question.prepare(job, question=question, answerer=(model, "m"), **kwargs)
    shown: list[str] = []
    turn = note_question.answer(asked, shown.append, threading.Event())
    return asked, turn, shown


def test_the_model_gets_the_transcript_moment_and_selected_passage_but_not_the_note():
    job = _job()
    asked = note_question.prepare(
        job, question="这里的召回率怎么算？", at=310, passage="分子分母",
        answerer=(Model(), "m"),
    )
    # The whole transcript, timed as the page writes times. Not the note: the
    # reader edits it, and the transcript is what the answer is read from.
    assert "[00:00] 开场介绍" in asked.system and "[05:00] 召回率" in asked.system and "[11:40] 最后讲重排" in asked.system
    assert "笔记" not in asked.system
    # A question the recording does not cover is told so.
    assert "视频里没讲到这个" in asked.system
    # The moment and only the talk around it, the passage, then the question.
    assert "[05:10]" in asked.user
    assert "召回率是找回来的" in asked.user and "开场介绍" not in asked.user and "重排" not in asked.user
    assert "他选了这一段来问：\n分子分母" in asked.user
    assert asked.user.endswith("他的问题：这里的召回率怎么算？")


def test_the_answer_is_shown_as_it_is_written_kept_and_counted_under_the_task():
    job = _job()
    model = Model()
    _, turn, shown = _ask(job, model, at=310, passage="分子分母")
    assert shown == model.pieces
    assert turn["answer"] == "召回率是找回来的占全部相关的比例 [05:00]。"
    assert (turn["question"], turn["at"], turn["passage"], turn["model"]) == ("这里的召回率怎么算？", 310.0, "分子分母", "m")
    assert note_question.history(job["task_id"]) == [turn]
    assert model.asked[0][2:] == (job["task_id"], "边看边问")


def test_a_follow_up_carries_the_kept_turns_and_the_same_opening():
    job = _job()
    model = Model()
    first, _, _ = _ask(job, model, question="召回率是什么")
    second, _, _ = _ask(job, model, question="那精确率呢")
    # Same opening, so the provider's cache serves it on the follow-up.
    assert first.system == second.system
    assert "问：召回率是什么\n答：召回率是找回来的占全部相关的比例 [05:00]。" in second.user
    assert second.user.count("问：") == 1


def test_only_the_last_turns_are_sent():
    job = _job()
    for i in range(10):
        job_store.insert_note_question(job["task_id"], question=f"问题{i}", at=None, passage="", answer=f"回答{i}", model="m")
    asked = note_question.prepare(job, question="再问", answerer=(Model(), "m"))
    assert "问题3" not in asked.user and "问题4" in asked.user and "问题9" in asked.user


def test_a_stopped_answer_is_not_kept():
    job = _job()
    stopped = threading.Event()

    def stops(system, user, on_text, flag, on_status=None):
        on_text("一半")
        flag.set()
        return "一半"

    asked = note_question.prepare(job, question="问", answerer=(stops, "m"))
    assert note_question.answer(asked, lambda piece: None, stopped) is None
    assert note_question.history(job["task_id"]) == []


@pytest.mark.parametrize(("result", "question", "said"), [
    ({"display_segments": SEGMENTS}, "   ", "空"),
    ({"display_segments": SEGMENTS}, "长" * (note_question.MAX_QUESTION + 1), "太长"),
    ({}, "问", "还没有转录稿"),
])
def test_a_question_that_cannot_be_asked_is_refused_before_choosing_a_model(monkeypatch, result, question, said):
    monkeypatch.setattr(note_question, "_answerer", lambda: pytest.fail("no model is chosen for it"))
    with pytest.raises(note_question.NoteQuestionError, match=said):
        note_question.prepare({"task_id": "t", "result": result}, question=question)


def test_a_failed_call_is_said_in_words_and_a_spent_allowance_says_no_billed_model_took_over():
    def broken(system, user, on_text, stopped, on_status=None):
        raise RuntimeError("connection reset")

    asked = note_question.prepare(_job(), question="问", answerer=(broken, "m"))
    with pytest.raises(note_question.NoteQuestionError, match="模型没有回答"):
        note_question.answer(asked, lambda piece: None, threading.Event())

    def limited(system, user, on_text, stopped, on_status=None):
        raise claude_code_note._friendly_failure("Claude AI usage limit reached")

    asked = note_question.prepare(_job(), question="问", answerer=(limited, "m"))
    with pytest.raises(note_question.NoteQuestionError, match="没有换用按次计费的模型"):
        note_question.answer(asked, lambda piece: None, threading.Event())


def test_the_subscription_answers_when_chosen_and_is_not_swapped_for_a_key_when_it_cannot(monkeypatch):
    from backend.core import ai_summarizer, visual_note_channel

    monkeypatch.setattr(ai_summarizer, "text_model_stream", lambda **kw: (lambda *a: "key"))
    monkeypatch.setattr(claude_text, "subscription_stream", lambda model, **_: (lambda *a: "sub"))
    stream, name = note_question._answerer()
    assert stream("s", "u", None, None) == "sub" and name == "claude/sonnet（订阅）"

    monkeypatch.setattr(claude_text, "subscription_stream", lambda model, **_: None)
    monkeypatch.setattr(visual_note_channel, "preferred_channel", lambda: visual_note_channel.CHANNEL_SUBSCRIPTION)
    monkeypatch.setattr(claude_code_note, "unavailable_reason", lambda: "这台机器上的 Claude 还没有登录")
    with pytest.raises(note_question.NoteQuestionError, match="还没有登录"):
        note_question._answerer()


def test_without_the_subscription_the_text_model_answers_or_the_users_agent_does(monkeypatch):
    from backend.core import ai_summarizer, visual_note_channel

    monkeypatch.setattr(claude_text, "subscription_stream", lambda model, **_: None)
    monkeypatch.setattr(visual_note_channel, "preferred_channel", lambda: None)
    monkeypatch.setattr(ai_summarizer, "text_model_stream", lambda **kw: (lambda *a: "key"))
    assert note_question._answerer()[0]("s", "u", None, None) == "key"
    monkeypatch.setattr(ai_summarizer, "text_model_stream", lambda **kw: None)
    # No key is required (2026-12-15): the user's own agent answers.
    assert note_question._answerer() == (None, note_question.AGENT)
    assert note_question.answered_by() == "agent"


def test_the_fake_text_model_answers_it_in_pieces(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_FAKE_MODEL", "1")
    from backend.core import ai_summarizer

    stream = ai_summarizer.text_model_stream(provider="deepseek", api_key="sk-test")
    _, turn, shown = _ask(_job(), stream)
    assert "假模型" in turn["answer"] and "".join(shown) == turn["answer"]


def _command_line(script: str) -> list[str]:
    return [sys.executable, "-I", "-c", script]


def test_the_command_line_answer_is_read_piece_by_piece():
    events = [
        {"type": "system"},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "第一段"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "想"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "第二段"}}},
        {"type": "result", "is_error": False, "result": "第一段第二段", "usage": {"input_tokens": 3, "output_tokens": 4}},
    ]
    script = "import sys\nsys.stdin.read()\n" + "".join(f"print({json.dumps(json.dumps(e, ensure_ascii=False))})\n" for e in events)
    shown: list[str] = []
    with model_usage.call(model_usage.ANTHROPIC, "sonnet", model_usage.SUBSCRIPTION) as call:
        answer = claude_text._read_cli_answer(lambda scratch: _command_line(script), "问", shown.append, threading.Event(), call)
    assert shown == ["第一段", "第二段"] and answer == "第一段第二段"


def test_a_web_search_is_said_before_the_answer_begins():
    start = {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "WebSearch"}}}
    other = {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "ToolSearch"}}}
    text = {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "答"}}}
    result = {"type": "result", "is_error": False, "result": "答", "usage": {}}
    script = "import sys\nsys.stdin.read()\n" + "".join(
        f"print({json.dumps(json.dumps(e, ensure_ascii=False))})\n" for e in (other, start, text, result))
    statuses: list[str] = []
    with model_usage.call(model_usage.ANTHROPIC, "sonnet", model_usage.SUBSCRIPTION) as call:
        answer = claude_text._read_cli_answer(
            lambda scratch: _command_line(script), "问", lambda piece: None, threading.Event(), call, on_status=statuses.append)
    assert statuses == ["searching_web"] and answer == "答"


def test_the_subscription_answer_may_search_the_web_and_nothing_else(monkeypatch, tmp_path):
    monkeypatch.delenv("FLUENTFLOW_FAKE_MODEL", raising=False)
    monkeypatch.setattr(claude_text, "preferred_channel", lambda: claude_text.CHANNEL_SUBSCRIPTION)
    monkeypatch.setattr(claude_text, "resolve_channel", lambda _: type("C", (), {"available": True})())
    monkeypatch.setattr(claude_code_note, "cli_path", lambda: "claude")
    lines = {}

    def read(command, user, on_text, stopped, call, on_status=None):
        lines["line"] = command(tmp_path)
        return "答"

    monkeypatch.setattr(claude_text, "_read_cli_answer", read)
    claude_text.subscription_stream("sonnet", web=True)("规矩", "问", lambda piece: None, threading.Event())
    line = lines["line"]
    assert line[line.index("--allowed-tools") + 1] == "WebSearch,WebFetch"
    denied = line[line.index("--disallowed-tools") + 1].split(",")
    assert "WebSearch" not in denied and "WebFetch" not in denied
    assert {"Bash", "Write", "Edit", "Read"} <= set(denied)
    claude_text.subscription_stream("sonnet")("规矩", "问", lambda piece: None, threading.Event())
    assert lines["line"][lines["line"].index("--allowed-tools") + 1] == ""
    # 边看边问 asks for it.
    asked = {}
    monkeypatch.setattr(claude_text, "subscription_stream", lambda model, **kw: asked.update(kw) or (lambda *a: "答"))
    note_question._answerer()
    assert asked == {"web": True}


def test_stopping_ends_the_command_line_and_returns_what_was_written():
    delta = {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "开头"}}}
    script = (
        "import sys, time\nsys.stdin.read()\n"
        f"print({json.dumps(json.dumps(delta, ensure_ascii=False))}, flush=True)\ntime.sleep(30)\n"
    )
    stopped = threading.Event()
    shown: list[str] = []

    def on_text(piece):
        shown.append(piece)
        stopped.set()

    began = time.monotonic()
    with model_usage.call(model_usage.ANTHROPIC, "sonnet", model_usage.SUBSCRIPTION) as call:
        answer = claude_text._read_cli_answer(lambda scratch: _command_line(script), "问", on_text, stopped, call)
    assert answer == "开头" and time.monotonic() - began < 10
    assert not claude_code_note._RUNNING


def test_an_answer_for_a_recording_deleted_meanwhile_is_not_kept():
    job = _job()

    def deleting(system, user, on_text, stopped, on_status=None):
        job_store.delete_jobs([job["task_id"]])
        return "回答"

    asked = note_question.prepare(job, question="问", answerer=(deleting, "m"))
    with pytest.raises(note_question.NoteQuestionError, match="删掉"):
        note_question.answer(asked, lambda piece: None, threading.Event())
    assert note_question.history(job["task_id"]) == []


def test_the_subscription_reads_the_transcript_from_a_file_not_the_command_line(monkeypatch, tmp_path):
    # A long recording's transcript and note do not fit a Windows command line.
    monkeypatch.delenv("FLUENTFLOW_FAKE_MODEL", raising=False)
    monkeypatch.setattr(claude_text, "preferred_channel", lambda: claude_text.CHANNEL_SUBSCRIPTION)
    monkeypatch.setattr(claude_text, "resolve_channel", lambda _: type("C", (), {"available": True})())
    monkeypatch.setattr(claude_code_note, "cli_path", lambda: "claude")
    seen = {}

    def read(command, user, on_text, stopped, call, on_status=None):
        line = command(tmp_path)
        seen["line"] = line
        seen["file"] = (tmp_path / "system.md").read_text(encoding="utf-8")
        return "答"

    monkeypatch.setattr(claude_text, "_read_cli_answer", read)
    system = "转录稿" * 20000
    assert claude_text.subscription_stream("sonnet")(system, "问", lambda piece: None, threading.Event()) == "答"
    assert seen["file"] == system
    assert system not in seen["line"] and "--system-prompt" not in seen["line"]
    assert seen["line"][seen["line"].index("--system-prompt-file") + 1] == str(tmp_path / "system.md")


def test_stopping_ends_the_whole_process_tree(monkeypatch):
    # On Windows claude.cmd starts the Node process that does the asking.
    killed = []
    monkeypatch.setattr(claude_text.process_tree, "kill_tree", lambda process: (killed.append(process), process.kill()))
    script = "import sys, time\nsys.stdin.read()\ntime.sleep(30)\n"
    stopped = threading.Event()
    stopped.set()
    with model_usage.call(model_usage.ANTHROPIC, "sonnet", model_usage.SUBSCRIPTION) as call:
        claude_text._read_cli_answer(lambda scratch: _command_line(script), "问", lambda piece: None, stopped, call)
    assert len(killed) == 1


def test_clock_matches_the_page():
    assert note_question.clock(214) == "03:34"
    assert note_question.clock(3725) == "1:02:05"


def test_a_recording_past_an_hour_writes_every_time_with_its_hour():
    # 2026-12-17: asked about 2:20:24 in a 4.7-hour recording, the model cited
    # [20:24], which the transcript also used for a line before the hour.
    segments = [{"start": 1224, "end": 1300, "text": "前面的话"}, {"start": 8424, "end": 8430, "text": "后面的话"}]
    system, user = note_question.build_prompt(segments=segments, question="问", at=1230)
    assert "[0:20:24] 前面的话" in system and "[2:20:24] 后面的话" in system
    assert "[0:20:30]" in user
    short = [{"start": 1224, "end": 1230, "text": "前面的话"}]
    system, _ = note_question.build_prompt(segments=short, question="问", at=None)
    assert "[20:24] 前面的话" in system


def _client(monkeypatch, job, answerer=None, error=None):
    def prepare(found, **kwargs):
        if error:
            raise note_question.NoteQuestionError(error)
        return note_question.Asked(
            task_id=found["task_id"], question=kwargs["question"], at=kwargs["at"], passage=kwargs["passage"],
            passage_at=kwargs["passage_at"],
            system="s", user="u", stream=answerer, model="m",
        )

    monkeypatch.setattr(route, "get_job", lambda task_id, client_id=None: job)
    monkeypatch.setattr(route.note_question, "prepare", prepare)
    app = FastAPI()
    app.include_router(route.router)
    return TestClient(app)


def _lines(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def test_route_streams_the_answer_keeps_it_and_lists_and_forgets_it(monkeypatch):
    job = _job()
    client = _client(monkeypatch, job, answerer=Model(pieces=("答", "案")))
    response = client.post(f"/jobs/{job['task_id']}/ask", json={"question": "q", "at": 12.5, "passage": "p", "passageAt": 37})
    assert response.status_code == 200
    events = _lines(response)
    assert [e["type"] for e in events] == ["text", "text", "done"]
    assert "".join(e["text"] for e in events[:2]) == "答案"
    assert events[2]["turn"]["passageAt"] == 37
    assert (events[2]["turn"]["question"], events[2]["turn"]["at"], events[2]["turn"]["passage"]) == ("q", 12.5, "p")

    assert client.get(f"/jobs/{job['task_id']}/ask").json()["turns"] == [events[2]["turn"]]
    assert client.delete(f"/jobs/{job['task_id']}/ask").json() == {"deleted": 1}
    assert client.get(f"/jobs/{job['task_id']}/ask").json()["turns"] == []


def test_route_says_a_failure_mid_answer(monkeypatch):
    def broken(system, user, on_text, stopped, on_status=None):
        on_text("半")
        raise RuntimeError("connection reset")

    job = _job()
    events = _lines(_client(monkeypatch, job, answerer=broken).post(f"/jobs/{job['task_id']}/ask", json={"question": "q"}))
    assert [e["type"] for e in events] == ["text", "error"] and "模型没有回答" in events[1]["message"]


def test_route_unknown_task_and_refusal(monkeypatch):
    assert _client(monkeypatch, None).post("/jobs/x/ask", json={"question": "q"}).status_code == 404
    assert _client(monkeypatch, None).get("/jobs/x/ask").status_code == 404
    refused = _client(monkeypatch, _job(), error="没有能回答的模型").post("/jobs/t1/ask", json={"question": "q"})
    assert refused.status_code == 409 and "没有能回答的模型" in refused.json()["detail"]


def test_a_stop_closes_a_paid_models_stream_instead_of_reading_it_to_the_end():
    """Requirement (push review, 2026-12-15): after 停止 the provider stops
    generating, so the rest of the answer is not billed."""
    import threading
    from types import SimpleNamespace

    from backend.core import ai_client
    from backend.core.ai_summarizer import StopStreaming

    stopped = threading.Event()
    read = []

    class Stream:
        closed = False

        def __iter__(self):
            for n in range(100):
                read.append(n)
                if n == 2:
                    stopped.set()
                yield SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=SimpleNamespace(content="字"), finish_reason=None)])

        def close(self):
            Stream.closed = True

    def grew(_text):
        if stopped.is_set():
            raise StopStreaming()

    with pytest.raises(StopStreaming):
        ai_client._read_stream(Stream(), "m", grew)
    assert Stream.closed and len(read) == 3


def _agent_job() -> dict:
    from backend.core.local_request_scope import LOCAL_OWNER_ID

    task_id = f"ask-{uuid.uuid4().hex[:8]}"
    result = {"display_segments": SEGMENTS, "display_title": "向量检索"}
    job_store.upsert_job(task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, result=result)
    return {"task_id": task_id, "result": result}


def test_with_no_model_here_a_question_waits_for_the_users_agent_which_answers_it_once():
    """Requirement (王愉超, 2026-12-15): no key is needed; the user's own agent
    answers with its subscription, from the same material and rules."""
    job = _agent_job()
    _ask(job, Model(pieces=("先前的回答 [05:00]。",)), question="先前问的")
    asked = note_question.prepare(job, question="这里的召回率怎么算？", at=310, passage="召回率", passage_at=0,
                                  answerer=(None, note_question.AGENT))
    waiting = note_question.wait_for_agent(asked)
    assert waiting["passageAt"] == 0
    assert waiting["pending"] and waiting["answer"] == ""

    [item] = note_question.pending(job["task_id"])
    assert (item["question_id"], item["question"], item["at"], item["passage"], item["title"]) == (
        waiting["id"], "这里的召回率怎么算？", "05:10", "召回率", "向量检索")
    assert "召回率是找回来的" in item["around"] and "最后讲重排" not in item["around"]
    assert item["asked_before"] == [{"question": "先前问的", "answer": "先前的回答 [05:00]。"}]

    with pytest.raises(note_question.NoteQuestionError, match="空"):
        note_question.save_agent_answer(job["task_id"], waiting["id"], "  ")
    turn = note_question.save_agent_answer(job["task_id"], waiting["id"], "比例 [05:00]。", "claude-opus")
    assert (turn["answer"], turn["model"], turn["pending"]) == ("比例 [05:00]。", "claude-opus", False)
    assert note_question.pending(job["task_id"]) == []
    with pytest.raises(note_question.NoteQuestionError, match="不在等回答"):
        note_question.save_agent_answer(job["task_id"], waiting["id"], "再答一次")
    with pytest.raises(note_question.NoteQuestionError, match="不在等回答"):
        note_question.save_agent_answer("another-task", waiting["id"], "别的录像")


def test_route_hands_a_question_to_the_agent_when_no_model_answers(monkeypatch):
    job = _job()
    client = _client(monkeypatch, job, answerer=None)
    monkeypatch.setattr(route.note_question, "answered_by", lambda: "agent")
    events = _lines(client.post(f"/jobs/{job['task_id']}/ask", json={"question": "q", "at": 3}))
    assert [e["type"] for e in events] == ["waiting"] and events[0]["turn"]["pending"]
    listed = client.get(f"/jobs/{job['task_id']}/ask").json()
    assert listed["answered_by"] == "agent" and listed["turns"][0]["pending"]


def test_the_agent_lists_and_answers_waiting_questions_over_its_own_route(monkeypatch):
    import backend.routers.local_agent as local_agent
    from backend.core.local_request_scope import LOCAL_OWNER_ID

    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", "ask-token")
    headers = {"x-fluentflow-access-token": "ask-token", "x-fluentflow-client-id": LOCAL_OWNER_ID}
    app = FastAPI()
    app.include_router(local_agent.router)
    client = TestClient(app)
    job = _agent_job()
    waiting = note_question.wait_for_agent(
        note_question.prepare(job, question="q", answerer=(None, note_question.AGENT)))

    listed = client.get(f"/agent/v1/ask-questions?task_id={job['task_id']}", headers=headers).json()
    assert [q["question_id"] for q in listed["questions"]] == [waiting["id"]]
    assert "视频外补充" in listed["rules"] and "转录稿" in listed["rules"]
    every = client.get("/agent/v1/ask-questions", headers=headers).json()["questions"]
    assert waiting["id"] in [q["question_id"] for q in every]

    path = f"/agent/v1/tasks/{job['task_id']}/ask-questions/{waiting['id']}/answer"
    assert client.post(path, headers=headers, json={"answer": "a", "model": "m"}).json()["turn"]["answer"] == "a"
    again = client.post(path, headers=headers, json={"answer": "b"})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "not_waiting"
    assert client.get(f"/agent/v1/ask-questions?task_id={job['task_id']}", headers=headers).json()["questions"] == []


# A recording too long to send whole (decision 6.141). Requirement (王愉超,
# 2026-12-17): a short recording is asked as before; a very long one can be
# asked, from the moment and what the question points at, and the model can
# read more of the transcript when that is not enough; every channel.

@pytest.fixture
def long_past(monkeypatch):
    """A recording of 14 hours counts as long: the real threshold needs some
    36 hours of talk, which only makes the test slow."""
    monkeypatch.setattr(note_question_long, "LONG_CHARS", 200_000)


def _long_job(hours: int = 14) -> dict:
    """Talk every 15 seconds for ``hours``, with a few lines to find."""
    segments = []
    for n in range(hours * 240):
        start = n * 15.0
        segments.append({"start": start, "end": start + 15, "text": f"第{n}句普通的话，讲课内容平平无奇" * 7})
    segments[2] = {**segments[2], "text": "开场先讲今天的安排"}
    segments[9 * 240] = {**segments[9 * 240], "text": "这里第一次提到 LangChain 这个框架"}
    segments[12 * 240] = {**segments[12 * 240], "text": "重排模型把召回的文档再排一遍"}
    task_id = f"ask-long-{uuid.uuid4().hex[:8]}"
    result = {"display_segments": segments}
    job_store.upsert_job(task_id=task_id, status="completed", result=result)
    return {"task_id": task_id, "result": result}


def test_a_short_recording_still_sends_the_whole_transcript():
    job = _job()
    model = Model()
    asked, _, _ = _ask(job, model)
    assert not asked.long and len(model.asked) == 1
    system, _, _, _ = model.asked[0]
    assert "--- 转录稿 ---" in system and "最后讲重排模型" in system and "目录" not in system


def test_a_long_recording_sends_contents_the_moment_and_the_lines_with_the_questions_words(long_past):
    job = _long_job()
    model = Model(pieces=("LangChain 在 [9:00:00] 提过。",))
    asked, turn, shown = _ask(job, model, question="LangChain 在哪里提过？", at=12 * 3600 + 20)
    assert asked.long and len(model.asked) == 1
    system, user, _, _ = model.asked[0]
    assert len(system) < 200_000 / 3
    assert "--- 目录 ---" in system and "[0:00:30] 开场先讲今天的安排" in system
    assert "[9:00:00] 这里第一次提到 LangChain" in user
    assert "他现在播放到 [12:00:20]" in user and "重排模型把召回的文档" in user
    assert user.rstrip().endswith("他的问题：LangChain 在哪里提过？")
    assert shown == ["LangChain 在 [9:00:00] 提过。"] and turn["answer"] == "LangChain 在 [9:00:00] 提过。"
    # The same opening for a follow-up on the recording, for the provider's cache.
    _ask(job, model, question="重排是什么？")
    assert model.asked[1][0] == system


class LookingUp(Model):
    """Asks to read more first, then answers."""

    def __init__(self, lookup: str) -> None:
        super().__init__()
        self.lookup = lookup

    def __call__(self, system, user, on_text, stopped, on_status=None):
        self.asked.append((system, user, None, None))
        reply = self.lookup if len(self.asked) == 1 else "第五小时讲的是第1200句 [5:00:00]。"
        for at in range(0, len(reply), 3):
            on_text(reply[at:at + 3])
        return reply


def test_a_long_recording_model_reads_what_it_asks_for_once_and_only_the_answer_is_shown(long_past):
    job = _long_job()
    model = LookingUp("查原文\n时间 5:00:00-9:59:00\n搜 LangChain\n搜 不存在的词")
    asked, turn, shown = _ask(job, model, question="第五小时讲了什么？")
    assert asked.long and len(model.asked) == 2
    again = model.asked[1][1]
    assert again.startswith(model.asked[0][1])
    read = again.split("你查的原文：", 1)[1]
    assert "[5:00:00] 第1200句" in read and "[5:14:45] 第1259句" in read
    assert "[5:15:15]" not in read, "a stretch is at most fifteen minutes"
    assert "[9:00:00] 这里第一次提到 LangChain" in read
    assert "".join(shown) == "第五小时讲的是第1200句 [5:00:00]。" and "查原文" not in "".join(shown)
    assert turn["answer"] == "第五小时讲的是第1200句 [5:00:00]。"


def test_a_model_that_says_the_whole_transcript_is_too_long_is_asked_the_long_way():
    job = _job()
    calls: list[str] = []

    def model(system, user, on_text, stopped, on_status=None):
        calls.append(system)
        if len(calls) == 1:
            raise RuntimeError("Error code: 400 - This model's maximum context length is 131072 tokens")
        on_text("从目录答 [05:00]。")
        return "从目录答 [05:00]。"

    asked, turn, shown = _ask(job, model)
    assert not asked.long and len(calls) == 2
    assert "--- 转录稿 ---" in calls[0] and "--- 目录 ---" in calls[1]
    assert shown == ["从目录答 [05:00]。"] and turn["answer"] == "从目录答 [05:00]。"

    def broken(system, user, on_text, stopped, on_status=None):
        raise RuntimeError("connection reset")

    with pytest.raises(note_question.NoteQuestionError, match="connection reset"):
        _ask(job, broken)


def test_a_long_recordings_question_tells_the_users_agent_to_read_only_the_pages_it_needs(long_past):
    job = _long_job()
    asked = note_question.prepare(job, question="LangChain 在哪里提过？", at=None,
                                  answerer=(None, note_question.AGENT))
    note_question.wait_for_agent(asked)
    [item] = note_question.pending(job["task_id"])
    assert item["long_recording"] and "read_transcript" in item["how_to_read"]
    assert "[9:00:00] 这里第一次提到 LangChain" in item["matches"]
    short = _agent_job()
    note_question.wait_for_agent(note_question.prepare(short, question="q", answerer=(None, note_question.AGENT)))
    [plain] = note_question.pending(short["task_id"])
    assert "long_recording" not in plain


def test_a_lookup_is_read_only_from_its_first_line_and_kept_within_bounds():
    assert note_question_long.parse_lookup("视频里讲了查原文这件事") is None
    ranges, words = note_question_long.parse_lookup(
        "查原文\n时间 [1:00:00]-[3:00:00]\n时间 10:00-12:00\n搜 甲\n搜 乙\n搜 丙")
    assert ranges == [(3600.0, 4500.0), (600.0, 720.0)] and words == ["甲", "乙"]


def test_a_lookup_gives_a_stretch_asked_by_time_its_share_beside_a_common_word():
    # Push review, 2026-12-17: 400 lines carrying the word dropped the stretch
    # asked for at hour 50 entirely.
    lines = [(n * 15.0, f"第{n}句 常见词" + "内容" * 100) for n in range(400)] + [(50 * 3600.0, "第五十小时讲的东西")]
    found = note_question_long.look_up(lines, [(50 * 3600.0, 50 * 3600.0 + 60)], ["常见词"], note_question.clock)
    assert "第五十小时讲的东西" in found and "[00:00] 第0句" in found
    assert "搜 常见词 的原话太多" in found


def test_an_answer_that_starts_with_the_lookup_word_is_an_answer():
    assert note_question_long.parse_lookup("查原文可以核实这一点 [1:02:03]。") is None
    assert note_question_long.parse_lookup("查原文\n这一段讲的是重排") is None
    assert note_question_long.parse_lookup("查原文：\n搜 重排") == ([], ["重排"])


def test_a_lookup_line_longer_than_its_share_still_comes():
    # Push review, 2026-12-17: a 21,000-character line found by one of two
    # words was reported as not found.
    lines = [(0.0, "甲" * 21_000)]
    found = note_question_long.look_up(lines, [], ["甲", "乙"], note_question.clock)
    assert found.startswith("[00:00] 甲") and "搜 甲 的原话太多" in found


def test_a_long_line_cut_for_a_word_keeps_the_word():
    lines = [(0.0, "甲" * 21_000 + "重排" + "乙" * 100)]
    found = note_question_long.look_up(lines, [], ["重排", "别的"], note_question.clock)
    assert "重排" in found.split("（", 1)[0]


def test_old_questions_survive_position_migration(tmp_path):
    import sqlite3

    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE note_questions (id INTEGER PRIMARY KEY, created_at TEXT, task_id TEXT,"
                     "question TEXT, at_seconds REAL, passage TEXT, answer TEXT, model TEXT)")
        conn.execute("INSERT INTO note_questions VALUES (1, 'then', 't', 'q', 10, 'p', 'a', 'm')")
    job_store.upsert_job(task_id="t", status="completed", db_path=db)
    job_store.insert_note_question("t", question="q2", at=12, passage="p", passage_at=45,
                                   answer="a2", model="m", db_path=db)
    old, new = job_store.list_note_questions("t", db_path=db)
    assert (old["answer"], old["passageAt"], new["passageAt"]) == ("a", None, 45)


def test_stop_during_reasoning_closes_stream_and_counts_as_stopped(monkeypatch):
    from types import SimpleNamespace

    from backend.core import ai_summarizer

    stopped = threading.Event()

    class Stream:
        closed = False

        def __iter__(self):
            stopped.set()
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(reasoning_content="thinking"))])
            pytest.fail("read past the stop request")

        def close(self):
            self.closed = True

    stream = Stream()
    endpoint = SimpleNamespace(create=lambda **kwargs: stream)
    client = SimpleNamespace(base_url="https://api.deepseek.com", chat=SimpleNamespace(completions=endpoint))
    monkeypatch.setattr(ai_summarizer, "_get_client", lambda **kwargs: client)
    answer = ai_summarizer.text_model_stream(provider="deepseek", model="deepseek-chat")
    task_id = _job()["task_id"]
    with model_usage.scope(task_id, "ask"), pytest.raises(ai_summarizer.StopStreaming):
        answer("system", "question", pytest.fail, stopped)
    assert stream.closed
    usage = model_usage.summarize(task_id)
    assert usage["total"]["failed_calls"] == 0
    assert usage["total"]["stopped_calls"] == usage["steps"][0]["stopped_calls"] == 1
