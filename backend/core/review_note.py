"""The review note: a second note, reorganised by topic, written from the
follow-along note the user has corrected (decision 5.37).

The follow-along note keeps the speaker's order for reading beside the video.
The review note is for learning it again later: the main line first, each
point once, the user's own question boxes folded into the point they ask
about, the speaker's predictions marked for checking again, a term list,
self-test questions and what is still unclear. How it is written lives in
``backend/note_skills/fluentflow-review-note/SKILL.md``.

The base is the follow-along md on disk, not the note FluentFlow holds: the
user corrects it in Obsidian, and a folder moved elsewhere (decision 6.34) is
never synced back. The transcript is for checking facts and adding what the
base left out.

The body carries no sources (owner, 2026-11-06, decision 5.55): he asks the
agent where a point came from instead of reading 〔S12 1:05:20〕 links. Review
notes written before that still carry links back to the follow-along note's
chapters; revising one turns them into short ids for the model and back
(``collapse_sources``, ``expand_sources``) and keeps or drops them as the
model's answer does, without a warning either way.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from backend.core import correction_notes, job_store, model_usage, note_section_times, note_spacing, note_versions, task_steps
from backend.core.result_schema import canonical_display_segments

logger = logging.getLogger(__name__)

Chat = Callable[[str, str], str]
RESULT_KEY = "review_note"
# The answer is long (a third to a half of the base note); a key's default
# answer length would cut it off partway.
ANSWER_MAX_TOKENS = 64_000
# Headings the note must end with; one missing means the answer was cut off.
REQUIRED_HEADINGS = ("## 主线", "## 术语表", "## 自测题", "## 还没弄清的", "## 出处信息")

SKILL_PATH = Path(__file__).resolve().parent.parent / "note_skills" / "fluentflow-review-note" / "SKILL.md"
REVIEW_SUFFIX = "_复习笔记"
NOTE_SUFFIX = "_笔记"

# ``<名>_笔记.md``, ``<名>_笔记 (2).md``: the follow-along note as the output
# folder names it (a later task on a recording that sits in its own folder
# carries `` (2)``, `` (3)``...), and the review note beside it.
_NOTE_NAME = re.compile(r"^(?P<stem>.+)_笔记(?P<suffix>(?: \(\d+\))?)$")
_REVIEW_NAME = re.compile(r"^(?P<stem>.+)_复习笔记(?P<suffix>(?: \(\d+\))?)$")
# Characters Obsidian cannot follow in a link's file or heading part.
_LINK_UNSAFE = re.compile(r"[\[\]|#^]")
_H2_NUMBER = re.compile(r"^([一二三四五六七八九十百零]+)、")
_H3_NUMBER = re.compile(r"^(（[一二三四五六七八九十]+）)")
_SRT_TIME = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{3})")


def skill_text() -> str:
    return SKILL_PATH.read_text(encoding="utf-8")


def review_path_for(note_path: Path) -> Path:
    """``<名>_笔记 (2).md`` → ``<名>_复习笔记 (2).md``, in the same folder,
    named the way the output folder names a task's files."""
    found = _NOTE_NAME.match(note_path.stem)
    if found:
        return note_path.with_name(f"{found['stem']}{REVIEW_SUFFIX}{found['suffix']}.md")
    return note_path.with_name(f"{note_path.stem}{REVIEW_SUFFIX}.md")


def base_paths_for(review_path: Path) -> list[Path]:
    """The follow-along notes a review note may have been written from, the
    output folder's name first."""
    found = _REVIEW_NAME.match(review_path.stem)
    if not found:
        return []
    return [review_path.with_name(f"{found['stem']}{NOTE_SUFFIX}{found['suffix']}.md"),
            review_path.with_name(f"{found['stem']}{found['suffix']}.md")]


