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

import io
import json

import pytest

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


def test_an_inline_link_keeps_only_its_words():
    note = "参考[这篇文章](https://example.com/a?b=1)里的说法，GEO（存疑）这类东西影响。"

    phrase, before, after, _ = rp.marks(note)[0]
    assert phrase == "GEO"
    assert before == "参考这篇文章里的说法，"
    assert after == "这类东西影响。"
    assert "http" not in before + after and "[" not in before + after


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


def test_a_word_heard_as_another_is_found_by_the_sentence_around_it():
    """ABF place 5: the note's 「晶晶」 is 「金金」 at the place the sentence
    was actually said; every row carrying 「晶晶」 is another sentence."""
    rows = [
        {"start": 9537.1, "end": 9540.0, "text": "谢谢晶晶你终于来了"},
        {"start": 9540.0, "end": 9542.0, "text": "我们大家都在等"},
        {"start": 9542.0, "end": 9544.0, "text": "网络好像还是有点卡"},
        {"start": 9544.0, "end": 9546.0, "text": "好的那我们继续"},
        {"start": 9554.0, "end": 9556.0, "text": "晶晶你先说一下"},
        {"start": 9556.0, "end": 9558.0, "text": "我们听着"},
        {"start": 9560.0, "end": 9562.0, "text": "嗯嗯"},
        {"start": 9586.0, "end": 9588.0, "text": "金金要不然我们今天先这样"},
        {"start": 9588.0, "end": 9589.7, "text": "然后由我这边来接"},
        {"start": 9591.2, "end": 9594.2, "text": "对 你后续的需求"},
        {"start": 9594.2, "end": 9595.6, "text": "在这个需求访谈里面"},
        {"start": 9595.6, "end": 9596.6, "text": "回答大家吧"},
    ]
    context = "主持人接手：「晶晶今天先这样，由我这边来接，你后续的需求在需求访谈里面回答大家吧。」"

    at = rp.locate(rows, "晶晶", context)
    assert at is not None and 9586.0 <= rows[at]["start"] <= 9595.6


def test_a_word_written_differently_at_the_true_place_is_found_there():
    """Hacker place 13: 「GPG5.6」 is heard as 「gbt5.6」 in the sentence the
    note means; the two rows with the written word are place 12's sentence."""
    rows = [
        {"start": 6563.3, "end": 6565.9, "text": "GPG5.6"},
        {"start": 6565.9, "end": 6568.6, "text": "从GPG5.6时代到Fable这个时代之后"},
        {"start": 6568.6, "end": 6571.0, "text": "Superpowers过时了"},
        {"start": 6656.8, "end": 6658.3, "text": "我们再做一个test driven"},
        {"start": 6661.7, "end": 6664.7, "text": "只不过今天都被大模型厂商给劝进去了"},
        {"start": 6664.7, "end": 6667.2, "text": "但是只有gbt5.6和"},
        {"start": 6667.2, "end": 6669.4, "text": "卡尔的Fibo这种级别的"},
        {"start": 6669.4, "end": 6672.1, "text": "就最顶尖的这几个超级聪明的哥们"},
        {"start": 6672.1, "end": 6674.0, "text": "他们才不需要提示"},
    ]
    context = ("这些方法论被厂商训练进模型了，但只有 GPG5.6 和 Claude 的 Fable "
               "这种最顶尖的模型才不需要提示，其他模型还是提示一下比较好。")

    at = rp.locate(rows, "GPG5.6", context)
    assert at is not None and 6661.7 <= rows[at]["start"] <= 6674.0


