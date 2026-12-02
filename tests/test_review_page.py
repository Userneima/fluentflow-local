"""The doubtful bits of a note, published as a page that holds only them.

Written from the requirement (owner, 2026-12-01) rather than from the code:

- Every 「X（存疑）」 in the note becomes one entry, in the note's order.
- The word is found in the transcript the recording's times belong to: the
  note copies it verbatim, so the row carrying it is the answer; only when it
  is not there does the row sharing the rarest words with it stand in.
- Publishing leaves the note and its Feishu export alone whatever happens: a
  failure is kept on the task and tried again later.
- Publishing the same note again updates the page it already has, so a link he
  was sent does not start pointing at a page that stopped existing.
"""

from __future__ import annotations

import json

import backend.core.review_page as rp
from backend.core import job_store

ROWS = [
    {"start": 10.0, "end": 13.0, "text": "我们先说赛程"},
    {"start": 2050.0, "end": 2054.0, "text": "普通搜索来源宽泛还受GEO等等的影响"},
    {"start": 2060.0, "end": 2064.0, "text": "接下来是答疑"},
]


def test_each_mark_is_shown_in_its_whole_sentence():
    note = "上一句。普通搜索来源宽泛，还受 GEO（存疑）等等影响。下一句。"

    assert rp.marks(note) == [("GEO", "普通搜索来源宽泛，还受 ", "等等影响")]


def test_the_word_itself_finds_the_row():
    assert rp.locate(ROWS, "GEO", "搜索来源宽泛") == 1


def test_a_reworded_mark_falls_back_to_the_rarest_words():
    assert rp.locate(ROWS, "答疑在什么时候", "接下来") == 2


def test_publishing_keeps_the_address_it_already_had(monkeypatch):
    seen: list[dict] = []
    pages: list[dict] = []

    class FakeAnswer:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

    def fake_open(request, timeout=None):
        body = json.loads(request.data)
        seen.append(body)
        page = {"url": f"https://review.test/r/{body.get('id', 'abc')}?k=key", "id": body.get("id", "abc"), "key": body.get("key", "key")}
        pages.append(page)
        return FakeAnswer(json.dumps(page).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: [{"n": 1, "phrase": "GEO", "context": "还受 ", "audio": ""}])
    task = "review-test-task"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    first = rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇"})
    second = rp.publish(task, {**job_store.get_job(task)["result"]})

    assert first and second
    assert "id" not in seen[0], "a page that does not exist yet is made, not updated"
    assert seen[1]["id"] == first["id"] and seen[1]["key"] == first["key"], "the same page is updated"
    assert job_store.get_job(task)["result"]["review_page"]["url"] == first["url"]


def test_a_failure_is_kept_on_the_task_and_changes_nothing_else(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: [{"n": 1, "phrase": "GEO", "context": "", "audio": ""}])

    def boom(*args, **kwargs):
        raise OSError("no route to host")

    monkeypatch.setattr(rp.urllib.request, "urlopen", boom)
    task = "review-test-broken"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    assert rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇"}) is None
    result = job_store.get_job(task)["result"]
    assert "存疑核对页没发出去" in result["review_page_error"]
    assert result["summary_markdown"] == "# 一篇\n"


def test_without_a_token_nothing_goes_out(monkeypatch):
    monkeypatch.delenv("FLUENTFLOW_REVIEW_TOKEN", raising=False)

    assert rp.enabled() is False
    assert rp.publish("whatever", {"summary_markdown": "x"}) is None
