"""Rename a single task's managed outputs, or reconnect its moved folder."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys

from backend.core import job_store, note_versions, output_folder as out, review_note, task_activity, test_copy


def _move(old: Path, new: Path) -> None:
    # Never overwrite even if a file appears after the preflight.
    if os.name == "nt":
        old.rename(new)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        status = libc.renamex_np(os.fsencode(old), os.fsencode(new), 4)  # RENAME_EXCL
    elif hasattr(libc, "renameat2"):
        status = libc.renameat2(-100, os.fsencode(old), -100, os.fsencode(new), 1)
    else:
        raise out.OutputFolderError("系统不支持安全改名。")
    if status:
        raise OSError(ctypes.get_errno(), f"无法改名，检查文件是否被占用或重名：{new.name}")


def _validate(folder: Path, task_id: str) -> None:
    if not folder.is_absolute() or not folder.is_dir():
        raise out.OutputFolderError("找不到产出文件夹，请先重新定位。")
    if (folder.is_symlink() or (folder / out.MARKER_NAME).is_symlink()
            or (folder / out.PROCESS_DIRNAME).is_symlink() or folder.resolve() == folder.parent.resolve()
            or out._owners(folder) != [(task_id, "")]):
        raise out.OutputFolderError("文件夹不属于这条记录，或由多个任务共用，不能改动。")


def _plan(folder: Path, old: str, name: str, result: dict) -> dict[Path, Path]:
    if Path(old).name != old or old in ("", ".", ".."):
        raise out.OutputFolderError("原有名称无效。")
    process = folder / out.PROCESS_DIRNAME
    paths = [folder / f"{old}_{out.NOTE_LABEL}.{ext}" for ext in ("md", "pdf")]
    md = paths[0]
    if note_versions.folder_for(md).is_symlink():
        raise out.OutputFolderError("笔记历史是链接，未改动。")
    if name != old and note_versions.kept(md.with_name(f"{name}_{out.NOTE_LABEL}.md")):
        raise out.OutputFolderError("已有同名笔记的历史，未改动。")
    review = review_note.review_path_for(md)
    paths += [review, review.with_suffix(".pdf"), *note_versions.versions(md)]
    paths += [process / f"{old}{ext}" for ext in (".txt", ".srt", f"_{out.CUT_LIST_LABEL}.json", f"_{out.NOTE_LABEL}.md")]
    # Include absent sources: a later render must not overwrite an unrelated
    # target left by the user while the original output was missing.
    extensions = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".mp3", ".wav", ".m4a", ".aac", ".flac"}
    cut = result.get("debreath") or {}
    compressed = result.get("compressed_copy") or {}
    known = {Path(value).name for value in (
        result["output_folder"].get("cut_path"), cut.get("delivered_path"), cut.get("delivered_name"),
        cut.get("compressed_path"), compressed.get("compressed_path"),
    ) if isinstance(value, str) and value}
    media = [f"{old}_{out.CUT_LABEL}{ext}" for ext in extensions] + [f"{old}_{out.COMPRESSED_LABEL}.mp4"]
    for filename in media:
        target = folder / (name + filename[len(old):])
        if old != name and os.path.lexists(target):
            raise out.OutputFolderError(f"有同名文件或链接，未改动：{target.name}")
        if filename in known:
            paths.append(folder / filename)
    moves = {}
    for path in paths:
        target = path.with_name(name + path.name[len(old):])
        if path == target:
            continue
        if path.is_symlink() or os.path.lexists(target):
            raise out.OutputFolderError(f"有同名文件或链接，未改动：{target.name}")
        if path.is_file():
            moves[path] = target
    return moves


def change(task_id: str, client_id: str | None, *, name: str | None = None, selected: Path | None = None) -> None:
    if not test_copy.writable(task_id):
        raise out.OutputFolderError("测试副本不能修改原文件夹。")
    if name is not None and (not isinstance(name, str) or not name.strip() or name != name.strip()
                             or name.startswith(".") or name.endswith(".") or out._UNSAFE.search(name)
                             or any(ord(c) < 32 for c in name) or len(name.encode()) > 200):
        raise out.OutputFolderError("请输入有效的新名称，不含路径分隔符、首尾空格或开头的点。")
    with out._SYNC_LOCK:
        job = job_store.get_job(task_id, client_id=client_id)
        if not job or task_activity.busy_reason(job):
            raise out.OutputFolderError("找不到记录或任务正在处理，请稍后再试。")
        result = dict(job.get("result") or {})
        record = dict(result.get("output_folder") or {})
        previous = Path(record.get("path") or "")
        if not previous.is_absolute():
            raise out.OutputFolderError("这条记录没有产出文件夹。")
        folder = selected or previous
        _validate(folder, task_id)
        if selected and previous.is_dir() and out._owner(previous) == task_id and not previous.samefile(folder):
            raise out.OutputFolderError("原位置仍有同一份产出，不能切到另一个副本。")
        target = folder.with_name(name) if name else folder
        if target != folder and os.path.lexists(target):
            raise out.OutputFolderError("已有同名文件夹，未改动。")
        meta = job.get("metadata") or {}
        source = out.original_path(job) or Path(meta.get("kept_original_path") or "")
        stem = meta.get("record_name") or (out._stem(source) if source.name else previous.name)
        moves = _plan(folder, stem, name, result) if name else {}
        if source.is_relative_to(previous) and folder / source.relative_to(previous) in moves:
            raise out.OutputFolderError("原片与生成文件同名，未改动。")

        def relocate(value):
            if not isinstance(value, str) or not Path(value).is_relative_to(previous):
                return value
            local = folder / Path(value).relative_to(previous)
            return str(target / moves.get(local, local).relative_to(folder))

        for key in ("path", "md_path", "pdf_path", "cut_path", "open_here_path", "html_path"):
            if record.get(key):
                record[key] = relocate(record[key])
        record["error"] = None
        result["output_folder"] = record
        if isinstance(result.get(review_note.RESULT_KEY), dict):
            review = dict(result[review_note.RESULT_KEY])
            for key in ("last_edit", "last_revision"):
                if isinstance(review.get(key), dict):
                    review[key] = dict(review[key])
            for item in (review, review.get("last_edit"), review.get("last_revision")):
                if isinstance(item, dict):
                    for key in ("path", "pdf_path"):
                        if item.get(key):
                            item[key] = relocate(item[key])
            result[review_note.RESULT_KEY] = review
        for field in ("debreath", "compressed_copy"):
            if not isinstance(result.get(field), dict):
                continue
            cut = dict(result[field])
            for key in ("delivered_path", "compressed_path", "output_folder"):
                if cut.get(key):
                    cut[key] = relocate(cut[key])
            if cut.get("delivered_path"):
                cut["delivered_name"] = Path(cut["delivered_path"]).name
            if cut.get("compressed_path"):
                cut["compressed_name"] = Path(cut["compressed_path"]).name
            result[field] = cut
        changes = {"record_name": name} if name else {}
        if meta.get("kept_original_path"):
            changes["kept_original_path"] = relocate(meta["kept_original_path"])
        for key in ("folder_intake", out.SUBTITLE_INTAKE_KEY):
            if (meta.get(key) or {}).get("original_path"):
                changes[key] = {**meta[key], "original_path": relocate(meta[key]["original_path"])}
        done = []
        try:
            for old, new in moves.items():
                _move(old, new)
                done.append((old, new))
            if folder != target:
                _move(folder, target)
                done.append((folder, target))
            if not job_store.save_folder_location(job, result, changes):
                raise out.OutputFolderError("记录有更新，请刷新后再试。")
        except Exception:
            for old, new in reversed(done):
                _move(new, old)
            raise