def test_a_word_quoted_from_the_transcript_is_played_where_it_is_said(tmp_path, monkeypatch):
    """Kickoff place 40: one sentence of the note sums up 70 seconds, and its
    other words are all at the start; the clip must still hold the quoted word."""
    rows = [
        {"start": 13161.3, "end": 13163.6, "text": "智能策略的一个营销"},
        {"start": 13163.6, "end": 13165.3, "text": "就是根据用户"},
        {"start": 13165.3, "end": 13166.7, "text": "它的那个底层标签"},
        {"start": 13166.7, "end": 13168.3, "text": "或者是用户借款的情况"},
        {"start": 13168.3, "end": 13169.5, "text": "去给用户推荐"},
        {"start": 13169.5, "end": 13173.8, "text": "他适合的这个分期的这个"},
        {"start": 13184.3, "end": 13188.2, "text": "分期的这个推荐规则逻辑复杂"},
        {"start": 13233.0, "end": 13235.5, "text": "都会在这个页面"},
        {"start": 13235.5, "end": 13236.6, "text": "给他谈那个办谈层"},
        {"start": 13236.6, "end": 13237.7, "text": "去告诉他"},
        {"start": 13237.7, "end": 13239.0, "text": "我想对这个办谈层"},
    ]
    monkeypatch.setattr(rp, "_timeline", lambda *_: (rows, tmp_path / "talk.mp4"))
    monkeypatch.setattr(rp, "_clip", lambda *_: False)
    note = "根据用户底层标签或借款情况，推荐适合的分期策略，以及其他营销策略、广告页、半弹层（转录为「办谈层」）等。"

    built, _ = rp.items("t", {"summary_markdown": note}, tmp_path)

    assert "办谈层" in built[0]["said"]
    assert built[0]["start"] <= 13235.5 and built[0]["start"] + built[0]["duration"] >= 13236.6


def test_only_wordings_that_quote_the_transcript_pin_the_word():
    for quoting in ("（转录为「", "（转录「", "（存疑：转录原文「", "（转录稿此处作「", "（转录稿写作 ", "（转录稿显示为「", "（转录记为「"):
        assert rp._QUOTES_TRANSCRIPT.search(quoting), quoting
    for guessing in ("（转录不清疑为「", "（转录有误，应为「", "（存疑，疑为「"):
        assert not rp._QUOTES_TRANSCRIPT.search(guessing), guessing


def test_a_word_said_seconds_from_its_sentence_is_in_the_clip():
    """「手法（存疑）」 was said six seconds before the row the note's other
    words point at: the same passage, so the clip goes to the word."""
    rows = [
        {"start": 100.0, "end": 102.0, "text": "这个手法是另一回事"},
        {"start": 855.0, "end": 857.0, "text": "如果手法不够可以我推荐国内用"},
        {"start": 857.0, "end": 859.0, "text": "这一家的"},
        {"start": 859.0, "end": 861.0, "text": "理由是"},
        {"start": 861.0, "end": 863.0, "text": "插件的配置能力上限特别高"},
        {"start": 863.0, "end": 865.0, "text": "并且简洁没有广告费"},
    ]
    context = "不够的话，理由是插件的配置能力上限特别高，并且简洁、没有广告费。"

    assert rp.locate(rows, "手法", context) == 1


def test_a_word_said_twice_with_nothing_in_common_still_plays_the_first():
    rows = [
        {"start": 10.0, "end": 12.0, "text": "这里出现了那个词"},
        {"start": 20.0, "end": 22.0, "text": "那个词又出现了一次"},
    ]

    assert rp.locate(rows, "词", "完全无关的另一段话") == 0


def test_a_word_said_twice_keeps_its_own_place_when_the_context_does_not_beat_it():
    rows = [
        {"start": 2050.0, "end": 2052.0, "text": "比较宽泛甚至有GEO的影响"},
        {"start": 2100.0, "end": 2102.0, "text": "这段讲别的事情"},
        {"start": 2200.0, "end": 2202.0, "text": "还有GEO这件事"},
    ]
    context = "普通搜索来源宽泛还受 GEO 这类东西影响，普通搜索的来源宽泛。"

    assert rp.locate(rows, "GEO", context) in (0, 2)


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

