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

What the page is: `https://fluentflow-review.vercel.app/r/<id>?k=<key>` (the
site lives in its own repository, `fluentflow-review`). A note published once
keeps its address: publishing it again replaces that page's clips, so the note
being edited does not leave a page pointing at sentences it no longer carries.
The address is kept on the task (`review_page`), the way its Feishu document
is, and the editor shows it.

Nothing here may cost the note or its Feishu export: every failure is recorded
as `review_page_error` and tried again the next time the note is exported or
changed.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from backend.core import ffmpeg_cmd, job_store

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://fluentflow-review.vercel.app"
# How much of the recording each side of the doubtful stretch keeps.
PAD_SECONDS = 1.5
# One clip is short by nature; this keeps a mislocated row from pulling in a
# minute of the meeting.
MAX_CLIP_SECONDS = 40.0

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
_SRT_TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")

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


def _clean(part: str, keep_marker: bool) -> str:
    """What goes out is the note's sentence, not its markup and — for a plain
    「词（存疑）」 — not the doubt marker either (the page prints 「（存疑）」
    itself there). A bracket that explains the transcript's word is kept as the
    note wrote it, marker and all."""
    if not keep_marker:
        part = _MARKER_IN_PARENS.sub("", part)
        part = _MARKER_WITH_COMMA.sub("", part)
        part = _MARKER_ALONE.sub("", part)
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


def marks(note: str) -> list[tuple[str, str, str, bool]]:
    """Every doubt in the note, with the words of its sentence on each side,
    and whether the note wrote the doubt in its own bracket (`tagged`).

    The whole sentence is what he has to read to know what to listen for; a
    fixed window would start mid-word. A very long sentence keeps the words
    around the doubt, cut where no bracket or quote is left open.
    """
    text = note or ""
    found: list[tuple[str, str, str, bool]] = []
    for hit in re.finditer(DOUBT, text):
        picked = _doubt(text, hit.start())
        if picked is None:
            continue
        phrase, start, end, tagged = picked
        left = max(text.rfind(mark, 0, hit.start()) for mark in SENTENCE_END) + 1
        ends = [at for at in (text.find(mark, hit.end()) for mark in SENTENCE_END) if at != -1]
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


def _seconds(parts: Any) -> float:
    hour, minute, second, milli = (int(part) for part in parts)
    return hour * 3600 + minute * 60 + second + milli / 1000


def _srt_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8", errors="replace")):
        hit = _SRT_TIME.search(block)
        if not hit:
            continue
        words = [
            line for line in block.strip().split("\n")
            if line.strip() and not line.strip().isdigit() and "-->" not in line
        ]
        rows.append({
            "start": _seconds(hit.groups()[:4]),
            "end": _seconds(hit.groups()[4:]),
            "text": " ".join(words).strip(),
        })
    return rows


