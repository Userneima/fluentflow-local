"""The doubtful bits of a note, on a page the owner can open from his phone.

Requirement (owner, 2026-12-01): reading a note on the phone is fine except
for the places he does not trust — and those are exactly where the transcript
itself is wrong, so asking an agent to check them only repeats the mistake.
He has to hear it. Sending the whole recording is out (too big, and it would
be the whole meeting online); what goes up is only the few seconds around each
doubtful word.

Where the doubts come from: the note writes every word it could not make out,
or that reads wrong, verbatim from the transcript and marks it 「（存疑）」
(see `backend/note_skills/fluentflow-note-default/SKILL.md`). So each one is
found in the transcript by that very word — the note copied it — and cut from
the recording `playback` refers to: the cut media when the recording was cut,
the playback audio otherwise.

What the page is: `https://review.fluentflow.icu/n/<id>`, the key
entered once at `/enter` (the site lives in its own repository,
`fluentflow-review`). A note published once keeps its address: publishing it
again replaces that page's clips, so the note being edited does not leave a
page pointing at sentences it no longer carries.
The address is kept on the task (`review_page`), the way its Feishu document
is, and the editor shows it.

Nothing here may cost the note or its Feishu export: every failure is recorded
as `review_page_error` and tried again the next time the note is exported or
changed.

The page follows the note. Until 2026-12-03 it was only published after an
export and after a Feishu sync pushed the note up, so a note edited on the page
or pulled back from Feishu left the phone on the old sentences: the ABF note
had one doubt left while its page still asked about seven (owner: 「手机端的
存疑还是不全」). A note that has a page, or was exported to Feishu (only those
get one, decision 6.115), is published again whenever its words change
(`_on_result_saved`), after the edits stop.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import re
import secrets
import subprocess
import tempfile
import time
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from backend.core import ffmpeg_cmd, job_store

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://review.fluentflow.icu"
# How much of the recording each side of the doubtful stretch keeps.
PAD_SECONDS = 1.5
# One clip is short by nature; this keeps a mislocated row from pulling in a
# minute of the meeting.
MAX_CLIP_SECONDS = 40.0
# A word's own rows can all be another sentence (「晶晶」 written down as 「金金」
# where the note means it). The best three-row stretch by the note's words
# alone wins when it scores at least this much above the best stretch carrying
# the word. On the two real notes (22 places) the two misplacements score
# 12.1× and 6.4× higher, by 6.0 and 4.9; the closest correct place with several
# hits is 2.5× and would not move, and the ratio alone could tip on a single
# shared rare word, so the margin is required too.
CONTEXT_OVER_WORD_RATIO = 3.0
CONTEXT_OVER_WORD_MARGIN = 2.0
# The word said this close to where the note's other words point is the same
# passage, so the clip goes to the word. The two real misplacements above lie
# 34 and 106 seconds from the nearest row carrying the word.
SAME_PASSAGE_SECONDS = 20.0
# Vercel cuts a function's request body at 4.5 MB. All clips travel inside one
# JSON body (base64), so a long note with many clips could not be published at
# all; keep a little room and shorten the clips instead (see `_publish`).
MAX_BODY_BYTES = 4_200_000
# The shortest a clip may be shortened to before giving up.
MIN_CLIP_SECONDS = 5.0

# The note writes its doubts in more than one shape: 「词（存疑）」, but also
# 「（转录稿此处作「进化大学」，存疑）」 and 「（存疑，转录作高的code）」. All of
# them are found by where 「存疑」 itself stands; what it is about is the word
# the bracket names as the transcript's, or the word just before it. When the
# note only says it could not make the word out (「所在机构的名字转录不清」
# （存疑）) there is no word to mark, and the whole sentence is shown instead.
DOUBT = "存疑"
# A sentence runs to one of these; the page shows the whole of it, so the
# doubtful word is read in its own words rather than a cut-off window.
SENTENCE_END = "。！？；\n"
KEEP_AROUND = 80
# What the page prints as 「转录稿这一段」: the line with the word, with one
# line on each side while the three stay this short. A longer stretch is a
# paragraph and the word gets lost in it, so only its own line is shown.
SAY_SPAN_SECONDS = 12.0
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
LATIN = re.compile(r"[a-z0-9][a-z0-9+#._-]*")

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-page")


def _base() -> str:
    return (os.environ.get("FLUENTFLOW_REVIEW_URL") or DEFAULT_URL).rstrip("/")


def _token() -> str:
    return os.environ.get("FLUENTFLOW_REVIEW_TOKEN") or ""


def enabled() -> bool:
    """Only when the owner has set up the page; otherwise every export is
    left exactly as it was."""
    return bool(_token())


# ── where the doubts are ────────────────────────────────────────────────────


_WORD_CHARS = "\u4e00-\u9fffA-Za-z0-9+#._-"
_WORD_BEFORE = re.compile(f"[{_WORD_CHARS}]{{1,8}}$")
_QUOTED = re.compile(r"[「『\"\']([^」』\"\']{1,24})[」』\"\']")
# 「转录作「起微群」」, 「转录稿此处作「进化大学」」, 「转录为「高的code」」, and
# the same word without quotes: 「（存疑，转录作高的code）」.
_TRANSCRIBED = re.compile(r"转录[^「」（）()，。；]{0,8}?(?:作|为)\s*[「『\"\']?([^」』\"\'）)，。；\s]{1,24})")
# The words right before a word the note quotes from the transcript
# (「（转录为「」, 「（存疑：转录原文「」, 「（转录稿显示为「」). Only wordings that quote: after
# 「转录不清疑为」 stands the note's guess, which may never have been said.
_QUOTES_TRANSCRIPT = re.compile(r"转录(?:稿|原文|中|里|此处|这里)*(?:写|显示|记|识别)?(?:作|为|成)?\s*[「『\"\']?\s*$")
_QUOTE_CLOSE = "」』\"'"
_BRACKETS = (("（", "）"), ("(", ")"), ("「", "」"), ("『", "』"))


def _named_word(inner: str, opened: int) -> tuple[str, int, int] | None:
    """The word the bracket says the transcript has, with where it stands."""
    quoted = _QUOTED.search(inner)
    said = _TRANSCRIBED.search(inner)
    if quoted or said:
        hit = quoted or said
        word = hit.group(1)
        start = opened + 1 + hit.start(1)
        return word, start, start + len(word)
    # 「（会上称 C-Lens，存疑）」: the word is named without quotes.
    latin = re.search(r"[A-Za-z0-9][A-Za-z0-9+#._-]{1,23}", inner)
    if latin:
        start = opened + 1 + latin.start()
        return latin.group(0), start, start + len(latin.group(0))
    return None


def _doubt(text: str, at: int) -> tuple[str, int, int, bool] | None:
    """The word a 「存疑」 is about and where it stands: its start, where the
    sentence continues after it, and whether the note wrote the doubt inside
    a bracket of its own (`tagged`).

    An empty word means the note itself says it could not make the word out;
    then the mark is the 「存疑」 itself, and the page prints the whole
    sentence without highlighting anything."""
    left = text[at - 1] if at else ""
    right = text[at + len(DOUBT)] if at + len(DOUBT) < len(text) else ""
    if left in "「『\"'" and right in _QUOTE_CLOSE:
        return None  # the note explaining the convention, not a doubt
    marker = (at, at)
    opened = max(text.rfind("（", 0, at), text.rfind("(", 0, at))
    if opened != -1 and not any(ch in "）)" for ch in text[opened:at]):
        closing = next((i for i in range(at, len(text)) if text[i] in "）)"), len(text))
        inner = text[opened + 1:closing]
        named = _named_word(inner, opened)
        if named:
            # 「（转录稿此处作「进化大学」，存疑）」: the note's own bracket is
            # part of the sentence; it stays whole and the site does not print
            # a second 「（存疑）」.
            return named[0], named[1], named[2], True
        if inner.replace(DOUBT, "").strip("，,、：: \u3000"):
            # 「（其中一位是张涛，所在机构的名字转录不清，存疑）」: nothing to
            # mark; the whole sentence goes out as the note wrote it.
            return "", *marker, True
        # 「GEO（存疑）」 or 「「中海」（存疑）」: the word stands before the
        # bracket, inside its quotes when it has them.
        trimmed = text[:opened].rstrip(_QUOTE_CLOSE)
        word = _WORD_BEFORE.search(trimmed)
        if word:
            return word.group(0), len(trimmed) - len(word.group(0)), len(trimmed), False
        return "", *marker, False
    word = _WORD_BEFORE.search(text[:at])
    if word:
        return word.group(0), at - len(word.group(0)), at, False
    return "", *marker, False


_MARKER_IN_PARENS = re.compile(r"[（(]\s*存疑\s*[）)]")
_MARKER_WITH_COMMA = re.compile(r"[，,、]\s*存疑\s*[，,、]?")
_MARKER_ALONE = re.compile(r"存疑\s*[，,、]?")
_MARKDOWN_HEAD = re.compile(r"^\s*(?:#{1,6}\s+|[-*+·]\s+|\d{1,2}[.、)]\s+)")
_INLINE_LINK = re.compile(r"\[([^\]\n]+)\]\([^)\n]*\)")


def _clean(part: str, keep_marker: bool) -> str:
    """What goes out is the note's sentence, not its markup and — for a plain
    「词（存疑）」 — not the doubt marker either (the page prints 「（存疑）」
    itself there). A bracket that explains the transcript's word is kept as the
    note wrote it, marker and all."""
    if not keep_marker:
        part = _MARKER_IN_PARENS.sub("", part)
        part = _MARKER_WITH_COMMA.sub("", part)
        part = _MARKER_ALONE.sub("", part)
    part = _INLINE_LINK.sub(r"\1", part)
    part = part.replace("**", "").replace("__", "").replace("`", "")
    part = _MARKDOWN_HEAD.sub("", part)
    return part


def _cut_before(text: str) -> str:
    """The tail of a long sentence, kept whole when a bracket spans the cut,
    so the page never shows half of one."""
    if len(text) <= KEEP_AROUND:
        return text
    kept, dropped = text[-KEEP_AROUND:], text[:-KEEP_AROUND]
    for open_ch, close_ch in _BRACKETS:
        if dropped.count(open_ch) > dropped.count(close_ch) and kept.count(close_ch):
            return text
    return "…" + kept.lstrip("，；：、 \n")


def _cut_after(text: str) -> str:
    """The head of a long sentence, kept whole when a bracket spans the cut."""
    if len(text) <= KEEP_AROUND:
        return text
    kept, dropped = text[:KEEP_AROUND], text[KEEP_AROUND:]
    for open_ch, close_ch in _BRACKETS:
        if kept.count(open_ch) > kept.count(close_ch) and dropped.count(close_ch):
            return text
    return kept.rstrip("，；：、 \n") + "…"


# 「（转录作「起微群」）」 is a doubt too, though it does not say 「存疑」: the
# note names the word the transcript has (decision 6.115).
_TRANSCRIBED_BRACKET = re.compile(r"[（(][^（）()]*?转录[^（）()]*[）)]")


def _mark_spans(text: str) -> list[tuple[int, int]]:
    """Where the note marks a doubt, in the note's order: every 「存疑」 that is
    a marker, and every bracket naming the transcript's word without one.

    「存疑」 running on into more words (「没有存疑的地方」) is the note talking
    about doubts, not marking one; a marker ends at a bracket, punctuation or
    the line."""
    spans: list[tuple[int, int]] = []
    for hit in re.finditer(DOUBT, text):
        after = text[hit.end():hit.end() + 1]
        if after and (after.isalnum() or "\u4e00" <= after <= "\u9fff"):
            continue
        spans.append((hit.start(), hit.end()))
    for bracket in _TRANSCRIBED_BRACKET.finditer(text):
        if DOUBT in bracket.group(0):
            continue  # already found by its 「存疑」
        said = _TRANSCRIBED.search(bracket.group(0))
        # Without 「存疑」 only a quoted word counts: 「（转录为英文）」 says what
        # language the transcript is in, not which word it misheard.
        if said and _QUOTED.search(bracket.group(0)[said.start():]):
            at = bracket.start() + said.start()
            spans.append((at, at))
    return sorted(spans)


def marks(note: str) -> list[tuple[str, str, str, bool]]:
    """Every doubt in the note, with the words of its sentence on each side,
    and whether the note wrote the doubt in its own bracket (`tagged`).

    The whole sentence is what he has to read to know what to listen for; a
    fixed window would start mid-word. A very long sentence keeps the words
    around the doubt, cut where no bracket or quote is left open.
    """
    text = note or ""
    found: list[tuple[str, str, str, bool]] = []
    for hit_start, hit_end in _mark_spans(text):
        picked = _doubt(text, hit_start)
        if picked is None:
            continue
        phrase, start, end, tagged = picked
        left = max(text.rfind(mark, 0, hit_start) for mark in SENTENCE_END) + 1
        ends = [at for at in (text.find(mark, hit_end) for mark in SENTENCE_END) if at != -1]
        right = min(ends) if ends else len(text)
        # 「。」 often stands inside the bracket or quote that closes the
        # sentence (「…吧。」); carry it and the closing marks along so none is
        # left open.
        end_of_sentence = right + 1 if right < len(text) else right
        while end_of_sentence < len(text) and text[end_of_sentence] in "」』）)\"'":
            end_of_sentence += 1
        before = _clean(text[left:start], tagged).lstrip("。，；：、 \n")
        after = _clean(text[end:end_of_sentence], tagged).rstrip()
        if not phrase and not tagged:
            # The marker sat at the end of its own words (「…转录不清，存疑」);
            # the page puts 「（存疑）」 where it stands.
            before = before.rstrip("，,、；：")
        before = _cut_before(before)
        after = _cut_after(after)
        found.append((phrase, before, after, tagged))
    return found


def _timeline(task_id: str, result: dict[str, Any]) -> tuple[list[dict[str, Any]], Optional[Path]]:
    """The recording to cut clips from and the transcript lines on its clock,
    chosen together: a cut file with the recording's times (or the reverse)
    plays the wrong words. Which file and which clock is decided once, in
    `visual_note_job` (the note reads the same pair)."""
    from backend.core import visual_note_job as vn

    media = vn.cut_media(task_id, result)
    if media is not None:
        try:
            _text, _report, segments = vn._transcript_for_media(task_id, result, media)
        except vn.VisualNoteError:
            return [], None
        path: Optional[Path] = media.path
    elif not vn._transcript_is_native_to_cut_media(result):
        # No cut to read (never cut, or not yet): the playback audio is the
        # recording, on the transcript's own clock.
        from backend.core.storage_paths import _artifact_storage_dir

        artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
        name = str((artifacts.get("playback_audio") or {}).get("filename") or "")
        path = _artifact_storage_dir() / task_id / name if name else None
        if path is None or not path.is_file():
            return [], None
        from backend.core import cut_timeline

        segments = cut_timeline.timeline_segments(result)
    else:
        return [], None
    rows = []
    for segment in segments:
        try:
            rows.append({"start": float(segment["start"]), "end": float(segment["end"]),
                         "text": str(segment.get("text") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    return rows, path


def _terms(text: str) -> set[str]:
    flat = re.sub(r"[`*_~>#|]", " ", text).lower()
    found: set[str] = set()
    for run in CJK.findall(flat):
        found |= {run[i:i + 2] for i in range(len(run) - 1)}
    found |= {word for word in LATIN.findall(flat) if len(word) >= 2}
    return found


def _refine(phrase: str, transcript: str) -> str:
    """The doubtful word as the recording has it.

    The note writes the word verbatim, but Chinese has no spaces: the words
    before it come along (「以及三叶提到的李迪」). The longest tail of that run
    the transcript actually says is the word itself."""
    if phrase in transcript:
        return phrase
    for size in range(min(8, len(phrase)), 1, -1):
        tail = phrase[-size:]
        if tail in transcript:
            return tail
    return phrase


def locate(rows: list[dict[str, Any]], phrase: str, context: str, verbatim: bool = False) -> int | None:
    """The row that said this: the one carrying the word itself when the
    transcript has it, else the one sharing the rarest words with it.

    A word said several times is told apart by the words around it in the
    note, so a name mentioned once in passing is not taken for the place the
    note doubts. And when the word is said several times, one of those rows
    can be a different sentence altogether — the note's word heard as
    another (「晶晶」 written down as 「金金」, 「GPG5.6」 as 「gbt5.6」). When
    the best row by the note's own words alone scores far above every row
    carrying the word, that row is where the sentence was actually said.

    Two things keep the clip on the word even then, at the row carrying it
    nearest to that place: the note quotes the word from the transcript
    (`verbatim`, 「（转录为「办谈层」）」), so it cannot have been heard as
    another; or the word is said within `SAME_PASSAGE_SECONDS` of there. One
    sentence of the note can sum up more than a minute of talk, and its other
    words then point at the start of it."""
    wanted_word = phrase.lower().strip("「」『』\"'")
    hits = [at for at, row in enumerate(rows) if wanted_word and wanted_word in row["text"].lower()]
    index = [_terms(row["text"]) for row in rows]
    weight: dict[str, int] = {}
    for row in index:
        for term in row:
            weight[term] = weight.get(term, 0) + 1

    def score(wanted: set[str], terms: set[str]) -> float:
        return sum(1.0 / math.log(2 + weight.get(term, 1)) for term in (wanted & terms))

    around = _terms(context)

    def stretch(at: int) -> set[str]:
        return index[max(0, at - 1)] | index[at] | index[min(len(index) - 1, at + 1)]

    if len(hits) == 1:
        return hits[0]
    if hits:
        best_hit, best_hit_score = None, 0.0
        for at in hits:
            found = score(around, stretch(at))
            if found > best_hit_score:
                best_hit, best_hit_score = at, found
        if best_hit is None:
            # Nothing in the note's words is in the transcript either; the
            # first place the word is said is still the answer.
            best_hit = hits[0]
        best_any, best_any_score = None, 0.0
        for at in range(len(index)):
            found = score(around, stretch(at))
            if found > best_any_score:
                best_any, best_any_score = at, found
        if (best_any is not None
                and best_any_score >= best_hit_score * CONTEXT_OVER_WORD_RATIO
                and best_any_score - best_hit_score >= CONTEXT_OVER_WORD_MARGIN):
            there = rows[best_any]["start"]
            nearest = min(hits, key=lambda at: abs(rows[at]["start"] - there))
            if verbatim or abs(rows[nearest]["start"] - there) <= SAME_PASSAGE_SECONDS:
                return nearest
            return best_any
        return best_hit
    wanted = _terms(phrase)
    if len(phrase) < 4:
        wanted |= around
    if not wanted:
        return None
    best, best_at = 0.0, None
    for at, row in enumerate(index):
        found = score(wanted, row)
        if found > best:
            best, best_at = found, at
    return best_at


def _clip(media: Path, start: float, length: float, target: Path) -> bool:
    try:
        ffmpeg_cmd.run(
            ["ffmpeg", "-y", "-ss", f"{max(0.0, start):.2f}", "-t", f"{length:.2f}", "-i", str(media),
             "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(target)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning("could not cut %s at %.1fs: %s", media.name, start, exc)
        return False
    return target.is_file()


def _said_rows(rows: list[dict[str, Any]], at: int) -> tuple[int, int]:
    """The lines the page prints as 「转录稿这一段」: the one carrying the word,
    with one on each side while the three stay short. A long stretch is a
    paragraph, and the word gets lost in it."""
    first, last = max(0, at - 1), min(len(rows) - 1, at + 1)
    if rows[last]["end"] - rows[first]["start"] <= SAY_SPAN_SECONDS:
        return first, last
    if len(rows[at]["text"].strip()) >= 10:
        return at, at
    # The word's own line is one word (「中海」): the line after it is that
    # sentence, not more of the stretch.
    if at + 1 < len(rows):
        return at, at + 1
    if at > 0:
        return at - 1, at
    return at, at


def items(task_id: str, result: dict[str, Any], workdir: Path,
          clip_seconds: float = MAX_CLIP_SECONDS) -> tuple[list[dict[str, Any]], str]:
    """One entry per doubtful word, each with its clip, ready to publish; and
    why there are none when the note has doubts but its recording cannot be
    read (an empty string when all is well).

    A place that cannot be located or cut is still returned, with an empty
    `audio`: the page shows the sentence and says the stretch was not found,
    so no doubt silently disappears from the list.

    `clip_seconds` caps each clip; `_publish` lowers it when the whole body
    would be over the site's request limit."""
    note = str(result.get("summary_markdown") or "")
    found = marks(note)
    if not found:
        return [], ""
    rows, media = _timeline(task_id, result)
    if not rows or media is None:
        return [], "读不到这篇的录音或转录稿"
    transcript = "".join(row["text"] for row in rows)
    out: list[dict[str, Any]] = []
    for number, (phrase, before, after, tagged) in enumerate(found, 1):
        full = phrase
        phrase = _refine(phrase, transcript)
        if full != phrase and full.endswith(phrase):
            # The transcript has the tail of the run the note wrote
            # (「及三叶提到的李迪」): the words the word loses stay in the
            # sentence, only the word itself is marked.
            before += full[:len(full) - len(phrase)]
        # Only the whole quoted word counts: a tail of it (「tp7 的接口」 found
        # as 「的接口」) can be said anywhere.
        verbatim = tagged and phrase == full and bool(_QUOTES_TRANSCRIPT.search(before))
        at = locate(rows, phrase, before + after, verbatim)
        entry: dict[str, Any] = {"n": number, "phrase": phrase, "before": before, "after": after,
                                 "tagged": tagged, "said": "", "start": 0.0,
                                 "duration": 0.0, "audio": ""}
        if at is not None:
            span = 1
            if not phrase or phrase.lower() not in rows[at]["text"].lower():
                # The note's words found the place, not the word itself: the
                # sentence there runs over several short rows, and the word
                # was heard as another.
                span = 2
            first, last = max(0, at - span), min(len(rows) - 1, at + span)
            start = max(0.0, rows[first]["start"] - PAD_SECONDS)
            end = rows[last]["end"] + PAD_SECONDS
            if end - start > clip_seconds:
                # Too long for the cap: keep the line that was found in the
                # middle and drop context from both sides, never the line.
                middle = (rows[at]["start"] + rows[at]["end"]) / 2
                start = max(start, middle - clip_seconds / 2)
                end = start + clip_seconds
            said_first, said_last = _said_rows(rows, at)
            entry["start"] = start
            entry["duration"] = end - start
            entry["said"] = "".join(row["text"] for row in rows[said_first:said_last + 1])
            target = workdir / f"{number:02d}.mp3"
            if entry["duration"] > 0 and _clip(media, start, entry["duration"], target):
                entry["audio"] = base64.b64encode(target.read_bytes()).decode()
        out.append(entry)
    return out, ""