# A note whose Feishu copy exists: only such a note gets a first page.
EXPORTED = {"url": "https://feishu.test/doc"}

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
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([ready(1)], ""))
    task = "review-test-task"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    first = rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})
    second = rp.publish(task, {**job_store.get_job(task)["result"]})

    assert first and second
    assert seen[0].get("create") is True, "a page that does not exist yet is made, not updated"
    assert seen[1]["id"] == first["id"] and seen[1]["key"] == first["key"], "the same page is updated"
    assert not seen[1].get("create")
    assert job_store.get_job(task)["result"]["review_page"]["url"] == first["url"]


def test_a_first_publish_whose_answer_is_lost_is_retried_as_the_same_page(monkeypatch):
    """C7 (2026-12-04 review): the page's id and key are kept on the task
    before the first send, so a retry after a lost answer updates the page the
    site already made instead of making a second one."""
    seen: list[dict] = []

    def lost_then_fine(request, timeout=None):
        body = json.loads(request.data)
        seen.append(body)
        if len(seen) == 1:
            raise rp.urllib.error.URLError("timed out")
        return FakeAnswer(json.dumps({"url": f"https://review.test/n/{body['id']}", "id": body["id"], "key": body["key"],
                                      "cleanup": {"left": 0, "failed": False}}).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", lost_then_fine)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([ready(1)], ""))
    task = "review-test-lost-answer"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "lark_response": EXPORTED})

    assert rp.publish(task) is None
    page = rp.publish(task)

    assert page and seen[0]["create"] is True and seen[1]["create"] is True
    assert (seen[0]["id"], seen[0]["key"]) == (seen[1]["id"], seen[1]["key"])
    assert page["id"] == seen[0]["id"]
    stored = job_store.get_job(task)["result"]
    assert stored["review_page"]["id"] == seen[0]["id"]
    assert not stored.get("review_page_draft")


def test_old_clips_the_site_had_to_leave_are_swept_later(monkeypatch):
    """C8: a publish that could not clean every old clip says so; the task
    remembers it and a later sweep finishes the job."""
    calls: list[tuple[str, dict]] = []
    sweep_answer = {"left": 0, "failed": False}

    def fake_open(request, timeout=None):
        body = json.loads(request.data)
        calls.append((request.full_url, body))
        if request.full_url.endswith("/api/sweep"):
            return FakeAnswer(json.dumps(sweep_answer).encode())
        return FakeAnswer(json.dumps({"url": "https://review.test/n/abc", "id": "abc", "key": "k" * 24,
                                      "cleanup": {"left": 2, "failed": False}}).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([ready(1)], ""))
    task = "review-test-sweep"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "lark_response": EXPORTED})

    rp.publish(task)
    assert job_store.get_job(task)["result"]["review_page"]["sweep"] is True

    rp.sweep_leftovers()
    assert calls[-1][0].endswith("/api/sweep") and calls[-1][1] == {"id": "abc"}
    assert job_store.get_job(task)["result"]["review_page"]["sweep"] is False

    calls.clear()
    rp.sweep_leftovers()
    assert not calls, "nothing left, nothing asked"


def test_the_page_takes_the_note_title_and_the_submission_date(monkeypatch):
    seen: list[dict] = []

    def fake_open(request, timeout=None):
        seen.append(json.loads(request.data))
        return FakeAnswer(json.dumps(PAGE).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([ready(1)], ""))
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
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: (
        [ready(1, tagged=True), ready(2)], ""))
    task = "review-test-tagged"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    assert [item["tagged"] for item in seen[0]["items"]] == [True, False]


def test_a_place_whose_clip_could_not_be_cut_still_goes_out(monkeypatch):
    """He asked that every doubt be on the page; one the transcript does not
    give away goes out with no audio, and the page says so."""
    seen: list[dict] = []

    def fake_open(request, timeout=None):
        seen.append(json.loads(request.data))
        return FakeAnswer(json.dumps(PAGE).encode())

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([ready(1), ready(2, "打不开", audio="")], ""))
    task = "review-test-no-clip"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    assert rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    assert [item["n"] for item in seen[0]["items"]] == [1, 2], "no doubt silently disappears"
    assert seen[0]["items"][1]["audio"] == ""
    result = job_store.get_job(task)["result"]
    assert "第 2 处" in result["review_page_error"]
    assert "没有音频" in result["review_page_error"]


