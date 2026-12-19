"""A question asked on the editor page while the video plays (边看边问).

The reader pauses on something and asks about it, or selects a passage of the
note or the transcript and asks about that. The answer is read from this
recording's transcript first, with the time each point was said, so the page
can play it; what the recording does not say is answered in a paragraph of its
own that says so, and a question the recording does not cover is told so.

Who answers: the Claude subscription when this machine chose it
(``claude_text.subscription_stream``, Sonnet: about 3 seconds to the first
words on an hour's transcript, 2026-12-15), otherwise the text model in the
settings (the user's own Key, billed per question). A subscription that fails
is reported, never replaced by a billed model. Either way the answer is
written out as it comes, one call recorded as 「边看边问」 under the task in
``model_usage``.

Each answered question is kept with the recording (``job_store``
``note_questions``) and the last few go with the next question, so a
follow-up reads like a conversation and the page shows it again when the
recording is opened. Saving an answer into the note is the page's edit, saved
like any other.

The whole transcript comes before the question so a follow-up on the same
recording repeats the same opening, which the provider's cache serves at a
fraction of the price. A recording whose transcript is longer than
``note_question_long.LONG_CHARS`` (about 13 hours of talk), or one a model
says is too long for it, is asked about from a table of contents, the words
around the moment and those carrying the question's words, and the model may
look up more once (decision 6.142). The note is not sent: the reader edits it, and the
answer is read from what was said (decision 6.140). A question about a passage
of the note carries that passage.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

from backend.core import job_store, model_usage, note_question_long, note_section_times
from backend.core.result_schema import canonical_display_segments

ITEM = "边看边问"

MAX_QUESTION = 2000
MAX_TURNS = 6
MAX_TURN_TEXT = 6000
MAX_PASSAGE = 4000
# The subscription's model for this: Opus took 8 seconds to its first word on
# an hour's transcript, Sonnet 3 (2026-12-15), and a question asked while
# watching is waited on.
SUBSCRIPTION_MODEL = "sonnet"
# Recorded as the model of a question left for the user's own agent.
AGENT = "agent"
# The talk just before the moment asked about is what "这里" means; a little
# after it too, since the reader often pauses a beat late.
BEFORE_SECONDS = 120
AFTER_SECONDS = 30

# ``(system, user, on_text, stopped, on_status) -> answer``; ``on_status``
# hears what the model is doing before it writes (searching the web).
Stream = Callable[[str, str, Callable[[str], None], threading.Event, Callable[[str], None] | None], str]

SYSTEM = """你在帮一个人回答他看课程视频时冒出的问题。下面给你这条视频的转录稿（每行开头是那一行在视频里的时间）。

回答的规矩：
- 先用视频里讲过的内容回答。用到哪句，就在那句话末尾写上时间点，格式是 [12:34] 或 [1:02:05]，照转录稿行首的时间原样抄全，不省略小时，不编时间。
- 视频里没讲、要靠你自己的知识补的，单独写一段，开头写「视频外补充：」。视频里讲了的，不要再放进这一段。
- 能联网时：问题要视频外的事实、最新情况或官方说法，你又拿不准时，先搜再答，查到的写进「视频外补充」，用到哪个网页就在那句后面写成 [网页标题](网址)。视频里答得了的不要搜。
- 视频里没讲到他问的东西，第一句就直说「视频里没讲到这个」，再按需要写视频外补充；不要拿视频里不相干的话凑答案。
- 问题里说「这里」「刚才」「这个」，指的是他现在播放到的位置附近的内容；他选了一段文字来问时，指的是那一段。
- 直接回答，一般三到八句；不复述问题，不客套，不总结。
- 用中文。可以用列表和加粗，不用标题。
- 转录稿是语音识别出来的，可能有同音错字；按上下文理解，引用时写正确的词。"""


class NoteQuestionError(Exception):
    """Why the question was not answered, in words for the reader."""


def clock(seconds: float) -> str:
    """A time in the recording as the page writes it: 03:34, 1:02:05."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _lines(segments: list[dict[str, Any]]) -> list[tuple[float, str]]:
    return note_section_times.transcript_lines(segments)


