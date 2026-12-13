"""学完了 offers the review note, and writes it once he says yes.

From the requirement (owner, 2026-12-11):

- A lesson he finished should get its review note in Feishu without him
  having to remember to ask for it.
- A note not in Feishu is not offered: nothing is written for it.
- A note in Feishu is offered after the click, and written only after he says
  yes; it then goes to Feishu as any review note does.
- Once only: a lesson that has a review note, or one being written, is not
  offered again; one whose write failed is offered again, with the reason kept.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core import job_store, note_pdf, note_versions, review_note
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers.local_job_mutation import router
from tests.test_review_note import ANSWER, BASE, STEM, FakeChat, _folder

_HEADERS = {"x-fluentflow-client-id": "desktop-a"}
IN_FEISHU = {"via": "lark_cli", "sync": {"doc_id": "doc-1", "sections": []}}


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("FLUENTFLOW_NOTE_SKILL_DIR", str(tmp_path / "skills"))
    monkeypatch.setattr(note_pdf, "markdown_to_pdf", lambda note, title, directory, stem, **_: {
        "pdf_path": str(Path(directory) / f"{stem}.pdf"), "html_path": None})


@pytest.fixture(autouse=True)
def feishu(monkeypatch):
    """The review notes sent to Feishu, by task."""
    sent: list[str] = []
    monkeypatch.setattr(review_note, "_to_feishu", lambda job: sent.append(str(job.get("task_id"))))
    return sent


# Keep the stand-ins local to review_note. Replacing threading.Thread
# process-wide breaks unrelated executor workers during shutdown.
class _Paused:
    def __init__(self, **kwargs):
        pass

    def start(self):
        pass


class _Now:
    """Runs the write on the caller's thread, so the test sees how it ended."""

    def __init__(self, target, name=None, daemon=None):
        self.target = target

    def start(self):
        self.target()


@pytest.fixture
def chat(monkeypatch):
    found = FakeChat()
    monkeypatch.setattr(review_note, "default_chat", lambda: (found, "claude_code_subscription"))
    monkeypatch.setattr(review_note, "threading", SimpleNamespace(Thread=_Now))
    return found


def _task(tmp_path: Path, task_id: str, *, in_feishu: bool = True) -> Path:
    folder = _folder(tmp_path, task_id)
    result = note_versions.declare({"summary_markdown": BASE, "display_title": "课"}, note_versions.GENERATED)
    result["output_folder"] = {"md_path": str(folder / f"{STEM}.md")}
    if in_feishu:
        result["lark_response"] = IN_FEISHU
    job_store.upsert_job(task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID, result=result)
    return folder


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _studied(task_id: str, studied: bool = True) -> dict:
    return _client().post(f"/jobs/{task_id}/studied", json={"studied": studied}, headers=_HEADERS).json()


def _yes(task_id: str):
    return _client().post(f"/jobs/{task_id}/review-note", headers=_HEADERS)


def test_a_note_in_feishu_is_offered_and_written_once_he_says_yes(tmp_path, chat, feishu):
    folder = _task(tmp_path, "t-after-1")

    assert _studied("t-after-1")["review_note_offer"] is True
    assert not (folder / "课_复习笔记.md").exists() and not chat.calls

    answer = _yes("t-after-1")

    assert answer.status_code == 200
    assert (folder / "课_复习笔记.md").read_text(encoding="utf-8").startswith(ANSWER.splitlines()[0])
    assert job_store.get_job("t-after-1")["metadata"][review_note.AUTO_KEY]["state"] == "written"
    assert feishu == ["t-after-1"]
    assert len(chat.calls) == 1


def test_a_note_not_in_feishu_is_not_offered_and_nothing_is_written(tmp_path, chat):
    folder = _task(tmp_path, "t-after-2", in_feishu=False)

    assert _studied("t-after-2")["review_note_offer"] is False
    assert _yes("t-after-2").status_code == 409
    assert not (folder / "课_复习笔记.md").exists() and not chat.calls


def test_studied_again_after_it_was_written_is_not_offered_again(tmp_path, chat):
    _task(tmp_path, "t-after-3")
    _studied("t-after-3")
    _yes("t-after-3")
    _studied("t-after-3", False)

    assert _studied("t-after-3")["review_note_offer"] is False
    assert _yes("t-after-3").status_code == 409
    assert len(chat.calls) == 1


def test_a_lesson_with_a_review_note_already_is_not_offered(tmp_path, chat):
    folder = _task(tmp_path, "t-after-4")
    (folder / "课_复习笔记.md").write_text(ANSWER, encoding="utf-8")

    assert _studied("t-after-4")["review_note_offer"] is False


def test_one_being_written_is_not_offered_again(tmp_path, monkeypatch):
    _task(tmp_path, "t-after-5")
    monkeypatch.setattr(review_note, "threading", SimpleNamespace(Thread=_Paused))
    _studied("t-after-5")
    _yes("t-after-5")

    assert job_store.get_job("t-after-5")["metadata"][review_note.AUTO_KEY]["state"] == "writing"
    assert _studied("t-after-5")["review_note_offer"] is False


def test_a_failed_write_keeps_its_reason_and_is_offered_again(tmp_path, monkeypatch):
    folder = _task(tmp_path, "t-after-6")
    monkeypatch.setattr(review_note, "default_chat", lambda: (FakeChat(error=RuntimeError("额度用完了")), "x"))
    monkeypatch.setattr(review_note, "threading", SimpleNamespace(Thread=_Now))
    _studied("t-after-6")
    _yes("t-after-6")

    state = job_store.get_job("t-after-6")["metadata"][review_note.AUTO_KEY]
    assert state["state"] == "failed" and "额度用完了" in state["reason"]
    assert not (folder / "课_复习笔记.md").exists()
    assert _studied("t-after-6")["review_note_offer"] is True


def test_taking_studied_back_offers_nothing(tmp_path, chat):
    _task(tmp_path, "t-after-7")
    assert _studied("t-after-7", False)["review_note_offer"] is False


def test_a_write_cut_off_by_a_restart_is_kept_as_not_written_and_offered_again(tmp_path, monkeypatch):
    _task(tmp_path, "t-after-8")
    monkeypatch.setattr(review_note, "threading", SimpleNamespace(Thread=_Paused))
    _studied("t-after-8")
    _yes("t-after-8")

    review_note.recover_cut_off_writes()

    state = job_store.get_job("t-after-8")["metadata"][review_note.AUTO_KEY]
    assert state["state"] == "failed" and "重启" in state["reason"]
    assert _studied("t-after-8")["review_note_offer"] is True
