"""A question asked on the editor page while the video plays (边看边问).

The reader pauses on something and asks about it. The answer is read from
this recording's transcript first, with the time each point was said, so the
page can play it; what the recording does not say is answered in a paragraph
of its own that says so. The note the reader has open goes along, so a
question about a line of it can be answered.

It is answered by the text model in the settings (the user's own Key, billed
per question; one call recorded as 「边看边问」 under the task in
``model_usage``). Nothing is written: saving an answer into the note is the
page's edit, saved like any other. The conversation is not kept; the page
sends the earlier turns with each question.

The transcript and the note come before the question so a follow-up on the
same recording repeats the same opening, which the provider's cache serves
at a fraction of the price.
"""

from __future__ import annotations

from typing import Any, Callable

from backend.core import model_usage, note_section_times
from backend.core.result_schema import canonical_display_segments

ITEM = "边看边问"

MAX_QUESTION = 2000
MAX_TURNS = 6
MAX_TURN_TEXT = 6000
MAX_NOTE = 200_000
# The talk just before the moment asked about is what "这里" means; a little
# after it too, since the reader often pauses a beat late.
BEFORE_SECONDS = 120
AFTER_SECONDS = 30

Chat = Callable[[str, str], str]

SYSTEM = """你在帮一个人回答他看课程视频时冒出的问题。下面给你这条视频的转录稿（每行开头是那一行在视频里的时间）和他正在读的笔记。

回答的规矩：
- 先用视频里讲过的内容回答。用到哪句，就在那句话末尾写上时间点，格式是 [12:34] 或 [1:02:05]，照转录稿行首的时间抄，不编时间。
- 视频里没讲、要靠你自己的知识补的，单独写一段，开头写「视频外补充：」。视频里讲了的，不要再放进这一段。
- 问题里说「这里」「刚才」「这个」，指的是他现在播放到的位置附近的内容。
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


def _transcript(lines: list[tuple[float, str]]) -> str:
    return "\n".join(f"[{clock(start)}] {text}" for start, text in lines)


def _around(lines: list[tuple[float, str]], at: float) -> str:
    near = [(start, text) for start, text in lines if at - BEFORE_SECONDS <= start <= at + AFTER_SECONDS]
    return _transcript(near) or "（这一刻前后没有转录到说话）"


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


def build_prompt(
    *, segments: list[dict[str, Any]], note: str, question: str, at: float | None, history: Any = None,
) -> tuple[str, str]:
    lines = _lines(segments)
    system = f"{SYSTEM}\n\n--- 转录稿 ---\n{_transcript(lines)}"
    if note.strip():
        system += f"\n\n--- 他正在读的笔记 ---\n{note.strip()[:MAX_NOTE]}"
    parts: list[str] = []
    turns = _turns(history)
    if turns:
        parts.append("之前问过的：\n" + "\n\n".join(f"问：{q}\n答：{a}" for q, a in turns))
    if at is not None:
        parts.append(f"他现在播放到 [{clock(at)}]。这一刻前后的原话：\n{_around(lines, at)}")
    parts.append(f"他的问题：{question}")
    return system, "\n\n".join(parts)


def _default_chat() -> tuple[Chat, str] | None:
    from backend.core import ai_summarizer
    from backend.core.local_entry_guards import local_ai_kwargs

    settings = local_ai_kwargs()
    chat = ai_summarizer.text_model_chat(**settings)
    return (chat, ai_summarizer.text_model_name(**settings)) if chat else None


def ask(
    job: dict[str, Any], *, question: Any, at: Any = None, note: Any = "", history: Any = None,
    chat: tuple[Chat, str] | None = None,
) -> dict[str, Any]:
    """The answer to ``question`` about ``job``'s recording, asked at ``at``
    seconds into what the page plays (the transcript's own times)."""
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
    found = chat if chat is not None else _default_chat()
    if found is None:
        raise NoteQuestionError("没有能回答的模型：去设置里给文本模型填一个 Key。")
    answer_with, model_name = found
    system, user = build_prompt(
        segments=segments, note=str(note or ""), question=question, at=moment, history=history,
    )
    task_id = str(job.get("task_id") or "") or None
    try:
        with model_usage.scope(task_id, None, ITEM):
            answer = (answer_with(system, user) or "").strip()
    except Exception as exc:  # noqa: BLE001 - the reason goes back to the page
        raise NoteQuestionError(f"模型没有回答：{model_usage.failure_text(str(exc))}") from exc
    if not answer:
        raise NoteQuestionError("模型回了空白，再问一次试试。")
    return {"answer": answer, "model": model_name}