def _stamp(seconds: float, hours: bool) -> str:
    """``clock``, with the hour written even when it is 0 in a recording that
    runs past an hour: a model asked about 2:20:24 in a 4.7-hour recording
    cited it as [20:24] while lines before the hour read [20:24] too
    (2026-12-17), and the page played the wrong moment."""
    text = clock(seconds)
    return f"0:{text}" if hours and seconds < 3600 else text


def _past_an_hour(lines: list[tuple[float, str]]) -> bool:
    return bool(lines) and lines[-1][0] >= 3600


def _transcript(lines: list[tuple[float, str]], hours: bool = False) -> str:
    return "\n".join(f"[{_stamp(start, hours)}] {text}" for start, text in lines)


def _around(lines: list[tuple[float, str]], at: float) -> str:
    near = [(start, text) for start, text in lines if at - BEFORE_SECONDS <= start <= at + AFTER_SECONDS]
    return _transcript(near, _past_an_hour(lines)) or "（这一刻前后没有转录到说话）"


def _turns(history: Any) -> list[tuple[str, str]]:
    turns: list[tuple[str, str]] = []
    for turn in history if isinstance(history, list) else []:
        if not isinstance(turn, dict):
            continue
        question = str(turn.get("question") or "").strip()[:MAX_TURN_TEXT]
        answer = str(turn.get("answer") or "").strip()[:MAX_TURN_TEXT]
        if question and answer:
            turns.append((question, answer))
    return turns[-MAX_TURNS:]


def _question_parts(
    lines: list[tuple[float, str]], *, question: str, at: float | None, history: Any, passage: str,
) -> tuple[list[str], str | None, list[str]]:
    """What comes with the question, short or long recording alike: the
    questions asked before; the words around the moment; the passage and the
    question."""
    hours = _past_an_hour(lines)
    earlier: list[str] = []
    turns = _turns(history)
    if turns:
        earlier.append("之前问过的：\n" + "\n\n".join(f"问：{q}\n答：{a}" for q, a in turns))
    around = (f"他现在播放到 [{_stamp(at, hours)}]。这一刻前后的原话：\n{_around(lines, at)}"
              if at is not None else None)
    after: list[str] = []
    if passage.strip():
        after.append(f"他选了这一段来问：\n{passage.strip()[:MAX_PASSAGE]}")
    after.append(f"他的问题：{question}")
    return earlier, around, after


def build_prompt(
    *, segments: list[dict[str, Any]], question: str, at: float | None, history: Any = None,
    passage: str = "",
) -> tuple[str, str]:
    """The whole transcript and the question (decisions 6.139, 6.140)."""
    lines = _lines(segments)
    system = f"{SYSTEM}\n\n--- 转录稿 ---\n{_transcript(lines, _past_an_hour(lines))}"
    earlier, around, after = _question_parts(lines, question=question, at=at, history=history, passage=passage)
    return system, "\n\n".join(earlier + ([around] if around is not None else []) + after)


def build_long_prompt(
    *, segments: list[dict[str, Any]], question: str, at: float | None, history: Any = None,
    passage: str = "",
) -> tuple[str, str]:
    """A recording too long to send whole (``note_question_long``)."""
    lines = _lines(segments)
    hours = _past_an_hour(lines)
    earlier, around, after = _question_parts(lines, question=question, at=at, history=history, passage=passage)
    system, middle = note_question_long.build_prompt(
        lines, lambda seconds: _stamp(seconds, hours), question=question, earlier=earlier, around=around,
    )
    return system, "\n\n".join(([middle] if middle else []) + after)


@dataclass(frozen=True)
class Asked:
    """A question checked and ready to send: what is sent, and to whom."""

    task_id: str
    question: str
    at: float | None
    passage: str
    system: str
    user: str
    stream: Stream | None
    """``None``: no model on this machine, the user's own agent answers."""
    model: str
    passage_at: int | None = None
    segments: tuple[dict[str, Any], ...] = ()
    history: tuple[dict[str, Any], ...] = ()
    long: bool = False
    """Asked from a table of contents, not the whole transcript."""