def _rows(task_id: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    """The transcript whose times are on the recording that is cut from."""
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    srt = artifacts.get("debreath_transcript_srt") or {}
    if artifacts.get("debreath_media") and srt.get("filename"):
        from backend.core.storage_paths import _artifact_storage_dir

        path = _artifact_storage_dir() / task_id / str(srt["filename"])
        if path.is_file():
            return _srt_rows(path)
    rows = []
    for segment in result.get("raw_segments") or []:
        try:
            rows.append({"start": float(segment["start"]), "end": float(segment["end"]), "text": str(segment.get("text") or "")})
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def _media(task_id: str, result: dict[str, Any]) -> Optional[Path]:
    """The recording to cut from: the cut one when there is one, else the
    playback audio, whose times are the transcript's own."""
    from backend.core.storage_paths import _artifact_storage_dir

    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    for name in ("debreath_media", "playback_audio"):
        found = artifacts.get(name) or {}
        if found.get("filename"):
            path = _artifact_storage_dir() / task_id / str(found["filename"])
            if path.is_file():
                return path
    return None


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


def locate(rows: list[dict[str, Any]], phrase: str, context: str) -> int | None:
    """The row that said this: the one carrying the word itself when the
    transcript has it, else the one sharing the rarest words with it.

    A word said several times is told apart by the words around it in the
    note, so a name mentioned once in passing is not taken for the place the
    note doubts."""
    wanted_word = phrase.lower().strip("「」『』\"'")
    hits = [at for at, row in enumerate(rows) if wanted_word and wanted_word in row["text"].lower()]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        around = _terms(context)
        best = max(hits, key=lambda at: len(around & _terms(rows[max(0, at - 1)]["text"] + rows[at]["text"])))
        return best
    index = [_terms(row["text"]) for row in rows]
    weight: dict[str, int] = {}
    for row in index:
        for term in row:
            weight[term] = weight.get(term, 0) + 1
    wanted = _terms(phrase)
    if len(phrase) < 4:
        wanted |= _terms(context)
    if not wanted:
        return None
    best, best_at = 0.0, None
    for at, row in enumerate(index):
        shared = wanted & row
        if not shared:
            continue
        score = sum(1.0 / math.log(2 + weight.get(term, 1)) for term in shared)
        if score > best:
            best, best_at = score, at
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


def items(task_id: str, result: dict[str, Any], workdir: Path) -> tuple[list[dict[str, Any]], str]:
    """One entry per doubtful word, each with its clip, ready to publish; and
    why there are none when the note has doubts but its recording cannot be
    read (an empty string when all is well).

    A place whose clip cannot be cut is still returned, with an empty `audio`:
    the page leaves it out, and the caller says why."""
    note = str(result.get("summary_markdown") or "")
    found = marks(note)
    if not found:
        return [], ""
    rows = _rows(task_id, result)
    media = _media(task_id, result)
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
        at = locate(rows, phrase, before + after)
        entry: dict[str, Any] = {"n": number, "phrase": phrase, "before": before, "after": after,
                                 "tagged": tagged, "said": "", "start": 0.0,
                                 "duration": 0.0, "audio": ""}
        if at is not None:
            first, last = max(0, at - 1), min(len(rows) - 1, at + 1)
            start = max(0.0, rows[first]["start"] - PAD_SECONDS)
            end = min(rows[last]["end"] + PAD_SECONDS, start + MAX_CLIP_SECONDS)
            said_first, said_last = _said_rows(rows, at)
            entry["start"] = rows[first]["start"]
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


def _publish(task_id: str, result: dict[str, Any], runner: Any = None) -> dict[str, Any] | None:
    if not enabled():
        return None
    note = str(result.get("summary_markdown") or "")
    doubts = len(marks(note))
    with tempfile.TemporaryDirectory() as folder:
        built, missing = items(task_id, result, Path(folder))
        known = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
        if missing:
            # Publishing nothing would wipe the page he already has; leave it
            # as it was and try again when the note is exported or changed.
            _record(task_id, review_page_error=f"存疑核对页这次没发：{missing}，已有页面保持原样。下次会再试。")
            return None
        ready = [entry for entry in built if entry.get("audio")]
        if doubts and not ready:
            # Every clip failed: the page would come out empty (or, worse,
            # clear a page that still has something to hear).
            _record(task_id, review_page_error=f"这篇有 {doubts} 处存疑，但一处片段也没切出来，这次没发。下次会再试。")
            return None
        if not ready and not known.get("id") and not doubts:
            _record(task_id, review_page_error="这篇没有可核对的存疑（笔记里没有标「存疑」的地方），没发核对页。")
            return None
        skipped = [entry["n"] for entry in built if not entry.get("audio")]
        notice = None
        if skipped:
            places = "、".join(f"第 {number} 处" for number in skipped)
            notice = f"存疑核对页已发，但{places}的片段没切出来，这次跳过了；下次会再试。"
        body: dict[str, Any] = {
            "title": _note_title(result),
            "source": str(result.get("filename") or ""),
            # What he edits after hearing it: the note's own copy in Feishu.
            "feishuUrl": str((result.get("lark_response") or {}).get("url") or ""),
            # The day he submitted the recording (the task's `created_at`);
            # this machine does not record the day the recording was made.
            "date": str((job_store.get_job(task_id) or {}).get("created_at") or ""),
            "items": ready,
        }
        if known.get("id") and known.get("key"):
            # The note dropped its last doubt: the page it already has says so
            # instead of keeping clips of sentences no longer in the note.
            body["id"], body["key"] = known["id"], known["key"]
        request = urllib.request.Request(
            f"{_base()}/api/publish",
            data=json.dumps(body).encode(),
            headers={"content-type": "application/json", "authorization": f"Bearer {_token()}"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=180) as answer:
            answered = json.loads(answer.read())
    page = {"url": answered["url"], "id": answered["id"], "key": answered["key"]}
    _record(task_id, review_page=page, review_page_error=notice)
    return page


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


def schedule(task_id: str, result: dict[str, Any] | None = None) -> None:
    """Publish without holding up the export that asked for it."""
    if not enabled():
        return
    _WORKER.submit(publish, task_id, result)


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
