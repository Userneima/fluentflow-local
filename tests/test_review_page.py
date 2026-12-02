"""The doubtful bits of a note, published as a page that holds only them.

Written from the requirement (owner, 2026-12-01, and the 2026-12-02 walkthrough)
rather than from the code:

- Every 「X（存疑）」 in the note becomes one entry, in the note's order.
- What goes out is the note's own sentence, without markdown and without the
  「存疑」 the page prints itself; a bracket that names the transcript's word
  keeps the whole bracket, and only that word is marked.
- A doubt about a word the note could not make out (「所在机构的名字转录不清」
  （存疑）) marks nothing: the whole sentence goes out.
- The word is found in the transcript the recording's times belong to: the
  note copies it verbatim, so the row carrying it is the answer; when there is
  no word, the words around it decide. 「转录稿这一段」 is the line with the
  word, or that line plus one on each side while the three stay short.
- The page carries the note's title (the one Feishu has) and the day the task
  was submitted.
- Publishing leaves the note and its Feishu export alone whatever happens: a
  failure is kept on the task and tried again later. A page that is already up
  is never emptied because a clip or the material could not be read.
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


# ── what the page shows of the note ─────────────────────────────────────────


def test_each_mark_is_shown_in_its_whole_sentence():
    note = "上一句。普通搜索来源宽泛，还受 GEO（存疑）等等影响。下一句。"

    assert rp.marks(note) == [("GEO", "普通搜索来源宽泛，还受 ", "等等影响。", False)]


def test_a_bracket_naming_the_transcript_word_keeps_the_notes_own_doubt():
    """The note's bracket stays whole; the page must not print a second
    「（存疑）」 inside it, so this entry is `tagged`."""
    note = "毕业后继续读研，换到经济管理方向读管理学硕士（转录稿此处作「进化大学」，存疑）。"

    assert rp.marks(note) == [
        ("进化大学", "毕业后继续读研，换到经济管理方向读管理学硕士（转录稿此处作「", "」，存疑）。", True),
    ]


def test_the_word_after_transcribed_is_marked():
    note = "余永波问：国家发文后 Claude Code（转录为「高的code」，存疑）不能用，落地该用什么？"

    phrase, before, after, tagged = rp.marks(note)[0]
    assert phrase == "高的code"
    assert tagged is True
    assert before.endswith("（转录为「")
    assert after == "」，存疑）不能用，落地该用什么？"


def test_a_doubt_about_a_name_the_note_could_not_make_out_marks_nothing():
    note = "那门课还请了其他老师（其中一位是张涛，所在机构的名字转录不清，存疑）。随后开放了一个提问名额。"

    phrase, before, after, tagged = rp.marks(note)[0]
    assert phrase == ""
    assert tagged is True
    assert before == "那门课还请了其他老师（其中一位是张涛，所在机构的名字转录不清，"
    assert after == "存疑）。"
    assert (before + after).count("存疑") == 1


def test_markdown_and_the_list_marker_are_taken_out():
    note = "- **进群**：小助手再发一次企微群（存疑，转录作「起微群」）的二维码，加群并关注公众号。"

    assert rp.marks(note) == [
        ("起微群", "进群：小助手再发一次企微群（存疑，转录作「", "」）的二维码，加群并关注公众号。", True),
    ]


def test_a_numbered_list_marker_is_taken_out():
    note = "4. 结构化 AI 访谈：问卷问了约八个方面：使命、灵魂、身份、用户画像、运营、工具、技艺（存疑）、技能自评。"

    phrase, before, _, tagged = rp.marks(note)[0]
    assert phrase == "技艺"
    assert tagged is False
    assert before.startswith("结构化 AI 访谈")
    assert "4." not in before


def test_a_quoted_word_inside_another_bracket_keeps_both_whole():
    note = "另一位组员（张和称其为「中海」（存疑））说已经实验过。"

    assert rp.marks(note) == [("中海", "另一位组员（张和称其为「", "」）说已经实验过。", False)]


def test_a_long_sentence_keeps_the_bracket_whole():
    note = "前面" * 60 + "（转录稿此处作「进化大学」，存疑）。"

    phrase, before, after, tagged = rp.marks(note)[0]
    assert phrase == "进化大学"
    assert tagged is True
    assert (before + after).count("（") == (before + after).count("）")
    assert (before + after).count("「") == (before + after).count("」")
    assert (before + after).count("存疑") == 1


# ── where the recording says it ─────────────────────────────────────────────


def test_the_word_itself_finds_the_row():
    assert rp.locate(ROWS, "GEO", "搜索来源宽泛") == 1


def test_a_reworded_mark_falls_back_to_the_rarest_words():
    assert rp.locate(ROWS, "答疑在什么时候", "接下来") == 2


def test_a_sentence_with_no_word_is_found_by_the_words_around_it():
    """The note says the name of 张涛's organisation was not heard; that is
    the passage about him, not the later remark about 「前司的名字」."""
    rows = [
        {"start": 2463.0, "end": 2466.0, "text": "然后他卢山在北京"},
        {"start": 2466.0, "end": 2468.0, "text": "然后前段时间还参与了"},
        {"start": 2468.0, "end": 2471.0, "text": "应该是Manners张涛他那个会"},
        {"start": 2471.0, "end": 2474.0, "text": "那节课是吧"},
        {"start": 2474.0, "end": 2477.0, "text": "就是Manners的联合创始人张涛老师"},
        {"start": 2477.0, "end": 2480.0, "text": "前段时间也去北大分享了"},
        {"start": 2480.0, "end": 2482.0, "text": "这个AI创业课"},
        {"start": 2482.0, "end": 2484.0, "text": "应该还有一些其他的老师"},
        {"start": 2903.0, "end": 2905.0, "text": "不然的话我也不能公布我的前司的名字了"},
    ]
    context = "主持人提到卢山人在北京，前段时间在一门北大的 AI 创业课上做过分享，那门课还请了其他老师（其中一位是张涛，所在机构的名字转录不清）"

    at = rp.locate(rows, "", context)
    assert at is not None
    clip = "".join(row["text"] for row in rows[max(0, at - 1):at + 2])
    assert "张涛" in clip or "创业课" in clip
    assert "前司" not in clip


def test_a_long_stretch_shows_only_the_line_with_the_word():
    rows = [
        {"start": 9531.0, "end": 9534.0, "text": "所以我们对这件事情的需求也很急迫谢谢"},
        {"start": 9534.0, "end": 9538.0, "text": "晶晶 你现在稍微还是有一点点卡顿了"},
        {"start": 9538.0, "end": 9545.0, "text": "然后我刚才看到有同学问这个平台好像无法真的一键打通"},
    ]

    assert rp._said_rows(rows, 1) == (1, 1)


def test_a_one_word_line_takes_the_line_after_it():
    rows = [
        {"start": 4520.0, "end": 4522.0, "text": "这个负担会很重的"},
        {"start": 4527.0, "end": 4528.0, "text": "中海"},
        {"start": 4528.0, "end": 4533.0, "text": "你当时这个问题是在右侧进行深入"},
    ]

    first, last = rp._said_rows(rows, 1)
    assert "".join(row["text"] for row in rows[first:last + 1]) == "中海你当时这个问题是在右侧进行深入"


def test_a_short_stretch_keeps_one_line_on_each_side():
    rows = [
        {"start": 2050.0, "end": 2052.0, "text": "比较宽泛"},
        {"start": 2052.0, "end": 2054.0, "text": "甚至说它受到GEO影响"},
        {"start": 2054.0, "end": 2056.0, "text": "等等一些事情"},
    ]

    assert rp._said_rows(rows, 1) == (0, 2)


# ── publishing ──────────────────────────────────────────────────────────────

PAGE = {"url": "https://review.test/r/abc?k=key", "id": "abc", "key": "key"}


class FakeAnswer:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None


def ready(n: int, phrase: str = "GEO", audio: str = "AAAA", tagged: bool = False) -> dict:
    return {"n": n, "phrase": phrase, "before": "还受 ", "after": "这类", "tagged": tagged, "said": "",
            "start": 0.0, "duration": 1.0, "audio": audio}


def test_publishing_keeps_the_address_it_already_had(monkeypatch):
    seen: list[dict] = []

    def fake_open(request, timeout=None):
        body = json.loads(request.data)
        seen.append(body)
        page = {"url": f"https://review.test/r/{body.get('id', 'abc')}?k=key", "id": body.get("id", "abc"),
                "key": body.get("key", "key")}
        return FakeAnswer(json.dumps(page).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: ([ready(1)], ""))
    task = "review-test-task"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    first = rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇"})
    second = rp.publish(task, {**job_store.get_job(task)["result"]})

    assert first and second
    assert "id" not in seen[0], "a page that does not exist yet is made, not updated"
    assert seen[1]["id"] == first["id"] and seen[1]["key"] == first["key"], "the same page is updated"
    assert job_store.get_job(task)["result"]["review_page"]["url"] == first["url"]


def test_the_page_takes_the_note_title_and_the_submission_date(monkeypatch):
    seen: list[dict] = []

    def fake_open(request, timeout=None):
        seen.append(json.loads(request.data))
        return FakeAnswer(json.dumps(PAGE).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: ([ready(1)], ""))
    task = "review-test-title"
    task_result = {
        "summary_markdown": "# 黑客级竞品调研第二次汇报：Harness 的本质\n\n…\n",
        "display_title": "5-黑客级调研第二次汇-0715",
        "filename": "5-黑客级调研第二次汇-0715.mp4",
        "lark_response": {"url": "https://feishu.test/doc", "doc_title": "黑客级竞品调研第二次汇报：Harness 的本质"},
    }
    job_store.upsert_job(task_id=task, status="completed", result=task_result)

    rp.publish(task, task_result)

    assert seen[0]["title"] == "黑客级竞品调研第二次汇报：Harness 的本质"
    assert seen[0]["feishuUrl"] == "https://feishu.test/doc"
    assert seen[0]["date"] == job_store.get_job(task)["created_at"]


def test_the_payload_says_which_entries_keep_the_notes_own_doubt(monkeypatch):
    """`tagged` tells the page not to print 「（存疑）」 itself, because the
    sentence already carries the note's bracket."""
    seen: list[dict] = []

    def fake_open(request, timeout=None):
        seen.append(json.loads(request.data))
        return FakeAnswer(json.dumps(PAGE).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: (
        [ready(1, tagged=True), ready(2)], ""))
    task = "review-test-tagged"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    assert [item["tagged"] for item in seen[0]["items"]] == [True, False]