def _answerer() -> tuple[Stream, str]:
    """Who answers on this machine, or why no one can."""
    from backend.core import ai_summarizer, claude_code_note, claude_text
    from backend.core.local_entry_guards import local_ai_kwargs
    from backend.core.visual_note_channel import CHANNEL_SUBSCRIPTION, preferred_channel

    subscribed = claude_text.subscription_stream(SUBSCRIPTION_MODEL, web=True)
    if subscribed is not None:
        return subscribed, f"claude/{SUBSCRIPTION_MODEL}（订阅）"
    if preferred_channel() == CHANNEL_SUBSCRIPTION:
        # Chosen but not usable now: said, not swapped for a billed model.
        raise NoteQuestionError(claude_code_note.unavailable_reason() or "本机 Claude 现在用不了。")
    settings = local_ai_kwargs()
    streamed = ai_summarizer.text_model_stream(**settings)
    if streamed is None:
        # No key is needed: the question waits for the user's own agent,
        # which answers with its subscription (answer_recording_questions).
        return None, AGENT
    return streamed, ai_summarizer.text_model_name(**settings)


def answered_by() -> str:
    """Who answers on this machine now: subscription, key, or agent."""
    try:
        stream, name = _answerer()
    except NoteQuestionError:
        return "subscription"
    if stream is None:
        return "agent"
    return "subscription" if "订阅" in name else "key"


def prepare(
    job: dict[str, Any], *, question: Any, at: Any = None, passage: Any = "", passage_at: Any = None,
    answerer: tuple[Stream | None, str] | None = None,
) -> Asked:
    """Check a question about ``job``'s recording, asked at ``at`` seconds into
    what the page plays (the transcript's own times), and put together what
    goes to the model, with the questions already asked about it."""
    question = str(question or "").strip()
    if not question:
        raise NoteQuestionError("问题是空的。")
    if len(question) > MAX_QUESTION:
        raise NoteQuestionError(f"问题太长了，请缩短到 {MAX_QUESTION} 字以内。")
    segments = canonical_display_segments((job or {}).get("result") or {})
    if not segments:
        raise NoteQuestionError("这条记录还没有转录稿，转录完成后才能提问。")
    try:
        moment = float(at) if at is not None and at != "" else None
    except (TypeError, ValueError):
        moment = None
    task_id = str(job.get("task_id") or "")
    stream, model_name = answerer if answerer is not None else _answerer()
    selected = str(passage or "").strip()[:MAX_PASSAGE]
    if not selected or type(passage_at) is not int or not 0 <= passage_at <= 2**53 - 1:
        passage_at = None
    asked_before = job_store.list_note_questions(task_id) if task_id else []
    lines = _lines(segments)
    long = note_question_long.is_long(len(_transcript(lines, _past_an_hour(lines))))
    system, user = (build_long_prompt if long else build_prompt)(
        segments=segments, question=question, at=moment, history=asked_before, passage=selected,
    )
    return Asked(task_id=task_id, question=question, at=moment, passage=selected, passage_at=passage_at,
                 system=system, user=user, stream=stream, model=model_name,
                 segments=tuple(segments), history=tuple(asked_before), long=long)


def _ask_long(
    asked: Asked, on_text: Callable[[str], None], stopped: threading.Event,
    on_status: Callable[[str], None] | None,
) -> str:
    assert asked.stream is not None
    system, user = asked.system, asked.user
    if not asked.long:
        system, user = build_long_prompt(
            segments=list(asked.segments), question=asked.question, at=asked.at,
            history=list(asked.history), passage=asked.passage,
        )
    lines = _lines(list(asked.segments))
    hours = _past_an_hour(lines)
    return note_question_long.ask(
        asked.stream, system, user, lines, lambda seconds: _stamp(seconds, hours), on_text, stopped, on_status,
    )


def _ask(
    asked: Asked, on_text: Callable[[str], None], stopped: threading.Event,
    on_status: Callable[[str], None] | None,
) -> str:
    """The whole transcript, or for a long recording the table of contents;
    a model that says the whole transcript is too long for it is asked again
    the long way, before it has written anything."""
    assert asked.stream is not None
    if asked.long:
        return _ask_long(asked, on_text, stopped, on_status)
    try:
        return asked.stream(asked.system, asked.user, on_text, stopped, on_status)
    except Exception as exc:  # noqa: BLE001 - only a prompt too long is retried
        if stopped.is_set() or not asked.segments or not note_question_long.too_long_for_model(exc):
            raise
    return _ask_long(asked, on_text, stopped, on_status)