def base_version(note_path: Path, text: str) -> dict[str, Any]:
    """Which follow-along note the review note was written from."""
    stat = note_path.stat()
    return {
        "path": str(note_path),
        "modified_at": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def _chapter_label(h2: str, h3: str | None) -> str:
    match = _H2_NUMBER.match(h2)
    label = f"第{match.group(1)}章" if match else h2
    if h3:
        sub = _H3_NUMBER.match(h3)
        label += sub.group(1) if sub else f"·{h3}"
    return label


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def section_table(note_markdown: str, note_stem: str, time_rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Every chapter and sub-chapter of the base note, for revising a review
    note written when sources were still written: an id (``〔S12 1:05:20〕``),
    the Obsidian link it stands for, a label (第五章,
    第五章（二）) and its time span. The model never copies the link itself:
    the note's file name is long and a hundred copies of it cost output and
    invite typos.

    A sub-chapter is linked through its chapter (``#章#节``) so that two
    chapters each with a 「（一）主线」 do not land on the same heading."""
    sections = note_section_times.note_sections(note_markdown)
    matched = note_section_times.match_rows(list(time_rows or []), sections)
    table: list[dict[str, Any]] = []
    current_h2 = ""
    for number, section in enumerate(sections, start=1):
        heading = section["heading"]
        if section["level"] == 2:
            current_h2 = heading
            target, label = heading, _chapter_label(heading, None)
        else:
            target = f"{current_h2}#{heading}" if current_h2 else heading
            label = _chapter_label(current_h2, heading) if current_h2 else heading
        row = matched.get(section["index"]) or {}
        primary = row.get("primary") if isinstance(row.get("primary"), list) else None
        # A heading Obsidian cannot follow gets the words and the time, never
        # a link that opens nothing.
        parts = [note_stem, heading] + ([current_h2] if section["level"] == 3 and current_h2 else [])
        linkable = not any(_LINK_UNSAFE.search(part) for part in parts)
        table.append({
            "id": f"S{number}",
            "level": section["level"],
            "heading": heading,
            "label": label,
            "link": f"[[{note_stem}#{target}|{label}]]" if linkable else None,
            "start": float(primary[0]) if primary else None,
            "end": float(primary[1]) if primary else None,
            "others": [list(span) for span in (row.get("others") or []) if isinstance(span, list)],
        })
    return table


def srt_segments(path: Path) -> list[dict[str, Any]]:
    """Segments from an srt file: the transcript beside a moved folder, when
    the task cannot be found."""
    segments: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8", errors="replace")):
        lines = [line.strip() for line in block.strip().splitlines()]
        for index, line in enumerate(lines):
            match = _SRT_TIME.search(line)
            if match:
                g = [int(x) for x in match.groups()]
                start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
                end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
                text = " ".join(lines[index + 1:]).strip()
                if text:
                    segments.append({"start": start, "end": end, "text": text})
                break
    return segments


def build_prompt(
    *,
    note_markdown: str,
    note_name: str,
    transcript: list[tuple[float, str]],
    version: dict[str, Any],
    playback_name: str,
    glossary: str = "",
) -> tuple[str, str]:
    """The system prompt (the writing rules and the series' word list) and the
    material."""
    lines = "\n".join(f"[{_clock(start)}] {text}" for start, text in transcript)
    material = (
        f"# 材料一：底稿（随看笔记 {note_name}，修改于 {version['modified_at']}）\n\n"
        f"{note_markdown.strip()}\n\n"
        f"# 材料二：转录稿（剪后视频 {playback_name} 上的时间，每行约 15 秒）\n\n{lines}\n\n"
        f"底稿约 {len(note_markdown)} 字。复习笔记不设字数上限：底稿里的实质内容全部保留，"
        "只删寒暄、闲聊、导航和重复。"
        "按写法写这条录像的复习笔记，只输出笔记本身。"
    )
    return skill_text() + correction_notes.as_section(glossary), material


# 〔S12〕, 〔S12 1:05:20〕, and the forms a model slips into: 〔S12，1:05:20〕,
# 〔S12 1:05:20–1:06:00〕 (the start is kept).
_TIME = r"\d{1,2}:\d{2}(?::\d{2})?"
_CITE = re.compile(rf"〔\s*(S\d+)\s*(?:[，,、\s]\s*({_TIME})(?:\s*[–—\-~～至]\s*{_TIME})?)?\s*〕")
_LEFTOVER_CITE = re.compile(r"〔\s*S\d+[^〕]*〕")
def expand_sources(text: str, table: list[dict[str, Any]]) -> str:
    """``〔S12 1:05:20〕`` → the chapter's Obsidian link and the time; without a
    time, the chapter's start; a chapter Obsidian cannot link to gets its
    label and the time. An id the table does not have, or a citation that
    cannot be read, is dropped: no invented source is written as if it were
    real, and sources are no longer asked for."""
    by_id = {row["id"]: row for row in table}

    def swap(match: re.Match[str]) -> str:
        row = by_id.get(match.group(1))
        if row is None:
            return ""
        moment = match.group(2) or _clock(row["start"])
        # Right after another link (「在 [[#知识点]]〔S9〕」) the two would run together.
        lead = "，" if match.start() > 0 and text[match.start() - 1] in "]〕" else ""
        return f"{lead}{row['link'] or row['label']} {moment}".rstrip()

    return _LEFTOVER_CITE.sub("", _CITE.sub(swap, text))


_LINK = re.compile(rf"(?P<lead>(?<=\])，)?(?P<link>\[\[[^\]]+\]\])(?: (?P<time>{_TIME}))?")


def collapse_sources(text: str, table: list[dict[str, Any]]) -> tuple[str, dict[str, str]]:
    """The reverse of ``expand_sources``, so a model revising the note handles
    short ids instead of long file names: each source becomes
    ``〔S12 1:05:20〕`` again, and ``expand_sources`` gives back the same text.

    A link that is not one of today's sources (the follow-along note's
    heading was renamed since) is swapped for ``〔L1〕`` and returned, to be
    put back untouched after the model has answered. Links inside the note
    (``[[#…]]``) stay as they are."""
    by_link = {row["link"]: row["id"] for row in table if row["link"]}
    kept: dict[str, str] = {}

    def swap(match: re.Match[str]) -> str:
        link, moment = match.group("link"), match.group("time")
        found = by_link.get(link)
        if found is not None:
            return f"〔{found}{' ' + moment if moment else ''}〕"
        if link.startswith("[[#"):
            return match.group(0)
        key = f"〔L{len(kept) + 1}〕"
        kept[key] = link + (f" {moment}" if moment else "")
        return (match.group("lead") or "") + key

    collapsed = _LINK.sub(swap, text)
    labels = [row["label"] for row in table]
    plain = {row["label"]: row["id"] for row in table if not row["link"] and labels.count(row["label"]) == 1}
    if plain:
        pattern = re.compile(
            rf"(?P<lead>(?<=\])，)?(?P<label>{'|'.join(map(re.escape, sorted(plain, key=len, reverse=True)))}) (?P<time>{_TIME})"
        )
        collapsed = pattern.sub(lambda m: f"〔{plain[m.group('label')]} {m.group('time')}〕", collapsed)
    return collapsed, kept


class ReviewNoteError(RuntimeError):
    """A reason the review note was not written, in words for the user.
    ``code`` is ``already_running`` when another run on the same note is under
    way, else ``review_note_failed``."""

    def __init__(self, message: str, code: str = "review_note_failed") -> None:
        super().__init__(message)
        self.code = code


_running: set[str] = set()
_running_lock = threading.Lock()


def _job_note_path(job: dict[str, Any]) -> Path | None:
    record = (job.get("result") or {}).get("output_folder")
    path = str((record or {}).get("md_path") or "") if isinstance(record, dict) else ""
    return Path(path) if path and Path(path).is_file() else None


def _real_md(raw: str | Path) -> Path:
    """The file a path really points at, which must be an md in the user's
    home: an agent names a path, and the note's whole text goes to the
    model and a file is written beside it."""
    try:
        path = Path(raw).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ReviewNoteError(f"找不到这个文件：{raw}") from exc
    if not path.is_file() or path.suffix.lower() != ".md":
        raise ReviewNoteError(f"不是一份 md 文件：{path}")
    if not path.is_relative_to(Path.home().resolve()):
        raise ReviewNoteError(f"只能用你用户目录里的笔记：{path}")
    return path


def _checked_base(raw: str | Path) -> Path:
    """A follow-along note: named the way the output folder names one, or in
    a folder FluentFlow made (it holds ``.fluentflow-task``)."""
    from backend.core.output_folder import MARKER_NAME

    path = _real_md(raw)
    if _REVIEW_NAME.match(path.stem):
        raise ReviewNoteError("这是一份复习笔记，底稿要用旁边的随看笔记（文件名以「_笔记.md」结尾的那份）。")
    if not _NOTE_NAME.match(path.stem) and not (path.parent / MARKER_NAME).is_file():
        raise ReviewNoteError(f"这不像 FluentFlow 的随看笔记（文件名以「_笔记.md」结尾，或在 FluentFlow 建的文件夹里）：{path}")
    return path


def _task_beside(note_path: Path) -> dict[str, Any] | None:
    """The task this note belongs to, from the folder's ``.fluentflow-task``
    marker (it survives a move). Each line names a task and the suffix its
    file names carry, so the second task on a recording that sits in its own
    folder (``课_笔记 (2).md``) is never taken for the first. A note whose
    name says nothing is matched only in a folder with a single task."""
    from backend.core.output_folder import _owners

    owners = _owners(note_path.parent)
    named = _NOTE_NAME.match(note_path.stem)
    if named:
        candidates = [task for task, suffix in owners if suffix == named["suffix"]]
    else:
        candidates = [task for task, _suffix in owners] if len(owners) == 1 else []
    for task_id in candidates:
        job = job_store.get_job(task_id)
        if job:
            return job
    return None


def locate(task_id: str | None = None, note_path: str | None = None) -> tuple[Path, dict[str, Any] | None]:
    """The follow-along md to write from and its task, if one is known.

    ``note_path`` is how an agent points at a folder the user moved, which
    FluentFlow no longer finds (decision 6.34). Given with a task, the two
    must be the same note."""
    job = job_store.get_job(task_id) if task_id else None
    if task_id and not job:
        raise ReviewNoteError("找不到这条任务。")
    if note_path:
        path = _checked_base(note_path)
        beside = _task_beside(path)
        if job is None:
            return path, beside
        known = _job_note_path(job)
        if (beside or {}).get("task_id") == task_id or (known is not None and known.resolve() == path):
            return path, job
        raise ReviewNoteError("给的任务编号和底稿对不上：这份随看笔记不是这条任务的。只传其中一个，或核对一下。")
    if not job:
        raise ReviewNoteError("要给出任务编号，或底稿 md 的路径。")
    path = _job_note_path(job)
    if path is None:
        raise ReviewNoteError(
            "找不到这条任务产出文件夹里的随看笔记（文件夹可能被挪走了）。"
            "把随看笔记 md 现在的路径作为 note_path 传进来即可。"
        )
    return _checked_base(path), job


def _segments(job: dict[str, Any] | None, note_path: Path) -> list[dict[str, Any]]:
    if job:
        segments = canonical_display_segments(job.get("result") or {})
        if segments:
            return segments
    folder = note_path.parent / "过程文件"
    for srt in sorted(folder.glob("*.srt")) if folder.is_dir() else []:
        segments = srt_segments(srt)
        if segments:
            return segments
    return []


def _playback_name(note_path: Path) -> str:
    cut = sorted(note_path.parent.glob("*_去气口.*"))
    return cut[0].name if cut else "剪后视频"


class _Ask:
    """The model call, and which channel really answered it: the
    subscription's name was recorded even after the key wrote the note."""

    def __init__(self, chat: Chat, name: str, fallback_name: str | None) -> None:
        self.chat, self.name, self.fallback_name = chat, name, fallback_name

    def __call__(self, system: str, user: str) -> str:
        return self.chat(system, user)

    @property
    def channel(self) -> str:
        fell_back = getattr(self.chat, "fell_back", None)
        if self.fallback_name and fell_back is not None and fell_back.is_set():
            return self.fallback_name
        return self.name


def default_chat() -> tuple[Chat, str] | None:
    """The Claude subscription when this machine opted into it, the user's
    key taking over when it fails at run time (decisions 4.12, 4.14); else
    Claude through the user's Anthropic key; else the text model."""
    from backend.core import ai_summarizer, claude_text
    from backend.core.local_config import resolve_secret
    from backend.core.local_entry_guards import local_ai_kwargs

    settings = local_ai_kwargs()
    anthropic = claude_text.claude_chat(resolve_secret(None, "anthropic_api_key"), max_tokens=ANSWER_MAX_TOKENS)
    keyed = ai_summarizer.text_model_chat(**settings)
    text_name = f"text_model:{ai_summarizer.text_model_name(**settings)}"
    if anthropic and anthropic[1] != claude_text.CHANNEL_SUBSCRIPTION:
        fallback, fallback_name = anthropic[0], anthropic[1]
    else:
        fallback, fallback_name = keyed, (text_name if keyed else None)
    subscribed = claude_text.subscription_first(fallback)
    if subscribed is not None:
        return _Ask(subscribed[0], subscribed[1], fallback_name), subscribed[1]
    if anthropic is not None:
        return anthropic
    if keyed is not None:
        return keyed, text_name
    return None


def _usage_scope(job: dict[str, Any] | None) -> Any:
    """The review note's model call, recorded as part of the task's note
    (``model_usage``); a note with no task beside it belongs to none."""
    return model_usage.scope(str((job or {}).get("task_id") or "") or None, task_steps.NOTE, "复习笔记")


def _answered_by(ask: Chat, channel: str) -> str:
    return ask.channel if isinstance(ask, _Ask) else channel


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```\s*$", "", text)
    return text.strip()


def _with_base_line(text: str, version: dict[str, Any]) -> str:
    """The base version as FluentFlow read it, under 出处信息: the model's own
    copy of it is not trusted to be exact."""
    line = f"- 底稿版本：{Path(version['path']).name}，修改于 {version['modified_at']}，内容指纹 {version['sha256'][:12]}"
    return text.rstrip() + "\n" + line + "\n"


def _keep_previous(target: Path, label: str = "重新生成前") -> None:
    """Copy the review note about to be replaced into 「过程文件/历史版本」,
    made when the folder has none: an earlier version is never just lost.
    ``label`` ends the copy's name: what was about to replace it."""
    if not target.is_file():
        return
    history = target.parent / "过程文件" / "历史版本"
    history.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    copy = history / f"{target.stem}_{stamp}_{label}.md"
    count = 2
    while copy.exists():  # two changes in one second: the first copy stays
        copy = history / f"{target.stem}_{stamp}_{label} ({count}).md"
        count += 1
    shutil.copy2(target, copy)


def _write_in_place(target: Path, text: str, *, label: str = "重新生成前", unchanged_from: str | None = None) -> None:
    """Keep the old one, then the whole new text in a file beside it, then
    swapped in: a failure partway leaves the old note as it was. With
    ``unchanged_from``, the note on disk is read once more just before the
    swap and nothing is swapped in when it no longer says that (an Obsidian
    save landed meanwhile): refused as ``stale``."""
    try:
        _keep_previous(target, label)
        handle, temporary = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".md", dir=target.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(text)
            if unchanged_from is not None and target.read_text(encoding="utf-8") != unchanged_from:
                raise ReviewNoteError(REPLACE_STALE, code="stale")
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ReviewNoteError(f"复习笔记没能写进文件夹（{exc}），原来的那份没动。") from exc


def _running_key(path: Path) -> str:
    return str(path.resolve())


def _refuse_on_test_copy(job: dict[str, Any] | None) -> None:
    from backend.core import test_copy

    if not test_copy.writable((job or {}).get("task_id")):
        raise ReviewNoteError(test_copy.READ_ONLY, code="test_copy")


def generate(task_id: str | None = None, note_path: str | None = None, *, chat: tuple[Chat, str] | None = None) -> dict[str, Any]:
    """Write ``<名>_复习笔记.md`` and its PDF beside the follow-along note.

    Raises ``ReviewNoteError`` with the reason when nothing was written; the
    task itself is never touched beyond the record of this run."""
    path, job = locate(task_id, note_path)
    _refuse_on_test_copy(job)
    key = _running_key(path)
    with _running_lock:
        if key in _running:
            raise ReviewNoteError("这份笔记的复习笔记已经在生成了。", code="already_running")
        _running.add(key)
    try:
        return _generate(path, job, chat)
    finally:
        with _running_lock:
            _running.discard(key)


def _write_inputs(path: Path, job: dict[str, Any] | None) -> dict[str, Any]:
    """What writing the review note reads: the same for FluentFlow's model and
    for an agent (``agent_material``), so both write from one material."""
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ReviewNoteError("底稿是空的。")
    version = base_version(path, text)
    transcript = note_section_times.transcript_lines(_segments(job, path))
    system, user = build_prompt(
        note_markdown=text, note_name=path.name, transcript=transcript,
        version=version, playback_name=_playback_name(path), glossary=correction_notes.for_path(path),
    )
    return {"version": version, "system": system, "user": user}


def _model(chat: tuple[Chat, str] | None) -> tuple[Chat, str]:
    found = chat if chat is not None else default_chat()
    if found is None:
        raise ReviewNoteError("这台电脑上没有能写复习笔记的模型：没登录 Claude 订阅，也没有配置 Key。")
    return found


def _asked(ask: Chat, job: dict[str, Any] | None, system: str, user: str) -> str:
    try:
        with _usage_scope(job):
            return _strip_fence(ask(system, user))
    except Exception as exc:  # noqa: BLE001 - the reason goes back to the agent
        raise ReviewNoteError(f"模型调用失败：{exc}") from exc


def _check_complete(answer: str) -> None:
    missing = [heading for heading in REQUIRED_HEADINGS if heading not in answer]
    if missing:
        raise ReviewNoteError(f"写出的复习笔记不完整（缺「{'」「'.join(h[3:] for h in missing)}」），没有写入，可以再试一次。")


def _generate(path: Path, job: dict[str, Any] | None, chat: tuple[Chat, str] | None) -> dict[str, Any]:
    inputs = _write_inputs(path, job)
    ask, channel = _model(chat)
    started = datetime.now()
    answer = _asked(ask, job, inputs["system"], inputs["user"])
    return _finish_write(path, job, inputs, answer, _answered_by(ask, channel), started)


def _finish_write(
    path: Path, job: dict[str, Any] | None, inputs: dict[str, Any], answer: str, written_by: str, started: datetime,
) -> dict[str, Any]:
    _check_complete(answer)
    version = inputs["version"]
    # The rules ask for no sources; one written anyway out of habit names a
    # chapter table the model was never given, so it is dropped.
    note = note_spacing.tidy(_with_base_line(_LEFTOVER_CITE.sub("", answer), version))
    target = review_path_for(path)
    _write_in_place(target, note)
    pdf = _pdf(note, target)
    record = {
        "path": str(target),
        "review_version": review_version(note),
        "pdf_path": pdf.get("pdf_path"),
        "pdf_error": pdf.get("error"),
        "base": version,
        "written_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "written_by": written_by,
        "seconds": round((datetime.now() - started).total_seconds(), 1),
    }
    if job:
        record["record_error"] = _record(str(job.get("task_id") or ""), record)
        _to_feishu(job)
    return {"task_id": (job or {}).get("task_id"), **record}


_BASE_LINE = re.compile(r"(?m)^- 底稿版本：.*\n?")

REVISE_RULES = (
    "\n\n## 这次是修改一份已经写好的复习笔记\n\n"
    "用户读过下面这份复习笔记，提了意见。只按意见改；意见没提到的内容"
    "（知识点的正文、「我的笔记」框、判断框、术语表、自测题、还没弄清的）原样保留，"
    "只在结构变了需要跟着改时才改（比如三级标题的编号和顺序变了，自测题、知识地图和"
    "「还没弄清的」里链到它的地方逐字跟着改）。"
    "早先写的笔记里可能还有〔S12 1:05:20〕〔L1〕这样的出处记号（现在的写法不再写出处）："
    "意见没说要去掉，就照原样留在原处；要去掉就连同前面的「出处」字样整个删掉。不新加出处。"
    "只输出改好的整篇笔记，不加说明。"
)


def revise(
    note_path: str | None, instruction: str, *, task_id: str | None = None, chat: tuple[Chat, str] | None = None,
) -> dict[str, Any]:
    """Change an existing review note as the user asked, without writing it
    again from the base (decision 8.8: a structural or wording change rewrites
    only what it touches). ``note_path`` is the review note or the
    follow-along note beside it; or give the task."""
    base, review, job = _locate_revision(note_path, instruction, task_id)
    key = _running_key(base)
    with _running_lock:
        if key in _running:
            raise ReviewNoteError("这份笔记的复习笔记已经在生成了。", code="already_running")
        _running.add(key)
    try:
        return _revise(base, review, job, instruction, chat)
    finally:
        with _running_lock:
            _running.discard(key)


def _locate_revision(
    note_path: str | None, instruction: str, task_id: str | None,
) -> tuple[Path, Path, dict[str, Any] | None]:
    """The follow-along note, the review note to change, and their task.
    ``note_path`` is the review note or the follow-along note beside it."""
    if not instruction.strip():
        raise ReviewNoteError("要说明这次按什么意见改。")
    return _locate_review(note_path, task_id)


def _locate_review(note_path: str | None, task_id: str | None) -> tuple[Path, Path, dict[str, Any] | None]:
    """The follow-along note, the existing review note beside it, and their
    task. ``note_path`` is the review note or the follow-along note."""
    if note_path and _REVIEW_NAME.match(Path(note_path).stem):
        review = _real_md(note_path)
        bases = [candidate for candidate in base_paths_for(review) if candidate.is_file()]
        if not bases:
            raise ReviewNoteError(f"找不到它旁边的随看笔记：{base_paths_for(review)[0]}")
        base, job = locate(task_id, str(bases[0]))
        if review_path_for(base) != review:
            raise ReviewNoteError(f"这份复习笔记和旁边的随看笔记对不上名字：{review.name}")
    else:
        base, job = locate(task_id, note_path)
        review = review_path_for(base)
    _refuse_on_test_copy(job)
    if not review.is_file():
        raise ReviewNoteError(f"还没有复习笔记：{review}")
    return base, review, job


def _revise_inputs(base: Path, review: Path, job: dict[str, Any] | None, instruction: str) -> dict[str, Any]:
    rows = ((job or {}).get("result") or {}).get(note_section_times.RESULT_KEY) or {}
    table = section_table(base.read_text(encoding="utf-8"), base.stem, rows.get("sections") if isinstance(rows, dict) else None)
    current = review.read_text(encoding="utf-8")
    base_line = next(iter(_BASE_LINE.findall(current)), "")
    draft, kept = collapse_sources(_BASE_LINE.sub("", current), table)
    user = f"# 用户的意见\n\n{instruction.strip()}\n\n# 现在的复习笔记\n\n{draft.strip()}\n"
    return {"table": table, "base_line": base_line, "kept": kept, "system": skill_text() + REVISE_RULES, "user": user}


def _revise(
    base: Path, review: Path, job: dict[str, Any] | None, instruction: str, chat: tuple[Chat, str] | None,
) -> dict[str, Any]:
    inputs = _revise_inputs(base, review, job, instruction)
    ask, channel = _model(chat)
    started = datetime.now()
    answer = _asked(ask, job, inputs["system"], inputs["user"])
    return _finish_revise(review, job, instruction, inputs, answer, _answered_by(ask, channel), started)


def _finish_revise(
    review: Path, job: dict[str, Any] | None, instruction: str, inputs: dict[str, Any], answer: str,
    revised_by: str, started: datetime,
) -> dict[str, Any]:
    _check_complete(answer)
    table, kept, base_line = inputs["table"], inputs["kept"], inputs["base_line"]
    note = expand_sources(answer, table)
    for key, original in kept.items():
        note = note.replace(key, original)
    note = note.rstrip() + "\n" + (base_line if base_line.endswith("\n") or not base_line else base_line + "\n")
    note = note_spacing.tidy(note)
    _write_in_place(review, note)
    pdf = _pdf(note, review)
    record = {
        "path": str(review),
        "review_version": review_version(note),
        "pdf_path": pdf.get("pdf_path"),
        "pdf_error": pdf.get("error"),
        "revised_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "revised_by": revised_by,
        "instruction": instruction.strip(),
        "seconds": round((datetime.now() - started).total_seconds(), 1),
    }
    if job:
        before = (job.get("result") or {}).get(RESULT_KEY) or {}
        record["record_error"] = _record(str(job.get("task_id") or ""), {**before, "last_revision": record})
        _to_feishu(job)
    return {"task_id": (job or {}).get("task_id"), **record}


# The current agent writes it from the same material (decision 6.48: the
# agent at hand does the writing by default). Codex shows about 10,000 tokens
# of one tool result and Chinese runs about 0.8 tokens a character, so the
# material comes in parts that fit; the rules are at the start of part 1.
AGENT_PART_CHARS = 9_000
AGENT_PREFIX = "agent"


def _material_version(inputs: dict[str, Any]) -> str:
    return hashlib.sha256(f"{inputs['system']}\0{inputs['user']}".encode("utf-8")).hexdigest()[:16]


def _agent_target(
    task_id: str | None, note_path: str | None, instruction: str | None,
) -> tuple[Path, Path, dict[str, Any] | None, dict[str, Any]]:
    """The follow-along note, where the review note goes, the task, and what
    writing (no ``instruction``) or revising it reads."""
    if instruction is None:
        base, job = locate(task_id, note_path)
        _refuse_on_test_copy(job)
        return base, review_path_for(base), job, _write_inputs(base, job)
    base, review, job = _locate_revision(note_path, instruction, task_id)
    return base, review, job, _revise_inputs(base, review, job, instruction)


def agent_material(
    task_id: str | None = None, note_path: str | None = None, instruction: str | None = None, part: int = 1,
) -> dict[str, Any]:
    """One part of what FluentFlow's model would read: the writing rules and
    the material, for the agent to write (or, with ``instruction``, revise)
    the review note itself and hand it back with ``save_from_agent``."""
    base, review, job, inputs = _agent_target(task_id, note_path, instruction)
    whole = f"# 写法\n\n{inputs['system'].strip()}\n\n{inputs['user'].strip()}\n"
    parts = [whole[i:i + AGENT_PART_CHARS] for i in range(0, len(whole), AGENT_PART_CHARS)] or [""]
    if not 1 <= int(part) <= len(parts):
        raise ReviewNoteError(f"没有第 {part} 部分，材料一共 {len(parts)} 部分。", code="bad_part")
    return {
        "task_id": (job or {}).get("task_id"),
        "note_path": str(base),
        "review_path": str(review),
        "material_version": _material_version(inputs),
        "part": int(part),
        "total_parts": len(parts),
        "text": parts[int(part) - 1],
    }


def save_from_agent(
    answer: str, material_version: str, *, task_id: str | None = None, note_path: str | None = None,
    instruction: str | None = None, model: str = "",
) -> dict[str, Any]:
    """Write the review note the agent wrote from ``agent_material``, through
    the same checks and steps as one FluentFlow's model wrote. Refused with
    code ``stale`` when the follow-along note or the review note changed since
    the material was read: the answer would undo what the user changed."""
    base, review, job, _ = _agent_target(task_id, note_path, instruction)
    key = _running_key(base)
    with _running_lock:
        if key in _running:
            raise ReviewNoteError("这份笔记的复习笔记已经在生成了。", code="already_running")
        _running.add(key)
    try:
        # Read again under the lock: what is checked is what gets written over.
        inputs = (_write_inputs(base, job) if instruction is None
                  else _revise_inputs(base, review, job, instruction))
        if _material_version(inputs) != str(material_version or "").strip():
            raise ReviewNoteError(
                "取材料之后，随看笔记或复习笔记又被改过（或材料版本没填对），没有写入。"
                "重新取一次材料，按新材料写好再交。", code="stale",
            )
        by = f"{AGENT_PREFIX}:{model.strip()}" if model.strip() else AGENT_PREFIX
        text = _strip_fence(answer or "")
        if instruction is None:
            return _finish_write(base, job, inputs, text, by, datetime.now())
        return _finish_revise(review, job, instruction, inputs, text, by, datetime.now())
    finally:
        with _running_lock:
            _running.discard(key)


def review_version(text: str) -> str:
    """The review note's version: the fingerprint of the md as it is on disk.
    The md is the review note (there is no copy in the task), so an edit made
    in Obsidian is a new version the moment it is saved."""
    return note_versions.note_hash(text)


REPLACE_STALE = ("复习笔记在你读到之后又被改过（Obsidian 或别的 agent），这次替换没有执行，复习笔记没有改动。"
                 "重新读一遍复习笔记 md，确认原文还在，再替换（base_version 用这次回答里的 review_version，或不传）。")


def replace_text(
    old_text: Any = None, new_text: Any = None, *, task_id: str | None = None, note_path: str | None = None,
    replacements: Any = None, base_version: Any = None, reason: Any = None,
) -> dict[str, Any]:
    """Change passages of the review note by their exact text, with no model
    and no rewrite: each ``old_text`` must occur in the md exactly once, and
    when any pair does not fit nothing changes (``note_replace``).

    Requirement (owner, 2026-11-06): deleting one kind of content from a
    14,000-character review note meant handing the whole note back through
    ``revise_review_note``, and an agent went round the tools instead.

    What the user changed is never written over: the md is read under the
    note's lock and only the named passages change in it, so an edit made
    elsewhere stays; an edit of a named passage leaves its old text missing,
    which refuses the call; ``base_version`` (a ``review_version`` an answer
    gave) refuses it when the md changed at all since; and the md is read
    once more just before the new one is swapped in. The previous md goes to
    「过程文件/历史版本」 and the PDF is printed again, as a revision does."""
    from backend.core import note_replace

    try:
        wanted = note_replace.pairs(old_text, new_text, replacements)
    except note_replace.ReplaceError as exc:
        raise ReviewNoteError(str(exc), code=exc.code) from exc
    base, review, job = _locate_review(note_path, task_id)
    key = _running_key(base)
    with _running_lock:
        if key in _running:
            raise ReviewNoteError("这份笔记的复习笔记正在生成或修改，等它写完再替换。", code="already_running")
        _running.add(key)
    try:
        current = review.read_text(encoding="utf-8")
        if isinstance(base_version, str) and base_version.strip() and base_version.strip() != review_version(current):
            raise ReviewNoteError(REPLACE_STALE, code="stale")
        try:
            note = note_replace.apply(current, wanted)
        except note_replace.ReplaceError as exc:
            raise ReviewNoteError(str(exc), code=exc.code) from exc
        if note != current:
            note = note_spacing.tidy(note)
        if note == current:
            return {"task_id": (job or {}).get("task_id"), "path": str(review), "replaced": False,
                    "message": "new_text 和 old_text 相同，复习笔记没有改动。", "review_version": review_version(current)}
        if not note.strip():
            raise ReviewNoteError("替换后复习笔记成了空的，没有执行。", code="empty")
        _write_in_place(review, note, label="agent改字前", unchanged_from=current)
        pdf = _pdf(note, review)
        why = str(reason).strip() if isinstance(reason, str) and reason.strip() else None
        record = {
            "path": str(review),
            "review_version": review_version(note),
            "pdf_path": pdf.get("pdf_path"),
            "pdf_error": pdf.get("error"),
            "edited_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "edited_by": "agent_edit",
            "replacements": len(wanted),
            **({"reason": why} if why else {}),
        }
        if job:
            before = (job.get("result") or {}).get(RESULT_KEY) or {}
            record["record_error"] = _record(str(job.get("task_id") or ""), {**before, "last_edit": record})
            _to_feishu(job)
        return {"task_id": (job or {}).get("task_id"), "replaced": True, "chars": len(note), **record}
    finally:
        with _running_lock:
            _running.discard(key)


def _pdf(note: str, target: Path) -> dict[str, Any]:
    from backend.core import note_pdf

    title = next((line.lstrip("#").strip() for line in note.splitlines() if line.startswith("# ")), target.stem)
    stale = "旁边那份 PDF 还是上一版。" if target.with_suffix(".pdf").is_file() else ""
    try:
        made = note_pdf.markdown_to_pdf(note, title, target.parent, target.stem, keep_html_without_browser=False)
    except Exception as exc:  # noqa: BLE001 - the md is already written
        return {"pdf_path": None, "error": f"PDF 没生成（{exc}），md 已写好。{stale}"}
    if not made.get("pdf_path"):
        return {"pdf_path": None, "error": f"{made.get('reason') or 'PDF 没生成。'}md 已写好。{stale}"}
    return {"pdf_path": made["pdf_path"], "error": None}


def _to_feishu(job: dict[str, Any]) -> None:
    """The review note goes to Feishu above its follow-along note
    (``review_note_feishu``), once it stops changing."""
    from backend.core import review_note_feishu

    review_note_feishu.schedule(str(job.get("task_id") or ""))


def _record(task_id: str, record: dict[str, Any]) -> str | None:
    """Note on the task what was written; a failure here is reported, the
    file is already in place."""
    try:
        job = job_store.get_job(task_id)
        if not job:
            return None
        before = dict(job.get("result") or {})
        # Only this key changes; the note and the task's state stay as they are.
        job_store.save_result_changes(task_id, before, {**before, RESULT_KEY: record}, touch_updated_at=False)
    except Exception as exc:  # noqa: BLE001 - the note is written; say what was not recorded
        logger.warning("review note written but not recorded on task %s: %s", task_id, exc)
        return f"复习笔记已写好，但没能记到任务上（{exc}）。"
    return None


# Offered after 学完了 (owner, 2026-12-11): a lesson he finished should get its
# review note in Feishu without him remembering to ask. Only a note kept in step
# with Feishu is offered (one that is not has nowhere for it to go, and he did
# not want it written then), only once (a review note already there, or one
# being written, is not offered again), and only after he says yes on the page,
# since each write spends a turn of the model allowance. FluentFlow's own model
# writes it, as ``generate`` does; ``_to_feishu`` then sends it as it sends any.
# Stored on the task as ``metadata.review_note_auto``: {state, at, reason}.
AUTO_KEY = "review_note_auto"
# A write cut off by a restart is never finished; after this long a 'writing'
# counts as stopped, and 学完了 offers it again.
AUTO_STALE_SECONDS = 2 * 3600


def _auto_state(job: dict[str, Any]) -> dict[str, Any]:
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    state = metadata.get(AUTO_KEY)
    return state if isinstance(state, dict) else {}


def _writing(state: dict[str, Any]) -> bool:
    if state.get("state") != "writing":
        return False
    try:
        started = datetime.fromisoformat(str(state.get("at") or ""))
    except ValueError:
        return False
    return (datetime.now().astimezone() - started).total_seconds() < AUTO_STALE_SECONDS


def offer_after_studied(job: dict[str, Any] | None) -> bool:
    """Whether 学完了 on this task asks to write its review note."""
    from backend.core import feishu_sync, test_copy

    if not job or not test_copy.writable(job.get("task_id")):
        return False
    result = job.get("result") if isinstance(job.get("result"), dict) else None
    if feishu_sync.recorded_sync(result) is None:
        return False
    state = _auto_state(job)
    if state.get("state") == "written" or _writing(state):
        return False
    try:
        path, _ = locate(str(job.get("task_id") or ""))
    except ReviewNoteError:
        return False
    return not review_path_for(path).exists()


def _set_auto(task_id: str, state: str, reason: str | None = None) -> None:
    job_store.update_job_metadata(task_id, {AUTO_KEY: {
        "state": state, "at": datetime.now().astimezone().isoformat(timespec="seconds"), "reason": reason,
    }})


CUT_OFF_REASON = "写到一半服务重启了，没写成。点「已学完」里的「再写复习笔记」重写。"


def recover_cut_off_writes() -> int:
    """At startup: a write the last process was running is gone with it, so
    its 'writing' turns to failed, and the page offers writing it again."""
    cut_off = [job for job in job_store.list_jobs_for_retention() if _auto_state(job).get("state") == "writing"]
    for job in cut_off:
        _set_auto(str(job.get("task_id")), "failed", CUT_OFF_REASON)
    return len(cut_off)


def write_after_studied(task_id: str, *, chat: tuple[Chat, str] | None = None) -> None:
    """Start writing the review note he said yes to, off the request's thread
    (it takes up to 45 minutes); the outcome is kept under ``AUTO_KEY``."""
    job = job_store.get_job(task_id)
    if not offer_after_studied(job):
        raise ReviewNoteError("这篇已经有复习笔记、正在写，或者笔记没在飞书上，不用再写。", code="not_offered")
    _set_auto(task_id, "writing")

    def run() -> None:
        try:
            generate(task_id, chat=chat)
        except ReviewNoteError as exc:
            _set_auto(task_id, "failed", str(exc))
        except Exception as exc:  # noqa: BLE001 - kept on the task for the page and the agent
            logger.exception("review note after 学完了 failed for %s", task_id)
            _set_auto(task_id, "failed", f"复习笔记没写成（{exc}）。")
        else:
            _set_auto(task_id, "written")

    threading.Thread(target=run, name=f"review-note-{task_id}", daemon=True).start()


__all__ = [
    "AGENT_PART_CHARS",
    "ANSWER_MAX_TOKENS",
    "AUTO_KEY",
    "agent_material",
    "save_from_agent",
    "RESULT_KEY",
    "ReviewNoteError",
    "default_chat",
    "expand_sources",
    "generate",
    "locate",
    "offer_after_studied",
    "recover_cut_off_writes",
    "write_after_studied",
    "revise",
    "replace_text",
    "review_version",
    "collapse_sources",
    "REVIEW_SUFFIX",
    "SKILL_PATH",
    "base_paths_for",
    "base_version",
    "build_prompt",
    "review_path_for",
    "section_table",
    "skill_text",
    "srt_segments",
]