def test_a_clip_that_could_not_be_cut_is_skipped_and_the_reason_is_kept(monkeypatch):
    seen: list[dict] = []

    def fake_open(request, timeout=None):
        seen.append(json.loads(request.data))
        return FakeAnswer(json.dumps(PAGE).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: ([ready(1), ready(2, "打不开", audio="")], ""))
    task = "review-test-skipped-clip"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    assert rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    assert [item["n"] for item in seen[0]["items"]] == [1], "no empty player goes out"
    result = job_store.get_job(task)["result"]
    assert "第 2 处" in result["review_page_error"]


def test_material_that_cannot_be_read_does_not_clear_the_page(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")

    def never(*args, **kwargs):
        raise AssertionError("nothing may be sent: the page it has must stay as it is")

    monkeypatch.setattr(rp.urllib.request, "urlopen", never)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: ([], "读不到这篇的录音或转录稿"))
    task = "review-test-no-material"
    job_store.upsert_job(task_id=task, status="completed", result={
        "summary_markdown": "# 一篇\n\n这里有一处（存疑）。\n",
        "display_title": "一篇",
        "review_page": PAGE,
    })

    assert rp.publish(task, {**job_store.get_job(task)["result"]}) is None
    result = job_store.get_job(task)["result"]
    assert result["review_page"] == PAGE, "the page he already has keeps its clips"
    assert "读不到" in result["review_page_error"]