def answer(
    asked: Asked, on_text: Callable[[str], None], stopped: threading.Event,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, Any] | None:
    """Ask, handing each piece of the answer to ``on_text`` as it is written,
    and keep the finished turn with the recording. ``None`` when ``stopped``
    was set before the answer was finished: a part answer is not kept."""
    try:
        with model_usage.scope(asked.task_id or None, None, ITEM):
            text = (_ask(asked, on_text, stopped, on_status) or "").strip()
    except NoteQuestionError:
        raise
    except Exception as exc:  # noqa: BLE001 - the reason goes back to the page
        if stopped.is_set():
            return None
        raise NoteQuestionError(_failure(exc)) from exc
    if stopped.is_set():
        return None
    if not text:
        raise NoteQuestionError("模型回了空白，再问一次试试。")
    turn = job_store.insert_note_question(
        asked.task_id, question=asked.question, at=asked.at, passage=asked.passage,
        passage_at=asked.passage_at, answer=text, model=asked.model,
    )
    if turn is None:
        raise NoteQuestionError("这条录像在回答时被删掉了，回答没有保存。")
    return turn


def _failure(exc: Exception) -> str:
    from backend.core import claude_code_note

    raw = str(getattr(exc, "raw_error", "") or "").lower()
    if any(marker in raw for marker in claude_code_note._LIMIT_MARKERS):
        return "这个 Claude 账号的用量到上限了，等额度恢复后再问；没有换用按次计费的模型。"
    return f"模型没有回答：{model_usage.failure_text(str(exc))}"


def history(task_id: str) -> list[dict[str, Any]]:
    return job_store.list_note_questions(task_id)


def clear(task_id: str) -> int:
    return job_store.delete_note_questions(task_id)


def wait_for_agent(asked: Asked) -> dict[str, Any]:
    """Keep a question for the user's own agent to answer; the page shows it
    as waiting until the answer is saved (``save_agent_answer``)."""
    turn = job_store.insert_note_question(
        asked.task_id, question=asked.question, at=asked.at, passage=asked.passage,
        passage_at=asked.passage_at, answer="", model=AGENT,
    )
    if turn is None:
        raise NoteQuestionError("这条录像已经删掉了。")
    return {**turn, "pending": True}


def pending(task_id: str | None = None) -> list[dict[str, Any]]:
    """The questions waiting for the agent, each with what it needs to answer
    as FluentFlow's own model would: the rules, the words around the moment,
    the passage and the questions asked before. The whole transcript is read
    with read_transcript."""
    waiting = []
    for item in job_store.pending_note_questions(task_id):
        job = job_store.get_job(item["task_id"]) or {}
        segments = canonical_display_segments(job.get("result") or {})
        lines = _lines(segments)
        before = [turn for turn in job_store.list_note_questions(item["task_id"]) if not turn["pending"] and turn["id"] < item["id"]]
        hours = _past_an_hour(lines)
        long = {}
        if note_question_long.is_long(len(_transcript(lines, hours))):
            long = {**note_question_long.agent_hint(),
                    "matches": note_question_long.matches(lines, item["question"], lambda s: _stamp(s, hours))}
        waiting.append({
            "task_id": item["task_id"], "question_id": item["id"], "question": item["question"],
            "at": _stamp(item["at"], _past_an_hour(lines)) if item["at"] is not None else None,
            "passage": item["passage"],
            "around": _around(lines, item["at"]) if item["at"] is not None else "",
            "asked_before": [{"question": q, "answer": a} for q, a in _turns(before)],
            "title": str(((job.get("result") or {}).get("display_title")) or job.get("source_filename") or ""),
            **long,
        })
    return waiting


def save_agent_answer(task_id: str, question_id: Any, answer: Any, model: Any = "") -> dict[str, Any]:
    text = str(answer or "").strip()
    if not text:
        raise NoteQuestionError("回答是空的。")
    try:
        number = int(question_id)
    except (TypeError, ValueError) as exc:
        raise NoteQuestionError("question_id 不对。") from exc
    turn = job_store.answer_note_question(task_id, number, answer=text, model=str(model or "agent").strip()[:80])
    if turn is None:
        raise NoteQuestionError("这个问题不在等回答：已经答过、被清空了，或不是这条录像的。")
    return turn
