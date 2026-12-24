"""The review note goes to Feishu above its follow-along note.

Requirement (owner, 2026-11-06): a lesson with a review note shows the review
note as the lesson's page in the Feishu library, with the follow-along note as
its child; the review note is what he comes back to, the follow-along note is
the detail under it. A lesson with no review note stays as it was.

How:

- Only a follow-along note kept in step with Feishu (``feishu_sync``, exported
  with the user's own identity) has a place to go next to; otherwise nothing
  is done.
- The first push creates the review note's document where the follow-along
  note is now (same parent node), titled after the follow-along note's title
  in Feishu as he named it there, with ``TITLE_SUFFIX``; then moves the
  follow-along note under it. Feishu puts a new node last among its siblings,
  so an earlier lesson's page ends up at the end of the list.
- Afterwards each change of the review note md (written, revised, replaced,
  or edited in Obsidian) rewrites the chapters that changed in that document.
- After every push the questions under 「自测题」 (third-level headings, the
  answer under each) are folded, so a reader sees only the questions and
  unfolds one to check the answer (owner, 2026-12-24). Feishu's import has no
  way to say a heading starts folded; it is set on the blocks afterwards.
  The md's first-level heading is left out: the document's title already
  names the lesson (owner, 2026-12-24).
  It goes one way: the md is the review note. A document edited in Feishu
  since the last push is kept in 「过程文件/历史版本」 before it is written over.
- Pushes run on ``feishu_sync``'s single worker, so they never overlap a push
  or pull of the follow-along note. The watch loop calls ``check`` to catch
  review notes changed outside HourNote and ones written before this.
"""

from __future__ import annotations

import html
import json
import logging
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from backend.core import job_store, note_spacing

logger = logging.getLogger(__name__)

RESULT_KEY = "review_note_feishu"
TITLE_SUFFIX = "｜复习笔记"
# Prefix of the files kept about the review note's document beside the
# follow-along note's own (``lark_cli_exporter`` ``state``).
STATE = "review_"
QUIET_SECONDS = 20.0

_IMAGE = re.compile(r"(!\[[^\]]*\]\()([^)\s]+)(\))")


def _artifact_root() -> Path:
    from backend.core.storage_paths import _artifact_storage_dir

    return Path(_artifact_storage_dir())


def _with_task_images(task_id: str, markdown: str) -> str:
    """Point each local screenshot of the review note (a path beside the md,
    such as ``过程文件/截图/x.jpg``) at the task's frame, which is what the
    exporter uploads; one the task does not have stays as it is and is named
    in the document as not uploaded."""
    frames = _artifact_root() / task_id / "frames"

    def swap(match: re.Match[str]) -> str:
        src = match.group(2)
        if urlparse(src).scheme or src.startswith("/jobs/"):
            return match.group(0)
        name = Path(src).name
        if not (frames / name).is_file():
            return match.group(0)
        return f"{match.group(1)}/jobs/{task_id}/artifacts/frame?file={quote(name)}{match.group(3)}"

    return _IMAGE.sub(swap, markdown)


def _node(runner: Any, bin_path: str, doc_id: str) -> dict[str, Any]:
    from backend.core import lark_cli_exporter as cli

    data = cli._run(
        runner,
        [bin_path, "wiki", "+node-get", "--node-token", doc_id, "--obj-type", "docx", "--as", "user"],
        timeout=60,
    )
    node = data.get("node") if isinstance(data.get("node"), dict) else data
    if not node.get("node_token"):
        raise cli.LarkCliError(f"飞书没说这篇文档在知识库的哪里（{doc_id}）。")
    return node


SELF_TEST = "自测题"


def _text_of(block: dict[str, Any], kind: str) -> str:
    body = block.get(kind) if isinstance(block.get(kind), dict) else {}
    return "".join(str((element.get("text_run") or {}).get("content") or "") for element in body.get("elements") or [])


