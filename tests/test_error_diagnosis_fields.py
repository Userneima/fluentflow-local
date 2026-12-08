"""The diagnosis of a failure reaches the page with the failure: on a failed
task's row, on its result when the note failed, and on an error response."""

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.core import error_diagnosis_fields


def _fake_diagnoses(monkeypatch):
    calls = []

    def diagnose(raw, *, provider="", source_type=""):
        calls.append((raw, provider, source_type))
        return {"code": "fake", "detail": f"诊断：{raw}", "en": {"detail": f"diagnosed: {raw}"}}

    monkeypatch.setattr(error_diagnosis_fields, "diagnose_error", diagnose)
    return calls


def test_a_failed_task_carries_the_diagnosis_of_its_failure_with_what_it_used(monkeypatch):
    calls = _fake_diagnoses(monkeypatch)
    job = {
        "task_id": "t1", "status": "failed", "error_reason": "401 Unauthorized", "source_type": "video_link",
        "metadata": {"queue_options": {"ai_provider": "deepseek"}}, "result": {"ai_provider": "qwen"},
    }
    out = error_diagnosis_fields.with_error_diagnoses(job)
    assert out["error_diagnosis"]["detail"] == "诊断：401 Unauthorized"
    assert calls == [("401 Unauthorized", "deepseek", "video_link")], "the queued provider comes first, as the page read it"
    assert "error_diagnosis" not in job, "the stored job is not changed"


def test_a_note_that_failed_carries_its_own_diagnosis(monkeypatch):
    calls = _fake_diagnoses(monkeypatch)
    job = {"task_id": "t2", "status": "completed",
           "result": {"summary_error": "余额不足", "ai_provider": "kimi", "source": "local_file"}}
    out = error_diagnosis_fields.with_error_diagnoses(job)
    assert out["result"]["summary_error_diagnosis"]["detail"] == "诊断：余额不足"
    assert out["error_diagnosis"]["detail"] == "诊断：余额不足", "the card shows the note's failure when the task has none"
    assert ("余额不足", "kimi", "local_file") in calls


def test_a_task_with_nothing_wrong_is_left_as_it_is(monkeypatch):
    calls = _fake_diagnoses(monkeypatch)
    job = {"task_id": "t3", "status": "completed", "result": {"summary_markdown": "# 笔记"}}
    assert error_diagnosis_fields.with_error_diagnoses(job) is job
    assert calls == []


def _app():
    app = FastAPI()
    app.add_exception_handler(StarletteHTTPException, error_diagnosis_fields.http_error_with_diagnosis)

    @app.get("/sentence")
    def sentence():
        raise HTTPException(status_code=409, detail="一次最多选 50 个文件", headers={"X-Why": "limit"})

    @app.get("/structured")
    def structured():
        raise HTTPException(status_code=409, detail={"message": "busy", "task_id": "t1"})

    return TestClient(app)


def test_an_error_response_carries_the_diagnosis_of_its_sentence(monkeypatch):
    _fake_diagnoses(monkeypatch)
    response = _app().get("/sentence")
    assert response.status_code == 409
    assert response.headers["X-Why"] == "limit"
    assert response.json() == {"detail": "一次最多选 50 个文件",
                               "diagnosis": {"code": "fake", "detail": "诊断：一次最多选 50 个文件",
                                             "en": {"detail": "diagnosed: 一次最多选 50 个文件"}}}


def test_an_error_whose_detail_is_not_a_sentence_answers_as_before(monkeypatch):
    calls = _fake_diagnoses(monkeypatch)
    client = _app()
    assert client.get("/structured").json() == {"detail": {"message": "busy", "task_id": "t1"}}
    assert client.get("/no-such-route").json() == {"detail": "Not Found", "diagnosis": {
        "code": "fake", "detail": "诊断：Not Found", "en": {"detail": "diagnosed: Not Found"}}}
    assert calls == [("Not Found", "", "")]


def test_a_row_a_button_sends_back_carries_the_diagnosis_too(monkeypatch):
    """Pin, 只在对话里用, 不管了 and 学完了 send the row back and the page
    puts it in its list; without the diagnosis the card loses its words and
    buttons until the next full read (2026-12-07 delivery review)."""
    from backend.routers import local_job_mutation

    _fake_diagnoses(monkeypatch)
    monkeypatch.setattr(local_job_mutation, "list_job_summaries", lambda **_: [])
    monkeypatch.setattr(local_job_mutation, "build_task_snapshot", lambda job: {})
    monkeypatch.setattr(local_job_mutation.task_activity, "activity",
                        lambda job: type("A", (), {"as_dict": lambda self: {}})())
    row = local_job_mutation._task_row({"task_id": "t5", "status": "failed", "error_reason": "没人声"}, None)
    assert row["error_diagnosis"]["detail"] == "诊断：没人声"


def test_a_notes_failure_is_judged_with_the_tasks_provider():
    job = {"task_id": "t1", "status": "completed", "source_type": "video_link",
           "metadata": {"queue_options": {"ai_provider": "deepseek"}},
           "result": {"summary_status": "failed", "summary_error": "Error code: 401 - Incorrect API key provided"}}
    out = error_diagnosis_fields.with_error_diagnoses(job)
    assert out["result"]["summary_error_diagnosis"]["title"] == out["error_diagnosis"]["title"]
    assert "DeepSeek" in out["result"]["summary_error_diagnosis"]["title"]
