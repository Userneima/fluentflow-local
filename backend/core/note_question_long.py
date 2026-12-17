"""边看边问 on a recording too long to send whole (decision 6.142).

Up to ``LONG_CHARS`` of transcript the whole of it goes with every question
(``note_question.build_prompt``, decisions 6.139, 6.140). Past it, or when a
model says the whole transcript is too long for it, the model is given instead:

- a table of contents: every ``MAP_SECONDS`` of the recording, its time and the
  start of what was said, so it can tell where a topic was discussed;
- the first ``OPENING_SECONDS`` word for word (「开头讲了什么」);
- the words around where the video is playing, as for a short recording;
- the lines that carry the question's own words (``matches``);

and may ask, once, for stretches of the transcript by time or by word
(``LOOKUP``) before it answers. The table of contents and the opening come
first and are the same for every question on the recording, so a follow-up
repeats them and the provider's cache serves them.

Measured on the subscription's Sonnet with real transcripts laid end to end
(2026-12-17, ``docs/评测/2026-12-17-超长录像问答.md``): the whole transcript
was answered correctly up to 20 hours (434,000 characters), the first words
coming in 3 to 7 seconds up to 12 hours and in 6 to 14 seconds at 20 to 28
hours; at 60 hours (1.47 million characters, about 1.34 million tokens) the
command line refused it, its limit being 1,000,000 tokens. Asked this way, a
50-hour recording was answered in 2 to 14 seconds to the first words, every
time cited being a line that says what was asked.
"""

from __future__ import annotations

import math
import re
import threading
from typing import Any, Callable

# Characters of transcript (as sent, one ``[time] text`` line each) past which
# the whole of it is no longer sent: about 36 hours of Chinese talk. The whole
# transcript answered better than this way at 20 hours (it found the words the
# speech recognition misspelt) and no slower, so it is kept for as long as it
# fits: the subscription takes 1,000,000 tokens, a character came to 0.9 to
# 1.0 token, and the rules, six earlier turns and the answer need room.
LONG_CHARS = 800_000
MAP_SECONDS = 180
MAP_LINE_CHARS = 90
OPENING_SECONDS = 300
MAX_MATCH_LINES = 30
MAX_MATCH_CHARS = 12_000
# What the model may ask for in one lookup.
MAX_LOOKUPS = 4
MAX_RANGE_SECONDS = 15 * 60
MAX_LOOKUP_CHARS = 40_000
LOOKUP = "查原文"

# A provider refusing a prompt longer than its context window says so in one
# of these ways (Claude Code: "Prompt is too long"; OpenAI-compatible APIs:
# "maximum context length", "context_length_exceeded"; DeepSeek, Qwen: "input
# length", "too long").
_TOO_LONG = ("prompt is too long", "context length", "context_length", "context window", "maximum context",
             "input length", "too many tokens", "too long", "超出最大长度", "上下文长度")

SYSTEM = """你在帮一个人回答他看课程视频时冒出的问题。这条视频很长，转录稿没有整条给你，给你的是：
- 目录：每隔三分钟一行，行首是时间，后面是那段开头说的话（只是开头几十个字）；
- 开头五分钟的原话；
- 问题后面附上他播放位置前后的原话，和转录里含问题里那些词的原话。

目录每行只有那段开头几十个字，读不出那段具体讲了什么。下面两种情况，先不回答，整条回复只写「查原文」和要查的几行，然后停下：
- 要说某一段具体讲了什么，而那段的原话不在上面给你的原话里；
- 要找某个词或说法出现在哪，而附上的原话不够确定找全了（语音识别常把词写成同音字或拆开，比如 LangChain 写成 LongChain、lan chain）。
格式：
查原文
时间 1:02:00-1:10:00
搜 LangChain
搜 LongChain
「时间」要一段原话，一段不超过十五分钟；「搜」要含某个词的原话，几种写法各占一行；合起来最多四行。系统会把原话给你，你再回答，只能查这一次。附上的原话已经够回答时，直接回答。

回答的规矩：
- 先用视频里讲过的内容回答。用到哪句，就在那句话末尾写上时间点，格式是 [1:02:05]，照原话行首的时间原样抄全：时间都是「时:分:秒」，[15:07:30] 是第 15 小时第 7 分 30 秒，不能写成 [0:07:30] 或 [15:07]；不编时间。只在目录里看到、没读到原话的内容，不要写成视频里讲过的细节。
- 视频里没讲、要靠你自己的知识补的，单独写一段，开头写「视频外补充：」。视频里讲了的，不要再放进这一段。
- 能联网时：问题要视频外的事实、最新情况或官方说法，你又拿不准时，先搜再答，查到的写进「视频外补充」，用到哪个网页就在那句后面写成 [网页标题](网址)。视频里答得了的不要搜；找视频里的内容用上面的「查原文」，不要上网搜。
- 查过原文仍没找到他问的东西，第一句就直说「视频里没讲到这个」，再按需要写视频外补充；不要拿视频里不相干的话凑答案。
- 问题里说「这里」「刚才」「这个」，指的是他现在播放到的位置附近的内容；他选了一段文字来问时，指的是那一段。
- 直接回答，一般三到八句；不复述问题，不客套，不总结。
- 用中文。可以用列表和加粗，不用标题。
- 转录稿是语音识别出来的，可能有同音错字；按上下文理解，引用时写正确的词。"""