def fold_self_test(runner: Any, bin_path: str, doc_id: str) -> int:
    """Fold every question heading under 「自测题」 that is not folded yet;
    returns how many were folded."""
    from backend.core import lark_cli_exporter as cli

    data = cli._run(runner, [bin_path, "api", "GET", f"/open-apis/docx/v1/documents/{doc_id}/blocks",
                             "--params", '{"page_size":500}', "--page-all", "--as", "user"], timeout=120)
    blocks = [block for block in data.get("items") or [] if isinstance(block, dict)]
    top = [block for block in blocks if block.get("parent_id") == doc_id]
    inside, unfolded = False, []
    for block in top:
        kind = block.get("block_type")
        if kind in (3, 4):  # a first- or second-level heading starts the next part
            inside = kind == 4 and _text_of(block, "heading2").strip() == SELF_TEST
        elif inside and kind == 5 and not (block.get("heading3") or {}).get("style", {}).get("folded"):
            unfolded.append(str(block["block_id"]))
    if unfolded:
        requests = [{"block_id": block_id, "update_text_style": {"style": {"folded": True}, "fields": [3]}}
                    for block_id in unfolded]
        cli._run(runner, [bin_path, "api", "PATCH", f"/open-apis/docx/v1/documents/{doc_id}/blocks/batch_update",
                          "--params", '{"document_revision_id":-1}', "--data", json.dumps({"requests": requests}),
                          "--as", "user"], timeout=120)
    return len(unfolded)


def _keep_feishu_version(review: Path) -> Any:
    def keep(text: str) -> None:
        history = review.parent / "过程文件" / "历史版本"
        history.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        (history / f"{review.stem}_{stamp}_飞书上改过_被覆盖前.md").write_text(text, encoding="utf-8")

    return keep


def _record(task_id: str, **fields: Any) -> None:
    job = job_store.get_job(task_id)
    if not isinstance(job, dict):
        return
    before = dict(job.get("result") or {})
    current = before.get(RESULT_KEY) if isinstance(before.get(RESULT_KEY), dict) else {}
    job_store.save_result_changes(task_id, before, {**before, RESULT_KEY: {**current, **fields}},
                                  touch_updated_at=False)


def _review_path(result: dict[str, Any]) -> Path | None:
    record = result.get("review_note")
    raw = record.get("path") if isinstance(record, dict) else None
    path = Path(str(raw)) if raw else None
    return path if path is not None and path.is_file() else None


def pending(result: dict[str, Any] | None) -> bool:
    """Whether this task's review note is not in Feishu as it is now."""
    from backend.core import feishu_sync
    from backend.core.lark_cli_exporter import note_digest

    if not isinstance(result, dict) or feishu_sync.recorded_sync(result) is None:
        return False
    review = _review_path(result)
    if review is None:
        return False
    record = result.get(RESULT_KEY) if isinstance(result.get(RESULT_KEY), dict) else {}
    if record.get("stopped"):
        return False
    if _move_owed(record):
        return True
    if isinstance(record.get("sync"), dict) and record.get("layout") != LAYOUT:
        return True
    # The md as it was when pushed (the document holds it with its
    # screenshots pointed at the task's frames, so its own digest differs).
    return note_digest(review.read_text(encoding="utf-8")) != record.get("md_digest")


MOVE_TRIES = 3

# How the document is laid out (feishu_note._layout with tight=True, decision
# 6.75). A document pushed with an earlier layout and without comments has
# every chapter written again once, so it looks the same as one made today.
LAYOUT = "tight-2026-11-16b"


def _move_owed(record: dict[str, Any]) -> bool:
    """The review note is in Feishu but the follow-along note is not under it
    yet (a move that failed, or a push cut off before it): tried again a few
    times, then left to the user."""
    return (isinstance(record.get("sync"), dict) and record.get("moved") is False
            and int(record.get("move_tries") or 0) < MOVE_TRIES)