def test_a_body_over_the_request_limit_shortens_the_clips(monkeypatch):
    seen: list[dict] = []
    caps: list[float] = []

    def fake_open(request, timeout=None):
        seen.append(json.loads(request.data))
        return FakeAnswer(json.dumps(PAGE).encode())

    def fake_items(task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS):
        caps.append(clip_seconds)
        size = int(1_400_000 * clip_seconds / rp.MAX_CLIP_SECONDS)
        return [ready(n, audio="A" * size) for n in (1, 2, 3, 4)], ""

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", fake_items)
    task = "review-test-big-body"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    assert rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    assert len(caps) > 1 and caps[0] == rp.MAX_CLIP_SECONDS and caps[-1] < rp.MAX_CLIP_SECONDS
    assert len(json.dumps(seen[0]).encode()) <= rp.MAX_BODY_BYTES


def test_a_body_that_cannot_fit_even_shortened_is_not_sent(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")

    def never(*args, **kwargs):
        raise AssertionError("a request over the limit may not be sent")

    monkeypatch.setattr(rp.urllib.request, "urlopen", never)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: (
        [ready(1, audio="A" * 5_000_000)], ""))
    task = "review-test-huge-body"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    assert rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED}) is None
    assert "4.5 MB" in job_store.get_job(task)["result"]["review_page_error"]


def test_the_clip_cap_shortens_the_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(rp, "_timeline", lambda *args: (
        [{"start": 10.0, "end": 40.0, "text": "还受GEO的影响"}], tmp_path / "media.mp4"))
    cuts: list[float] = []

    def fake_clip(media, start, length, target):
        cuts.append(length)
        return False

    monkeypatch.setattr(rp, "_clip", fake_clip)
    rp.items("t", {"summary_markdown": "# x\n\n还受 GEO（存疑）这类影响。"}, tmp_path, clip_seconds=5.0)

    assert cuts == [5.0]


def test_material_that_cannot_be_read_does_not_clear_the_page(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")

    def never(*args, **kwargs):
        raise AssertionError("nothing may be sent: the page it has must stay as it is")

    monkeypatch.setattr(rp.urllib.request, "urlopen", never)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([], "读不到这篇的录音或转录稿"))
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


def test_nothing_to_review_clears_an_earlier_error_without_publishing(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp, "items", lambda *args: ([], ""))
    monkeypatch.setattr(rp.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("unexpected upload"))
    task = "review-test-no-doubts"
    job_store.upsert_job(task_id=task, status="completed", result={
        "summary_markdown": "# A note", "lark_response": EXPORTED, "review_page_error": "offline",
    })
    assert rp.publish(task) is None
    assert not job_store.get_job(task)["result"].get("review_page_error")


def test_a_failure_is_kept_on_the_task_and_changes_nothing_else(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([ready(1)], ""))

    def boom(*args, **kwargs):
        raise OSError("no route to host")

    monkeypatch.setattr(rp.urllib.request, "urlopen", boom)
    task = "review-test-broken"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED})

    assert rp.publish(task, {"summary_markdown": "# 一篇\n", "display_title": "一篇", "lark_response": EXPORTED}) is None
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


def test_a_test_run_never_reaches_the_live_phone_page():
    """A developer .env holds the real token; tests must not publish with it,
    not even from a timer that fires between two tests."""
    import os

    assert os.environ.get("FLUENTFLOW_REVIEW_TOKEN") == ""
    assert rp.enabled() is False
    assert rp._base() == "https://review.test"


def test_without_a_token_nothing_goes_out(monkeypatch):
    monkeypatch.delenv("FLUENTFLOW_REVIEW_TOKEN", raising=False)

    assert rp.enabled() is False
    assert rp.publish("whatever", {"summary_markdown": "x"}) is None


