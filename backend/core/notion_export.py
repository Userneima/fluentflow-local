"""A task's note made ready for Notion, for the user's own agent to put there.

FluentFlow holds no Notion login: the page is made by the Notion connection
the user's agent already has (Claude's or Codex's Notion connector), the way a
Feishu note goes through the user's own lark-cli. No Notion token to create,
no setting to fill in (AGENTS.md, decision 6.143).

``package`` writes the page as Notion-flavored Markdown to a file in the task's
storage (a long note would not fit an MCP answer) and lists the screenshots:
each sits in the page as ``![caption](ffimg-N)``; the agent uploads the file
with its connector (``notion-create-file-upload`` and one POST of the file)
and puts the ``markdown_source`` it gets back in place of ``ffimg-N``. The
page's title is the note's first heading, given apart, since Notion keeps a
page's title as a property.

What changes on the way: an Obsidian callout (``> [!question] 标题``) becomes a
Notion ``<callout>`` with the same emoji the Feishu copy uses; a link to a
heading (``[[#五、标题|第五章]]``) keeps its words only, as on paper; the line
saying a text model wrote the note is added at the top (decision 5.3). A footer
names the task and links its page in FluentFlow (note and playback).

Once the page exists, ``record`` keeps its address on the task, so the editor
links it. Exporting again makes a new page and leaves the old one as it is:
FluentFlow cannot read back what the user added in Notion, so replacing the
old page could lose it (a Feishu export keeps the remote copy first; here
there is nothing to keep it with).
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from backend.core import job_store, note_prompt, note_spacing
from backend.core.feishu_note import CALLOUT_STYLES, DEFAULT_CALLOUT_STYLE
from backend.core.obsidian_export import note_title
from backend.core.output_folder import frame_file
from backend.core.storage_paths import _artifact_storage_dir

RESULT_KEY = "notion_export"
_IMAGE = re.compile(r"^(\s*)!\[([^\]]*)\]\(([^)\s]+)\)\s*$")
_INLINE_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_HEADING_LINK = re.compile(r"\[\[[^\]|#]*#([^\]|]+)(?:\|([^\]]+))?\]\]")
_CALLOUT_START = re.compile(r"^(\s*)>\s*\[!(\w+)\][+-]?\s*(.*)$")
# A page's address as Notion gives it: notion.so, app.notion.com (what its
# connector answers since 2026), or a published *.notion.site page.
_NOTION_URL = re.compile(r"^https://((www\.|app\.)?notion\.(so|com)|[\w-]+\.notion\.site)/\S+$")
# The Feishu colour names as Notion's background colours.
_COLOURS = {"light-yellow": "yellow_bg", "light-green": "green_bg", "light-blue": "blue_bg",
            "light-red": "red_bg", "light-purple": "purple_bg", "gray": "gray_bg"}


# Notion extends automatic links into adjacent Chinese prose. Match only
# addresses at that boundary, skipping existing Markdown and inline code.
_INLINE = re.compile(
    r"(?P<keep>(?P<ticks>`+).*?(?P=ticks)|!?\[[^\]]*\]\([^)]*\)|<[^>]+>)"
    r"|(?<![a-z0-9_@./-])(?:"
    r"(?P<package>@[a-z0-9_-]+(?:[./][a-z0-9_-]+)+(?:/…)?|@[a-z0-9_-]+/…)"
    r"|(?P<url>(?:https?://(?:[a-z0-9-]+\.)+[a-z]{2,}"
    r"|(?:[a-z0-9-]+\.)+(?:com|org|net|dev|io|ai|cn|app|co|me|so|icu))"
    # A path may itself contain Chinese. Only split such URLs at punctuation.
    r"(?:[/?#][a-z0-9_./%?&=+#~\u3400-\u9fff-]*(?![\u3400-\u9fff]))?))(?=[\u3000-\u303f\u3400-\u9fff，：；？！“”…（）])",
    re.I | re.ASCII,
)


def _separate_addresses(line: str) -> str:
    def replace(match: re.Match[str]) -> str:
        if match["keep"]:
            return match[0]
        if match["package"]:
            return f"`{match[0]}`"
        url = match["url"]
        target = url if "://" in url else "https://" + url
        return f"[{url}]({target})"

    return _INLINE.sub(replace, line)


class NotionExportError(RuntimeError):
    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _callout(lines: list[str], start: int, convert) -> tuple[list[str], int]:
    match = _CALLOUT_START.match(lines[start])
    assert match is not None
    indent, kind, title = match.group(1), match.group(2).lower(), match.group(3).strip()
    emoji, background, _border = CALLOUT_STYLES.get(kind, DEFAULT_CALLOUT_STYLE)
    body: list[str] = []
    index = start + 1
    while index < len(lines) and lines[index].startswith(indent) and lines[index][len(indent):].startswith(">"):
        rest = lines[index][len(indent) + 1:]
        body.extend(convert(rest[1:] if rest.startswith(" ") else rest))
        index += 1
    while body and not body[-1].strip():
        body.pop()
    while body and not body[0].strip():
        body.pop(0)
    out = [f'<callout icon="{emoji}" color="{_COLOURS.get(background, "gray_bg")}">',
           f"**{title}**" if title else (body.pop(0) if body else "")]
    if body:
        out.append("")
        out.extend(body)
    out.append("</callout>")
    return out, index


def notion_markdown(task_id: str, note: str) -> tuple[str, list[dict[str, str]]]:
    """The note's body as Notion-flavored Markdown, without its title heading,
    and the screenshots to upload: ``placeholder``, ``path``, ``caption``."""
    images: list[dict[str, str]] = []

    def placeholder(caption: str, src: str) -> str | None:
        path = frame_file(task_id, src)
        if path is None:
            return None
        key = f"ffimg-{len(images) + 1}"
        images.append({"placeholder": key, "path": str(path), "caption": caption})
        return f"![{caption}]({key})"

    def convert(line: str) -> list[str]:
        """One line outside code: heading links keep their words, screenshots
        become placeholders (one alone on its line gets blank lines around it,
        since an image is a block of its own in Notion)."""
        line = _HEADING_LINK.sub(lambda m: m.group(2) or m.group(1), line)
        alone = _IMAGE.match(line)
        if alone:
            replaced = placeholder(alone.group(2), alone.group(3))
            if replaced is not None:
                return ["", replaced, ""]
        return [_INLINE_IMAGE.sub(lambda m: placeholder(m.group(1), m.group(2)) or m.group(0), line)]

    lines = note.replace("\r\n", "\n").split("\n")
    code = note_spacing.in_code(lines)
    # (line, inside code): blank lines run together outside code only.
    out: list[tuple[str, bool]] = []
    index = 0
    title_dropped = False
    while index < len(lines):
        line = lines[index]
        if code[index]:
            out.append((line, True))
            index += 1
            continue
        if not title_dropped and line.startswith("# "):
            title_dropped = True
            index += 1
            continue
        if _CALLOUT_START.match(line):
            block, index = _callout(lines, index, convert)
            out += [(part, False) for part in block]
            continue
        out += [(part, False) for part in convert(line)]
        index += 1
    kept: list[str] = []
    for line, in_code in out:
        if not in_code and not line.strip() and (not kept or not kept[-1].strip()):
            continue
        kept.append(line if in_code else _separate_addresses(line))
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept), images


def package(task_id: str, *, client_id: str | None = None, page_url: str = "") -> dict[str, Any]:
    job = job_store.get_job(task_id, client_id=client_id)
    if not job:
        raise NotionExportError("任务不存在", "not_found")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    note = str(result.get("summary_markdown") or "").strip()
    if not note:
        raise NotionExportError("这个任务还没有笔记", "no_note")
    title = note_title(note, result, task_id)
    body, images = notion_markdown(task_id, note_prompt.with_text_model_line(note, result))
    footer = f"来自 FluentFlow 任务 `{task_id}`"
    if page_url:
        footer += f"，[在 FluentFlow 里打开]({page_url})"
    content = f"{body}\n\n---\n\n{footer}\n"
    folder = _artifact_storage_dir() / task_id / "notion"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "page.md"
    path.write_text(content, encoding="utf-8")
    previous = result.get(RESULT_KEY) if isinstance(result.get(RESULT_KEY), dict) else {}
    answer: dict[str, Any] = {
        "task_id": task_id,
        "title": title,
        "markdown_path": str(path),
        "chars": len(content),
        "images": images,
        "note_digest": hashlib.sha256(note.encode("utf-8")).hexdigest(),
    }
    if previous.get("url"):
        answer["existing_url"] = previous["url"]
    answer["next_steps"] = (
        "1. For each image: notion-create-file-upload with the file's name, POST the file to upload_url "
        "(multipart field file, with upload_headers), and replace its placeholder in the markdown with the "
        "markdown_source you get back. 2. notion-create-pages with title and the markdown as content: a "
        "private draft unless the user named a parent page or database. "
        + ("Make a new page: do not change existing_url, the user may have edited it in Notion; tell them "
           "the earlier page is still there. " if previous.get("url") else "")
        + "3. Call export_result again with target=notion and notion_url=<the page's URL> to record it."
    )
    return answer


def record(task_id: str, url: str, *, client_id: str | None = None) -> dict[str, Any]:
    """Keep the Notion page's address on the task."""
    url = url.strip()
    if not _NOTION_URL.match(url):
        raise NotionExportError("notion_url 要是 Notion 页面的网址（https://www.notion.so/… 或 https://app.notion.com/…）。", "bad_url")
    job = job_store.get_job(task_id, client_id=client_id)
    if not job:
        raise NotionExportError("任务不存在", "not_found")
    before = dict(job.get("result") or {})
    note = str(before.get("summary_markdown") or "")
    entry = {"url": url, "recorded_at": datetime.now(timezone.utc).isoformat(),
             "note_digest": hashlib.sha256(note.strip().encode("utf-8")).hexdigest()}
    job_store.save_result_changes(task_id, before, {**before, RESULT_KEY: entry}, touch_updated_at=False)
    return {"task_id": task_id, "notion_url": url}


__all__ = ["NotionExportError", "notion_markdown", "package", "record"]