def push(task_id: str, *, runner: Any = subprocess.run) -> dict[str, Any] | None:
    """Bring the review note's Feishu document up to date, creating it above
    the follow-along note the first time. Returns the export response, or
    None when there was nothing to do. Never raises: a failure is recorded on
    the task under ``RESULT_KEY``."""
    from backend.core import feishu_sync, test_copy
    from backend.core import lark_cli_exporter as cli

    if test_copy.enabled():
        return None
    job = job_store.get_job(task_id)
    result = job.get("result") if isinstance(job, dict) and isinstance(job.get("result"), dict) else None
    if not pending(result):
        return None
    follow = feishu_sync.recorded_sync(result)
    review = _review_path(result)
    record = result.get(RESULT_KEY) if isinstance(result.get(RESULT_KEY), dict) else {}
    previous = record.get("sync") if isinstance(record.get("sync"), dict) and record["sync"].get("doc_id") else None
    text = review.read_text(encoding="utf-8")
    # The md keeps a 核对 right under a list item; Feishu's import needs the
    # blank lines back to see it as its own quote (note_spacing).
    full_markdown = note_spacing.for_renderers(_with_task_images(task_id, text))
    # The document's own title already names the lesson (owner, 2026-12-24):
    # the md's first-level heading would be a second title under it.
    markdown = _without_heading(full_markdown)
    bin_path = cli._resolve_lark_cli_bin()
    if not bin_path:
        _record(task_id, error="没找到 lark-cli，复习笔记没发到飞书。")
        return None
    try:
        if previous is not None:
            keep = None
            modified = cli.modified_times(runner, bin_path, [str(previous["doc_id"])]).get(str(previous["doc_id"]))
            # Not knowing when it last changed counts as changed: keeping a
            # copy too many is cheap, losing an edit made in Feishu is not.
            if modified is None or modified > int(record.get("feishu_modified_at") or 0):
                keep = _keep_feishu_version(review)
            if not record.get("heading_left_out"):
                previous, keep = _heading_dropped(runner, bin_path, previous, full_markdown, markdown, task_id, keep)
            if record.get("layout") != LAYOUT:
                previous = _relaid(runner, bin_path, previous, task_id)
            response = cli.export_markdown_via_lark_cli(
                str(record.get("title") or review.stem), markdown, task_id=task_id,
                artifact_root=_artifact_root(), previous=previous, keep_feishu=keep, runner=runner, state=STATE,
                tight=True,
            )
            moved = record.get("moved")
            if _move_owed(record):
                _record(task_id, move_tries=int(record.get("move_tries") or 0) + 1)
                node = _node(runner, bin_path, str(follow["doc_id"]))
                moved = _move_under(runner, bin_path, node, str(previous["doc_id"]), task_id)
        else:
            node = _node(runner, bin_path, str(follow["doc_id"]))
            title = f"{node.get('title') or result.get('lark_doc_title') or review.stem}{TITLE_SUFFIX}"
            parent = str(node.get("parent_node_token") or "")
            if not parent and not _at_my_library_root(runner, bin_path, node):
                raise cli.LarkCliError("随看笔记在另一个知识库的最上层，复习笔记只能建在某篇文档下面或「我的文档库」最上层。"
                                       "把随看笔记挪进一个目录后会自动补上")
            response = cli.export_markdown_via_lark_cli(
                title, markdown, task_id=task_id, artifact_root=_artifact_root(), runner=runner, state=STATE,
                parent_token=parent or None, tight=True,
                previous=_made_unrecorded(runner, bin_path, node, title, str(follow.get("url") or ""), task_id),
            )
            # Recorded before the move, so a failed move never makes a second document.
            _record(task_id, sync=response.get("sync"), url=response.get("url"), title=title, moved=False,
                    heading_left_out=True)
            moved = _move_under(runner, bin_path, node, str(response["doc_id"]), task_id)
    except Exception as exc:  # noqa: BLE001 - the review note itself is fine
        if previous is not None and feishu_sync._gone(exc):
            _record(task_id, stopped="飞书那份复习笔记已被删除或打不开了，不再同步。", error=None)
            return None
        logger.warning("review note of %s not pushed to Feishu: %s", task_id, exc)
        _record(task_id, error=f"复习笔记没发到飞书（{exc}）。笔记本身没受影响，下次检查时会再试。")
        return None
    sync = response.get("sync") if isinstance(response.get("sync"), dict) else {}
    try:
        fold_self_test(runner, bin_path, str(sync.get("doc_id") or response.get("doc_id")))
    except Exception as exc:  # noqa: BLE001 - the note is in Feishu, only unfolded
        logger.warning("self-test questions of %s not folded in Feishu: %s", task_id, exc)
    modified_at = cli.modified_times(runner, bin_path, [str(sync.get("doc_id"))]).get(str(sync.get("doc_id")))
    _record(task_id, sync=sync, url=response.get("url"), moved=moved, md_digest=cli.note_digest(text),
            feishu_modified_at=modified_at or 0, pushed_at=datetime.now(timezone.utc).isoformat(),
            layout=LAYOUT, heading_left_out=True, error=None if moved else _MOVE_FAILED)
    return response


_HEADING = re.compile(r"^#\s+\S")