def test_an_edited_note_is_published_again(monkeypatch):
    """The page used to follow only exports and Feishu pushes: a note edited on
    the page left the phone asking about sentences it no longer had (the ABF
    note, 2026-12-03)."""
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    seen: list[str] = []
    monkeypatch.setattr(rp, "note_changed", seen.append)

    rp._on_result_saved("with-page", {"summary_markdown": "旧的（存疑）\n"},
                        {"summary_markdown": "新的一句（存疑）\n", "review_page": {"id": "abc"}})
    rp._on_result_saved("exported", {"summary_markdown": "旧的\n"},
                        {"summary_markdown": "新的\n", "lark_response": {"url": "https://feishu.test/d"}})

    assert seen == ["with-page", "exported"]


def test_a_note_without_a_page_and_never_exported_is_not_published(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    seen: list[str] = []
    monkeypatch.setattr(rp, "note_changed", seen.append)

    rp._on_result_saved("private", {"summary_markdown": "旧的\n"}, {"summary_markdown": "新的\n"})

    assert seen == []


def test_the_same_note_saved_again_is_not_published(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    seen: list[str] = []
    monkeypatch.setattr(rp, "note_changed", seen.append)

    same = {"summary_markdown": "一句（存疑）\n", "review_page": {"id": "abc"}}
    rp._on_result_saved("unchanged", dict(same), dict(same))

    assert seen == []


def test_the_page_follows_after_the_edits_stop(monkeypatch):
    import time

    monkeypatch.setattr(rp, "QUIET_SECONDS", 0.05)
    seen: list[str] = []
    monkeypatch.setattr(rp, "schedule", lambda task_id, result=None: seen.append(task_id))

    rp.note_changed("typing")
    time.sleep(0.2)

    assert seen == ["typing"]


def test_a_failed_manual_export_sends_nothing_to_the_page(monkeypatch):
    """A manual export that failed records its error on the task; the clips
    stay on this machine (group C review, 2026-12-04)."""
    from backend.core import lark_export_target

    task = "review-test-failed-export"
    job_store.upsert_job(task_id=task, status="completed",
                         result={"summary_markdown": "# 一篇\n\n这里有一处（存疑）。\n"})
    calls: list[str] = []
    monkeypatch.setattr(rp, "schedule", lambda task_id, result=None: calls.append(task_id))

    lark_export_target._record_export_on_task(task, None, lark_error="飞书没连上")
    assert calls == []
    lark_export_target._record_export_on_task(task, None, lark_response={"url": "https://feishu.test/d"}, lark_error=None)
    assert calls == [task]


def test_a_first_page_needs_the_notes_feishu_copy(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp, "items", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("cut clips")))

    assert rp._publish("never-exported", {"summary_markdown": "一处（存疑）。\n"}) is None


def test_a_bracket_naming_the_transcripts_word_is_a_doubt_without_saying_so():
    """Decision 6.115 lists 「（转录作「起微群」）」 among the forms collected."""
    note = "写成进化大学（转录作「进化大学」）。下一句。"

    assert rp.marks(note) == [("进化大学", "写成进化大学（转录作「", "」）。", True)]
    assert rp.marks("会上用的是中文（转录为英文）。") == []


def test_talking_about_doubts_is_not_a_doubt():
    assert rp.marks("这个计划没有存疑的地方，会上讨论了进度。") == []
    assert rp.marks("名字转录不清，存疑。") == [("", "名字转录不清", "。", False)]


def test_a_capped_clip_still_holds_the_line_that_was_found(tmp_path, monkeypatch):
    """The line before was far earlier; cutting from it and stopping at the cap
    played only that earlier talk (group C review, 2026-12-04)."""
    monkeypatch.setattr(rp, "_timeline", lambda *args: ([
        {"start": 3.0, "end": 6.0, "text": "前面的话"},
        {"start": 58.0, "end": 60.0, "text": "还受GEO的影响"},
    ], tmp_path / "media.mp4"))
    cuts: list[tuple[float, float]] = []
    monkeypatch.setattr(rp, "_clip", lambda media, start, length, target: cuts.append((start, length)) or False)

    rp.items("t", {"summary_markdown": "# x\n\n还受 GEO（存疑）这类影响。"}, tmp_path, clip_seconds=10.0)

    [(start, length)] = cuts
    assert start <= 58.0 and start + length >= 60.0


def test_an_emptied_note_with_a_page_is_published_again(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    seen: list[str] = []
    monkeypatch.setattr(rp, "note_changed", seen.append)

    rp._on_result_saved("emptied", {"summary_markdown": "一处（存疑）。\n"},
                        {"summary_markdown": "", "review_page": {"id": "abc"}})

    assert seen == ["emptied"]


def test_pages_left_behind_are_sent_at_start(monkeypatch):
    """A page records which words it shows; at service start every page whose
    note has moved on since is sent again (group C review, 2026-12-04)."""
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    note = "# 一篇\n\n一处（存疑）。\n"
    job_store.upsert_job(task_id="review-test-current", status="completed", result={
        "summary_markdown": note, "review_page": {"id": "p1", "key": "k", "url": "u", "note": rp._note_print(note)}})
    job_store.upsert_job(task_id="review-test-behind", status="completed", result={
        "summary_markdown": note + "又改了。\n", "review_page": {"id": "p2", "key": "k", "url": "u", "note": rp._note_print(note)}})
    job_store.upsert_job(task_id="review-test-unknown", status="completed", result={
        "summary_markdown": note, "review_page": {"id": "p3", "key": "k", "url": "u"}})
    sent: list[str] = []
    monkeypatch.setattr(rp, "schedule", lambda task_id, result=None: sent.append(task_id))

    rp.catch_up()

    assert "review-test-current" not in sent
    assert {"review-test-behind", "review-test-unknown"} <= set(sent)


def test_a_lost_first_publish_is_still_followed_when_the_note_is_emptied(monkeypatch):
    """Codex 12-04 #4: the first send made the page but its answer was lost;
    the note then lost every doubt. The page named on the task must still be
    told (an empty list), or it keeps asking about sentences no longer there.
    The site answering that no such page exists means it was never made."""
    seen: list[dict] = []
    answers: list = [rp.urllib.error.URLError("timed out")]

    def fake_open(request, timeout=None):
        body = json.loads(request.data)
        seen.append(body)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    built: list[list[dict]] = [[ready(1)]]
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: (built[0], ""))
    task = "review-test-lost-then-emptied"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "一处（存疑）。\n", "lark_response": EXPORTED})
    assert rp.publish(task) is None
    draft = job_store.get_job(task)["result"]["review_page_draft"]

    # The note is emptied: no doubts, nothing to cut.
    built[0] = []
    rp._record(task, summary_markdown="没有存疑了。\n")
    answers.append(FakeAnswer(json.dumps({"url": "https://review.test/n/x", "id": draft["id"], "key": draft["key"],
                                          "cleanup": {"left": 0, "failed": False}}).encode()))
    page = rp.publish(task)

    assert seen[-1]["id"] == draft["id"] and seen[-1]["create"] is True and seen[-1]["items"] == []
    assert page and job_store.get_job(task)["result"]["review_page"]["id"] == draft["id"]

    assert seen[-1]["rev"] > seen[0]["rev"], "each send carries a later version"

