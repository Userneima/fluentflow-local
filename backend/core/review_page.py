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
# 「（转录稿作「进化大学」，存疑）」 and 「（存疑，转录作高的code）」. All of them
# are found by where 「存疑」 itself stands; what it is about is the word just
# before it, or the quoted word beside it.
DOUBT = "存疑"
# A sentence runs to one of these; the page shows the whole of it, so the
# doubtful word is read in its own words rather than a cut-off window.
SENTENCE_END = "。！？；\n"
KEEP_AROUND = 80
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


def _doubt(text: str, at: int) -> tuple[str, int] | None:
    """The words a 「存疑」 is about, and where they start."""
    left = text[at - 1] if at else ""
    right = text[at + 2] if at + 2 < len(text) else ""
    if left in "「『\"'" and right in "」』\"'":
        return None  # the note explaining the convention, not a doubt
    opened = max(text.rfind("（", 0, at), text.rfind("(", 0, at))
    if opened != -1 and "）" not in text[opened:at] and ")" not in text[opened:at]:
        inner = text[opened + 1:at]
        quoted = _QUOTED.search(inner)
        if quoted:
            return quoted.group(1), opened + 1 + quoted.start(1)
        word = _WORD_BEFORE.search(inner.rstrip("，,、 \u3000"))
        if word:
            end = opened + 1 + len(inner.rstrip("，,、 \u3000"))
            return word.group(0), end - len(word.group(0))
        # 「中海」（存疑）: the word is inside the quotes, the bracket follows them.
        trimmed = text[:opened].rstrip("」』\"'")
        word = _WORD_BEFORE.search(trimmed)
        if word:
            return word.group(0), len(trimmed) - len(word.group(0))
        return None
    word = _WORD_BEFORE.search(text[:at])
    return (word.group(0), at - len(word.group(0))) if word else None


def marks(note: str) -> list[tuple[str, str, str]]:
    """Every doubt in the note, with the words of its sentence on each side.

    The whole sentence is what he has to read to know what to listen for; a
    fixed window would start mid-word. A very long sentence keeps the words
    around the doubt.
    """
    text = note or ""
    found: list[tuple[str, str, str]] = []
    for hit in re.finditer(DOUBT, text):
        picked = _doubt(text, hit.start())
        if picked is None:
            continue
        phrase, start = picked
        # Past the closing bracket: the page prints 「（存疑）」 itself.
        mark_end = hit.end() + 1 if text[hit.end():hit.end() + 1] in ("）", ")") else hit.end()
        left = max(text.rfind(mark, 0, start) for mark in SENTENCE_END) + 1
        ends = [at for at in (text.find(mark, mark_end) for mark in SENTENCE_END) if at != -1]
        right = min(ends) if ends else len(text)
        before, after = text[left:start], text[mark_end:right]
        if len(before) > KEEP_AROUND:
            before = "…" + before[-KEEP_AROUND:]
        if len(after) > KEEP_AROUND:
            after = after[:KEEP_AROUND] + "…"
        found.append((phrase, before.lstrip("。，；：、 \n"), after.rstrip()))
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


def items(task_id: str, result: dict[str, Any], workdir: Path) -> list[dict[str, Any]]:
    """One entry per doubtful word, each with its clip, ready to publish."""
    note = str(result.get("summary_markdown") or "")
    found = marks(note)
    rows = _rows(task_id, result)
    media = _media(task_id, result)
    if not found or not rows or media is None:
        return []
    transcript = "".join(row["text"] for row in rows)
    out: list[dict[str, Any]] = []
    for number, (phrase, before, after) in enumerate(found, 1):
        phrase = _refine(phrase, transcript)
        at = locate(rows, phrase, before + after)
        entry: dict[str, Any] = {"n": number, "phrase": phrase, "before": before, "after": after,
                                 "said": "", "start": 0.0,
                                 "duration": 0.0, "audio": ""}
        if at is not None:
            first, last = max(0, at - 1), min(len(rows) - 1, at + 1)
            start = max(0.0, rows[first]["start"] - PAD_SECONDS)
            end = min(rows[last]["end"] + PAD_SECONDS, start + MAX_CLIP_SECONDS)
            entry["start"] = rows[first]["start"]
            entry["duration"] = end - start
            entry["said"] = "".join(row["text"] for row in rows[first:last + 1])
            target = workdir / f"{number:02d}.mp3"
            if entry["duration"] > 0 and _clip(media, start, entry["duration"], target):
                entry["audio"] = base64.b64encode(target.read_bytes()).decode()
        out.append(entry)
    return out


# ── the page ────────────────────────────────────────────────────────────────


def _publish(task_id: str, result: dict[str, Any], runner: Any = None) -> dict[str, Any] | None:
    if not enabled():
        return None
    with tempfile.TemporaryDirectory() as folder:
        built = items(task_id, result, Path(folder))
        known = result.get("review_page") if isinstance(result.get("review_page"), dict) else {}
        if not built and not known.get("id"):
            _record(task_id, review_page_error="这篇没有可核对的录音或存疑（需要剪过的录音或播放音频）")
            return None
        body: dict[str, Any] = {
            "title": str(result.get("display_title") or result.get("raw_title") or "一篇笔记"),
            "source": str(result.get("filename") or ""),
            # What he edits after hearing it: the note's own copy in Feishu.
            "feishuUrl": str((result.get("lark_response") or {}).get("url") or ""),
            # The day the recording was made, not the day this page was sent.
            "date": str((job_store.get_job(task_id) or {}).get("created_at") or ""),
            "items": built,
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
    _record(task_id, review_page=page, review_page_error=None)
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


def _record(task_id: str, **fields: Any) -> None:
    job = job_store.get_job(task_id)
    if not isinstance(job, dict):
        return
    latest = job.get("result") if isinstance(job.get("result"), dict) else {}
    job_store.save_result_changes(task_id, latest, {**latest, **fields})