def _without_heading(markdown: str) -> str:
    """``markdown`` without its first-level heading at the top."""
    lines = markdown.split("\n")
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None or not _HEADING.match(lines[first]):
        return markdown
    return "\n".join(lines[first + 1:]).lstrip("\n")


_H1 = re.compile(r'<h1 id="([^"]+)"[^>]*>(.*?)</h1>', re.S)


def _heading_dropped(
    runner: Any, bin_path: str, previous: dict[str, Any], full_markdown: str, markdown: str, task_id: str,
    keep: Any,
) -> tuple[dict[str, Any], Any]:
    """``previous`` (and ``keep``) once a document pushed with the md's
    first-level heading has lost it: only the heading's block is deleted, and
    its record becomes the part before the first chapter, so the introduction
    under it stays as it is (blocks and comments) unless its words changed. A
    heading already deleted in Feishu is left alone; its introduction is then
    already there. A document changed in Feishu is kept (``keep``) before the
    heading goes, and not a second time by the push. Run only for a document
    last pushed with the heading (``heading_left_out`` not yet recorded): in a
    later one a first-level chapter of the note comes first."""
    from backend.core import feishu_note
    from backend.core import lark_cli_exporter as cli

    if not isinstance(previous.get("sections"), list):
        previous = cli.reread_sections(previous, task_id=task_id, artifact_root=_artifact_root(),
                                       bin_path=bin_path, runner=runner, state=STATE)
    records = previous.get("sections")
    if not isinstance(records, list) or not records or records[0].get("level") != 1:
        return previous, keep
    doc_id = str(previous["doc_id"])
    before, after = feishu_note.sections(full_markdown), feishu_note.sections(markdown)
    intro = after[0].body if after and after[0].level == 0 else ""
    # The record's digest covers the heading too: the introduction is unchanged
    # when it matches under the heading as the md or Feishu has it now, or as
    # its recorded words spell it (exact for a heading without spaces or
    # emphasis, as the review note's own is).
    headings = {str(records[0].get("key") or "")}
    if before and before[0].level == 1:
        headings.add(before[0].heading)
    heading_id = records[0].get("heading_id")
    if heading_id:
        document = cli._run(runner, [bin_path, "docs", "+fetch", "--doc", doc_id, "--detail", "with-ids",
                                     "--as", "user"], timeout=60).get("document") or {}
        shown = {found: html.unescape(re.sub(r"<[^>]+>", "", words)).strip()
                 for found, words in _H1.findall(str(document.get("content") or ""))}
        if heading_id in shown:
            headings.add(shown[heading_id])
            if keep is not None:
                as_markdown = cli._run(runner, [bin_path, "docs", "+fetch", "--doc", doc_id, "--doc-format",
                                                "markdown", "--as", "user"], timeout=60)
                kept = as_markdown.get("document") if isinstance(as_markdown.get("document"), dict) else as_markdown
                keep(str(kept.get("content") or ""))
                keep = None
            cli._run(runner, [bin_path, "docs", "+update", "--doc", doc_id, "--command", "block_delete",
                              "--block-id", str(heading_id), "--as", "user"], timeout=60)
    unchanged = records[0].get("digest") in {feishu_note.Section(1, h, intro).digest for h in headings}
    if unchanged and not intro.strip():
        # Nothing between the title and the first chapter, then or now.
        return {**previous, "sections": records[1:]}, keep
    digest = after[0].digest if unchanged else None
    return {**previous, "sections": [{"key": "", "level": 0, "digest": digest, "heading_id": None},
                                     *records[1:]]}, keep


def _relaid(runner: Any, bin_path: str, previous: dict[str, Any], task_id: str) -> dict[str, Any]:
    """``previous`` with every chapter marked out of date, so the push writes
    the whole document again in today's layout. Not when the document has
    comments: rewriting a chapter deletes its blocks and the comments on them
    with no way back; its chapters take the new layout as they change."""
    from backend.core import lark_cli_exporter as cli

    data = cli._run(runner, [bin_path, "drive", "+list-comments", "--token", str(previous["doc_id"]), "--type", "docx",
                             "--solved-status", "all", "--page-size", "1", "--as", "user"], timeout=60)
    if data.get("items") or int(data.get("count") or 0):
        return previous
    if not isinstance(previous.get("sections"), list):
        # Chapters not read back after the last push: read them now, or the
        # exporter would read them itself and find nothing to rewrite.
        previous = cli.reread_sections(previous, task_id=task_id, artifact_root=_artifact_root(),
                                       bin_path=bin_path, runner=runner, state=STATE)
    return {**previous, "sections": [{**s, "digest": None} for s in previous["sections"]]}