def test_a_note_with_only_a_draft_page_follows_its_edits(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    seen: list[str] = []
    monkeypatch.setattr(rp, "note_changed", seen.append)
    rp._on_result_saved("drafted", {"summary_markdown": "一处（存疑）。\n"},
                        {"summary_markdown": "", "review_page_draft": {"id": "abc", "key": "k"}})
    assert seen == ["drafted"]

    job_store.upsert_job(task_id="review-test-draft-only", status="completed", result={
        "summary_markdown": "一处（存疑）。\n", "review_page_draft": {"id": "f" * 12, "key": "k"}})
    sent: list[str] = []
    monkeypatch.setattr(rp, "schedule", lambda task_id, result=None: sent.append(task_id))
    rp.catch_up()
    assert "review-test-draft-only" in sent, "a page whose first answer was lost is sent again at start"


def test_a_page_published_before_cleanups_were_reported_is_swept_once(monkeypatch):
    """Codex 12-04 #5: a publish answered while this machine ran the old code
    (or the old site) left no flag. Such a page is asked once, then carries a
    flag; a 404 counts as gone only when the site itself says so."""
    calls: list[str] = []
    answers: dict[str, object] = {}

    def fake_open(request, timeout=None):
        page_id = json.loads(request.data)["id"]
        calls.append(page_id)
        answer = answers[page_id]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(job_store, "list_review_pages", lambda: [
        ("review-test-unflagged", "u1", "", ""), ("review-test-old-site", "u2", "", "")])
    job_store.upsert_job(task_id="review-test-unflagged", status="completed", result={
        "summary_markdown": "x", "review_page": {"id": "u1", "key": "k", "url": "u"}})
    job_store.upsert_job(task_id="review-test-old-site", status="completed", result={
        "summary_markdown": "x", "review_page": {"id": "u2", "key": "k", "url": "u"}})
    answers["u1"] = FakeAnswer(b'{"left": 1, "failed": false}')
    answers["u2"] = rp.urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b"<html>404</html>"))

    rp.sweep_leftovers()

    assert sorted(calls) == ["u1", "u2"]
    assert job_store.get_job("review-test-unflagged")["result"]["review_page"]["sweep"] is True
    assert job_store.get_job("review-test-old-site")["result"]["review_page"]["sweep"] is True, \
        "a 404 that is not the site saying 'not found' does not count as swept"

    answers["u1"] = FakeAnswer(b'{"left": 0, "failed": false}')
    answers["u2"] = rp.urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b'{"error":"not found"}'))
    calls.clear()
    rp.sweep_leftovers()
    assert sorted(calls) == ["u1", "u2"]
    assert job_store.get_job("review-test-unflagged")["result"]["review_page"]["sweep"] is False
    assert job_store.get_job("review-test-old-site")["result"]["review_page"]["sweep"] is False
    calls.clear()
    rp.sweep_leftovers()
    assert not calls