def _note_title(result: dict[str, Any]) -> str:
    """The note's own title, the one Feishu has, not the recording's file name."""
    lark = result.get("lark_response") if isinstance(result.get("lark_response"), dict) else {}
    for candidate in (lark.get("doc_title"), result.get("lark_doc_title")):
        if str(candidate or "").strip():
            return str(candidate).strip()
    for line in str(result.get("summary_markdown") or "").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return str(result.get("display_title") or result.get("raw_title") or "一篇笔记").strip()


# ── the page ────────────────────────────────────────────────────────────────


_last_rev = 0


def _publish(task_id: str, result: dict[str, Any], runner: Any = None) -> dict[str, Any] | None:
    if not enabled():
        return None
    known_page = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
    # A first page is named here and kept on the task before it is sent: if the
    # site makes it but the answer is lost, the retry sends the same id and key
    # and lands on that page instead of making a second one (C7, 2026-12-04).
    # Until the site answers, that name is the page this note may have.
    draft = result.get("review_page_draft") if isinstance(result.get("review_page_draft"), dict) else {}
    if not known_page.get("id") and not draft.get("id") and not str((result.get("lark_response") or {}).get("url") or ""):
        # A first page only for a note whose Feishu copy exists (decision
        # 6.115): the page's 「去飞书改」 is that document, and a note that never
        # reached Feishu does not leave this machine.
        return None
    note = str(result.get("summary_markdown") or "")
    doubts = len(marks(note))
    known = known_page
    with tempfile.TemporaryDirectory() as folder:
        # All clips travel in one JSON body (base64), and Vercel cuts a request
        # at 4.5 MB. A long note with many clips is shortened step by step
        # (halving the cap) rather than failing whole; if even the shortest
        # clips do not fit, say so instead of sending a doomed request.
        clip_seconds = MAX_CLIP_SECONDS
        while True:
            built, missing = items(task_id, result, Path(folder), clip_seconds)
            if missing:
                # Publishing nothing would wipe the page he already has; leave
                # it as it was and try again when the note is exported or
                # changed.
                _record(task_id, review_page_error=f"存疑核对页这次没发：{missing}，已有页面保持原样。下次会再试。")
                return None
            if not built and not known.get("id") and not draft.get("id") and not doubts:
                _record(task_id, review_page_error=None)
                return None
            if doubts and not any(entry.get("audio") for entry in built) and (known.get("id") or draft.get("id")):
                # Every clip failed while a page with clips is already up: that
                # looks like the machine, not the note — keep the old page.
                _record(task_id, review_page_error="这篇的存疑片段这次一段也没切出来，已有的核对页保持原样。下次会再试。")
                return None
            without_audio = [entry["n"] for entry in built if not entry.get("audio")]
            notice = None
            if without_audio:
                places = "、".join(f"第 {number} 处" for number in without_audio)
                notice = f"存疑核对页已发，但{places}没找到对应的话（页面上这几处没有音频）；下次会再试。"
            body: dict[str, Any] = {
                "title": _note_title(result),
                "source": str(result.get("filename") or ""),
                # What he edits after hearing it: the note's own copy in Feishu.
                "feishuUrl": str((result.get("lark_response") or {}).get("url") or ""),
                # The day he submitted the recording (the task's `created_at`);
                # this machine does not record the day the recording was made.
                "date": str((job_store.get_job(task_id) or {}).get("created_at") or ""),
                "items": built,
            }
            if known.get("id") and known.get("key"):
                # The note dropped its last doubt: the page it already has says
                # so instead of keeping clips of sentences no longer in the note.
                body["id"], body["key"] = known["id"], known["key"]
            else:
                if not (draft.get("id") and draft.get("key")):
                    draft = {"id": secrets.token_hex(6), "key": secrets.token_hex(12)}
                    _record(task_id, review_page_draft=draft)
                body["id"], body["key"], body["create"] = draft["id"], draft["key"], True
            payload = json.dumps(body).encode()
            if len(payload) <= MAX_BODY_BYTES or clip_seconds <= MIN_CLIP_SECONDS:
                break
            clip_seconds = max(MIN_CLIP_SECONDS, clip_seconds / 2)
        if len(payload) > MAX_BODY_BYTES:
            _record(task_id, review_page_error=(
                f"这篇的存疑片段太多，压到最短还有约 {len(payload) / 1_000_000:.1f} MB，"
                "超过一次能发的 4.5 MB，这次没发。下次会再试。"))
            return None
        # When this version was built: the site refuses an earlier one that
        # reaches it later (a first send still running when the note was
        # emptied must not bring its clips back; Codex 12-04 round 2 #4). The
        # publish worker sends one at a time, so this only grows.
        global _last_rev
        _last_rev = max(int(time.time() * 1000), _last_rev + 1)
        body["rev"] = _last_rev
        payload = json.dumps(body).encode()
        request = urllib.request.Request(
            f"{_base()}/api/publish",
            data=payload,
            headers={"content-type": "application/json", "authorization": f"Bearer {_token()}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as answer:
                answered = json.loads(answer.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 409 and body.get("create"):
                # Another page already has this id under another key: name a
                # new one next time rather than asking for this one forever.
                _record(task_id, review_page_draft=None)
            raise
    # `note`: which words the page shows, so a page left behind (an edit
    # saved just before the service stopped, a page from before pages followed
    # edits) is found and sent again at the next start (`catch_up`).
    page = {"url": answered["url"], "id": answered["id"], "key": answered["key"], "note": _note_print(note)}
    cleanup = answered.get("cleanup")
    # Old clips the site had to leave (too new to delete safely, or a delete
    # that failed): `sweep_leftovers` asks again later (C8, 2026-12-04). A
    # site from before that says nothing; the page is then left unflagged,
    # and `sweep_leftovers` asks about it once.
    if isinstance(cleanup, dict):
        page["sweep"] = bool(cleanup.get("failed") or int(cleanup.get("left") or 0) > 0)
    _record(task_id, review_page=page, review_page_draft=None, review_page_error=notice)
    return page


def _site_says(exc: urllib.error.HTTPError, error: str) -> bool:
    """Whether a refusal came from the review site itself saying `error`, not
    from a page the site does not have (an older deploy answers a route it
    lacks with an HTML 404)."""
    try:
        return json.loads(exc.read()).get("error") == error
    except (ValueError, AttributeError, OSError):
        return False


def publish(task_id: str, result: dict[str, Any] | None = None, runner: Any = None) -> dict[str, Any] | None:
    """Put this note's doubtful bits online, or update the page it already has.
    Never raises: a failure is kept on the task and tried again later."""
    from backend.core import test_copy

    if not enabled() or test_copy.enabled():
        return None
    if result is None:
        job = job_store.get_job(task_id)
        result = job.get("result") if isinstance(job, dict) and isinstance(job.get("result"), dict) else None
    if not result:
        return None
    try:
        return _publish(task_id, result, runner)
    except Exception as exc:  # noqa: BLE001 - the note and its Feishu copy are fine
        logger.warning("review page of %s not published: %s", task_id, exc)
        _record(task_id, review_page_error=f"存疑核对页没发出去（{exc}）。下次导出或改笔记时会再试。")
        return None


def _sweep_one(task_id: str, every: bool = False) -> None:
    job = job_store.get_job(task_id) or {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    page = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
    if not (page.get("sweep") or every) or not page.get("id"):
        return
    request = urllib.request.Request(
        f"{_base()}/api/sweep",
        data=json.dumps({"id": page["id"]}).encode(),
        headers={"content-type": "application/json", "authorization": f"Bearer {_token()}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            swept = json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        if exc.code != 404 or not _site_says(exc, "not found"):
            raise
        swept = {"left": 0, "failed": False}  # the page is gone, and its files with it
    done = int(swept.get("left") or 0) == 0 and not swept.get("failed")
    if "sweep" not in page or bool(page.get("sweep")) == done:
        # An unflagged page records the outcome either way, so it is asked once.
        _record(task_id, review_page={**page, "sweep": not done})


def sweep_leftovers() -> None:
    """Ask the site to delete the old clips earlier publishes had to leave.
    Runs on the publish worker, so it never races a publish of the same note
    rewriting ``review_page``; a failure stays flagged for the next round."""
    from backend.core import test_copy

    if not enabled() or test_copy.enabled():
        return
    for task_id, _page_id, _studied, _changed in job_store.list_review_pages():
        job = job_store.get_job(task_id) or {}
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        page = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
        # A page published by code from before cleanups were reported (or
        # answered by a site that ran it) has no flag at all: it is asked once,
        # then carries one (Codex 12-04 #5). Asking every page at each start
        # would spend the store's monthly listing allowance.
        unknown = "sweep" not in page
        if not page.get("id") or not (page.get("sweep") or unknown):
            continue
        try:
            _sweep_one(task_id, unknown)
        except Exception as exc:  # noqa: BLE001 - tried again next round
            logger.warning("old clips of the review page of %s not swept: %s", task_id, exc)
            if not page.get("sweep"):
                _record(task_id, review_page={**page, "sweep": True})


def schedule_sweep() -> None:
    """`sweep_leftovers` on the publish worker, behind any publish queued."""
    if enabled():
        _WORKER.submit(sweep_leftovers)


def schedule(task_id: str, result: dict[str, Any] | None = None) -> None:
    """Publish without holding up the export that asked for it."""
    if not enabled():
        return
    _WORKER.submit(publish, task_id, result)


# The page is edited on every pause in typing, so publishing each save would
# cut clips for half a sentence. The page follows once the edits stop; an
# export, a Feishu pull or a rewritten note still publishes at once.
QUIET_SECONDS = 20.0
_QUIET: dict[str, threading.Timer] = {}
_QUIET_LOCK = threading.Lock()


def note_changed(task_id: str) -> None:
    """Publish this note again once it has stopped changing."""
    with _QUIET_LOCK:
        running = _QUIET.pop(task_id, None)
        if running is not None:
            running.cancel()
        timer = threading.Timer(QUIET_SECONDS, _while_quiet, args=(task_id,))
        timer.daemon = True
        _QUIET[task_id] = timer
    timer.start()


def _while_quiet(task_id: str) -> None:
    with _QUIET_LOCK:
        _QUIET.pop(task_id, None)
    schedule(task_id)


def _note_print(note: str) -> str:
    return hashlib.sha256(note.encode("utf-8")).hexdigest()[:16]


def catch_up() -> int:
    """At service start: send every page whose note changed since it was
    published, and return how many were sent. A save whose 20-second wait was
    cut short by stopping the service, or a page published before pages
    followed edits, is otherwise never brought up to date."""
    from backend.core import test_copy

    if not enabled() or test_copy.enabled():
        return 0
    stale = 0
    for task_id, _page_id, _studied, _changed in job_store.list_review_pages():
        job = job_store.get_job(task_id) or {}
        result = job.get("result") if isinstance(job.get("result"), dict) else {}
        page = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
        if page.get("note") != _note_print(str(result.get("summary_markdown") or "")):
            schedule(task_id)
            stale += 1
    return stale


def _may_have_page(result: dict[str, Any]) -> bool:
    """Which notes are allowed a page: one that has it, or one kept in Feishu.
    A note never exported stays off the site (decision 6.115)."""
    return bool(result.get("review_page") or result.get("review_page_draft") or result.get("lark_response"))


def _on_result_saved(task_id: str, before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
    from backend.core import test_copy

    old = str((before or {}).get("summary_markdown") or "")
    new = str((after or {}).get("summary_markdown") or "")
    if old == new or not _may_have_page(after or {}):
        return
    if not new.strip() and not ((after or {}).get("review_page") or (after or {}).get("review_page_draft")):
        # An emptied note with a page says so on the page (no doubts left);
        # without a page there is nothing to tell.
        return
    if not enabled() or test_copy.enabled():
        return
    note_changed(task_id)


job_store.add_result_listener(_on_result_saved)


def schedule_after_export(task_id: str, exported: bool) -> None:
    """Publish once the export is recorded, and only when it landed: the page's
    「去飞书改」 is that document, and a task that was never exported has no
    business being sent to the page either."""
    if exported:
        schedule(task_id)


def _record(task_id: str, **fields: Any) -> None:
    job = job_store.get_job(task_id)
    if not isinstance(job, dict):
        return
    latest = job.get("result") if isinstance(job.get("result"), dict) else {}
    job_store.save_result_changes(task_id, latest, {**latest, **fields})