def _at_my_library_root(runner: Any, bin_path: str, node: dict[str, Any]) -> bool:
    from backend.core import lark_cli_exporter as cli

    data = cli._run(runner, [bin_path, "wiki", "+node-list", "--space-id", "my_library", "--page-all", "--as", "user"],
                    timeout=60)
    items = data.get("items") or data.get("nodes") or []
    return any(isinstance(item, dict) and item.get("node_token") == node.get("node_token") for item in items)


def _made_unrecorded(
    runner: Any, bin_path: str, follow_node: dict[str, Any], title: str, follow_url: str, task_id: str,
) -> dict[str, Any] | None:
    """A review note document made beside the follow-along note by a push cut
    off before the task recorded it: found by its title among the
    follow-along note's siblings and written into again, not made twice. Its
    chapters are read again from it (``sections`` None)."""
    from backend.core import lark_cli_exporter as cli

    # Only a push of this task leaves its pushed copy behind: a document of
    # the same name that this task never made is not taken over.
    pushed = cli.pushed_note_path(_artifact_root(), task_id, STATE)
    if pushed is None or not pushed.is_file():
        return None
    command = [bin_path, "wiki", "+node-list", "--space-id", str(follow_node.get("space_id") or ""), "--as", "user"]
    if follow_node.get("parent_node_token"):
        command[5:5] = ["--parent-node-token", str(follow_node["parent_node_token"])]
    data = cli._run(runner, command, timeout=60)
    items = data.get("items") or data.get("nodes") or []
    found = next((item for item in items if isinstance(item, dict) and item.get("title") == title
                  and item.get("obj_token")), None)
    if found is None:
        return None
    doc_id = str(found["obj_token"])
    url = follow_url.replace(str(follow_node.get("obj_token") or "\0"), doc_id) if follow_url else ""
    return {"doc_id": doc_id, "url": url, "images": [], "headings": {}, "sections": None, "link_errors": []}


_MOVE_FAILED = "复习笔记已发到飞书，但随看笔记没能挪到它下面，要手动拖一下。"


def _move_under(runner: Any, bin_path: str, follow_node: dict[str, Any], review_doc_id: str, task_id: str) -> bool:
    from backend.core import lark_cli_exporter as cli

    try:
        review_node = _node(runner, bin_path, review_doc_id)
        cli._run(
            runner,
            [bin_path, "wiki", "+move", "--node-token", str(follow_node["node_token"]),
             "--target-parent-token", str(review_node["node_token"]), "--as", "user"],
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001 - the review note is in Feishu either way
        logger.warning("follow-along note of %s not moved under its review note: %s", task_id, exc)
        return False
    return True


_TIMERS: dict[str, threading.Timer] = {}
_LOCK = threading.Lock()


def schedule(task_id: str | None, delay: float | None = None) -> None:
    """Push once the review note has not changed for ``QUIET_SECONDS`` (an
    agent replacing passages one call at a time makes one push)."""
    if not task_id:
        return
    from backend.core import feishu_sync

    def fire() -> None:
        with _LOCK:
            if _TIMERS.get(task_id) is timer:
                _TIMERS.pop(task_id, None)
        feishu_sync._WORKER.submit(push, task_id)

    timer = threading.Timer(QUIET_SECONDS if delay is None else delay, fire)
    timer.daemon = True
    with _LOCK:
        previous = _TIMERS.get(task_id)
        if previous is not None:
            previous.cancel()
        _TIMERS[task_id] = timer
    timer.start()


def check() -> list[str]:
    """Schedule a push for each review note that is not in Feishu as it is
    now: edited in Obsidian, or written before review notes went to Feishu."""
    queued = []
    for row in job_store.list_feishu_synced():
        task_id = row[0]
        job = job_store.get_job(task_id)
        try:
            if pending(job.get("result") if isinstance(job, dict) else None):
                schedule(task_id, delay=0)
                queued.append(task_id)
        except OSError as exc:
            logger.warning("review note of %s not readable: %s", task_id, exc)
    return queued


__all__ = ["RESULT_KEY", "TITLE_SUFFIX", "check", "pending", "push", "schedule"]