Line = tuple[float, str]
Stamp = Callable[[float], str]


def is_long(transcript_chars: int) -> bool:
    return transcript_chars > LONG_CHARS


def too_long_for_model(exc: BaseException) -> bool:
    """Whether a model refused the question because the prompt is longer than
    it takes."""
    text = " ".join(str(part) for part in (exc, getattr(exc, "raw_error", "")) if part).lower()
    return any(marker in text for marker in _TOO_LONG)


def _transcript(lines: list[Line], stamp: Stamp) -> str:
    return "\n".join(f"[{stamp(start)}] {text}" for start, text in lines)


def contents(lines: list[Line], stamp: Stamp) -> str:
    """One line per ``MAP_SECONDS``: its time and the start of what was said."""
    rows: list[str] = []
    window = -1
    for start, text in lines:
        here = int(start // MAP_SECONDS)
        if here == window:
            continue
        window = here
        rows.append(f"[{stamp(start)}] {text[:MAP_LINE_CHARS]}")
    return "\n".join(rows)


def opening(lines: list[Line], stamp: Stamp) -> str:
    first = lines[0][0] if lines else 0.0
    return _transcript([line for line in lines if line[0] < first + OPENING_SECONDS], stamp)


_ASKING = ("在哪里", "在哪儿", "在哪", "哪里", "哪儿", "提过", "提到", "说过", "讲过", "说到", "讲到", "讲了",
           "说了", "什么", "怎么", "为什么", "是不是", "有没有", "意思", "这里", "这段", "这个", "那个", "现在",
           "刚才", "视频", "开头", "结尾", "一下", "一个", "他们", "我们", "你们", "他说", "老师", "就是", "还是",
           "可以", "吗", "呢", "吧", "啊", "了", "的", "是", "在", "和", "与", "跟", "他", "她", "它", "我", "你",
           "这", "那", "哪", "谁", "有", "说", "讲", "提", "问", "里", "中", "上", "下")


def _terms(question: str) -> list[str]:
    """The question's own words worth finding: Latin words and numbers as they
    are, Chinese runs with the asking words taken out, cut into pieces of two
    to four characters."""
    terms: set[str] = set()
    for word in re.findall(r"[A-Za-z][A-Za-z0-9.+#-]*|\d+(?:\.\d+)?", question):
        if len(word) >= 2:
            terms.add(word.lower())
    for run in re.findall(r"[\u4e00-\u9fff]+", question):
        for asking in sorted(_ASKING, key=len, reverse=True):
            run = run.replace(asking, " ")
        for piece in run.split():
            for size in range(2, min(4, len(piece)) + 1):
                for at in range(len(piece) - size + 1):
                    terms.add(piece[at:at + size])
    return sorted(terms)


def matches(lines: list[Line], question: str, stamp: Stamp) -> str:
    """The lines that carry the question's words, rarest words counting most,
    in the recording's order."""
    terms = _terms(question)
    if not terms:
        return ""
    lowered = [text.lower() for _, text in lines]
    weight: dict[str, float] = {}
    for term in terms:
        count = sum(term in text for text in lowered)
        if count:
            weight[term] = len(term) / math.log(2 + count)
    scored = [(sum(w for term, w in weight.items() if term in text), index) for index, text in enumerate(lowered)]
    best = sorted((item for item in scored if item[0] > 0), reverse=True)[:MAX_MATCH_LINES]
    chosen: list[Line] = []
    size = 0
    for _, index in sorted(best, key=lambda item: item[1]):
        start, text = lines[index]
        size += len(text) + 12
        if size > MAX_MATCH_CHARS:
            break
        chosen.append((start, text))
    return _transcript(chosen, stamp)


def _seconds(text: str) -> float | None:
    parts = text.strip().split(":")
    if not 2 <= len(parts) <= 3 or not all(part.isdigit() for part in parts):
        return None
    value = 0
    for part in parts:
        value = value * 60 + int(part)
    return float(value)


def parse_lookup(reply: str) -> tuple[list[tuple[float, float]], list[str]] | None:
    """What the model asked for, or ``None`` when its reply is an answer: a
    lookup is a first line that is 「查原文」 alone, then at least one row it
    can act on (an answer that begins 「查原文可以核实……」 is an answer)."""
    rows = [row.strip() for row in reply.strip().splitlines() if row.strip()]
    if not rows or not re.fullmatch(rf"{LOOKUP}\s*[:：]?", rows[0]):
        return None
    ranges: list[tuple[float, float]] = []
    words: list[str] = []
    for row in rows[1:]:
        found = re.match(r"^时间\s*[:：]?\s*\[?([\d:]+)\]?\s*[-–~到至]\s*\[?([\d:]+)\]?", row)
        if found:
            start, end = _seconds(found.group(1)), _seconds(found.group(2))
            if start is not None and end is not None and end > start:
                ranges.append((start, min(end, start + MAX_RANGE_SECONDS)))
            continue
        found = re.match(r"^搜\s*[:：]?\s*(.+)$", row)
        if found and found.group(1).strip():
            words.append(found.group(1).strip()[:40])
    ranges, words = ranges[:MAX_LOOKUPS], words[:max(0, MAX_LOOKUPS - min(len(ranges), MAX_LOOKUPS))]
    return (ranges, words) if ranges or words else None


def look_up(lines: list[Line], ranges: list[tuple[float, float]], words: list[str], stamp: Stamp) -> str:
    """The stretches and the lines asked for, each line once, in order. Each
    thing asked for gets an equal share of ``MAX_LOOKUP_CHARS``, so a common
    word cannot crowd out a stretch asked for by time; one cut short says so."""
    wanted: list[list[int]] = [
        [index for index, (at, _) in enumerate(lines) if start - 15 <= at <= end] for start, end in ranges
    ] + [
        [index for index, (_, text) in enumerate(lines) if word.lower() in text.lower()] for word in words
    ]
    share = MAX_LOOKUP_CHARS // max(1, len(wanted))
    chosen: dict[int, str] = {}
    cut: list[str] = []
    needles = [""] * len(ranges) + [word.lower() for word in words]
    for asked, needle, found in zip(
        [f"时间 {stamp(a)}-{stamp(b)}" for a, b in ranges] + [f"搜 {w}" for w in words], needles, wanted,
    ):
        size = 0
        for place, index in enumerate(found):
            line = lines[index][1]
            size += len(line) + 12
            if size > share:
                cut.append(asked)
                if place == 0:
                    # A single line longer than the share still comes, cut to
                    # it around the word looked for.
                    hit = line.lower().find(needle) if needle else 0
                    begin = max(0, min(hit - share // 2, len(line) - share))
                    chosen.setdefault(index, line[begin:begin + share])
                break
            chosen[index] = line
    text = _transcript([(lines[index][0], chosen[index]) for index in sorted(chosen)], stamp)
    if cut and text:
        text += f"\n（{'、'.join(cut)} 的原话太多，只给了前面一部分）"
    return text


def build_prompt(
    lines: list[Line], stamp: Stamp, *, question: str, earlier: list[str], around: str | None,
) -> tuple[str, str]:
    """``earlier`` are the parts of the question that come before the words
    around the moment (the questions asked before); ``around`` the words around
    where the video is playing, already written, ``None`` when no moment was
    given."""
    system = (f"{SYSTEM}\n\n--- 目录 ---\n{contents(lines, stamp)}"
              f"\n\n--- 开头五分钟的原话 ---\n{opening(lines, stamp)}")
    parts = list(earlier)
    if around is not None:
        parts.append(around)
    found = matches(lines, question, stamp)
    if found:
        parts.append(f"转录里含问题里那些词的原话：\n{found}")
    return system, "\n\n".join(parts)


Stream = Callable[[str, str, Callable[[str], None], threading.Event, Callable[[str], None] | None], str]


def ask(
    stream: Stream, system: str, user: str, lines: list[Line], stamp: Stamp,
    on_text: Callable[[str], None], stopped: threading.Event, on_status: Callable[[str], None] | None = None,
) -> str:
    """Ask, and when the model first asks to look something up, hand it what it
    asked for and ask once more. A reply that is an answer is written out as
    it comes; a lookup is held back, the page sees only the answer."""
    held: list[str] = []
    passing = [False]

    def watch(piece: str) -> None:
        if passing[0]:
            on_text(piece)
            return
        held.append(piece)
        so_far = "".join(held).lstrip()
        if len(so_far) >= len(LOOKUP) and not so_far.startswith(LOOKUP):
            passing[0] = True
            on_text("".join(held))

    reply = stream(system, user, watch, stopped, on_status) or ""
    if stopped.is_set():
        return reply
    wanted = parse_lookup(reply)
    if wanted is None:
        if not passing[0] and held:
            on_text("".join(held))
        return reply
    ranges, words = wanted
    found = look_up(lines, ranges, words, stamp) or "（没有找到这些原话）"
    again = (f"{user}\n\n你查的原文：\n{found}\n\n"
             "现在回答他的问题。不能再查了，不要再写「查原文」；查到的原话里仍没有的，第一句就直说「视频里没讲到这个」。")
    return stream(system, again, on_text, stopped, on_status) or ""


def agent_hint() -> dict[str, Any]:
    """What a question waiting for the user's own agent says about a long
    recording: read only the pages it needs."""
    return {
        "long_recording": True,
        "how_to_read": ("这条录像很长，不要整条读：按 around、matches 判断要看哪一段，用 read_transcript "
                        "按页读，每页写着 starts_at/ends_at，只读用得上的那几页。"),
    }