def test_an_answer_from_a_site_without_cleanup_leaves_the_page_to_be_asked(monkeypatch):
    """Push review 12-04: a site from before cleanups were reported answers
    without one; the page must not be taken as swept."""
    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", lambda request, timeout=None: FakeAnswer(
        json.dumps({"url": "https://review.test/n/abc", "id": "abc", "key": "k" * 24}).encode()))
    monkeypatch.setattr(rp, "items", lambda task_id, result, workdir, clip_seconds=rp.MAX_CLIP_SECONDS: ([ready(1)], ""))
    task = "review-test-old-site-answer"
    job_store.upsert_job(task_id=task, status="completed", result={"summary_markdown": "# 一篇\n", "lark_response": EXPORTED})
    rp.publish(task)
    assert "sweep" not in job_store.get_job(task)["result"]["review_page"]


def test_a_clean_answer_for_an_unflagged_page_is_recorded_so_it_is_asked_once(monkeypatch):
    """Push review 12-04: an unflagged page whose sweep comes back clean must
    record it, or every half-hour round asks again."""
    calls: list[str] = []

    def fake_open(request, timeout=None):
        calls.append(json.loads(request.data)["id"])
        return FakeAnswer(b'{"left": 0, "failed": false}')

    monkeypatch.setenv("FLUENTFLOW_REVIEW_TOKEN", "token")
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(job_store, "list_review_pages", lambda: [("review-test-clean-unflagged", "c1", "", "")])
    job_store.upsert_job(task_id="review-test-clean-unflagged", status="completed", result={
        "summary_markdown": "x", "review_page": {"id": "c1", "key": "k", "url": "u"}})
    rp.sweep_leftovers()
    rp.sweep_leftovers()
    assert calls == ["c1"]
    assert job_store.get_job("review-test-clean-unflagged")["result"]["review_page"]["sweep"] is False