def test_a_failure_is_kept_on_the_task_and_changes_nothing_else(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir: ([ready(1)], ""))

    def boom(*args, **kwargs):
        raise OSError("no route to host")

    monkeypatch.setattr(rp.urllib.request, "urlopen", boom)
    task = "review-test-broken"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇"})

    assert rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇"}) is None
    result = job_store.get_job(task)["result"]
    assert "存疑核对页没发出去" in result["review_page_error"]
    assert result["summary_markdown"] == "# 一篇\n"


def test_the_page_is_published_only_after_the_feishu_link_is_on_the_task(monkeypatch):
    """The automatic export used to publish the page before recording the
    Feishu link, so 「去飞书改」 was missing (2026-12-02)."""
    from backend.core import task_flow

    task = "review-test-export-order"
    job_store.upsert_job(task_id=task, status="completed",
                         result={"summary_markdown": "# 一篇\n\n这里有一处（存疑）。\n", "display_title": "一篇"})
    monkeypatch.setattr(task_flow, "_auto_export_local_lark", lambda **values: {
        "doc_title": "一篇",
        "export_target": "lark_cli",
        "response": {"url": "https://feishu.test/doc"},
    })
    monkeypatch.setattr(task_flow, "log_event", lambda **kwargs: None)
    seen: list[str] = []
    monkeypatch.setattr(rp, "schedule", lambda task_id, result=None: seen.append(
        str(((job_store.get_job(task_id) or {}).get("result") or {}).get("lark_response", {}).get("url") or "")))

    task_flow.export_written_note(
        task, None, source_type="video", source_filename="a.mp4", filename_stem="a", form_title=None,
        lark_export_route="lark_cli", lark_via_cli=None, lark_app_id=None, lark_app_secret=None,
        folder_token=None,
    )

    assert seen == ["https://feishu.test/doc"]


def test_a_task_that_was_not_exported_is_never_sent_to_the_page(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(rp, "schedule", lambda task_id, result=None: calls.append(task_id))

    rp.schedule_after_export("not-exported", False)
    assert calls == []
    rp.schedule_after_export("exported", True)
    assert calls == ["exported"]


def test_without_a_token_nothing_goes_out(monkeypatch):
    monkeypatch.delenv("FLUENTFLOW_REVIEW_TOKEN", raising=False)

    assert rp.enabled() is False
    assert rp.publish("whatever", {"summary_markdown": "x"}) is None
