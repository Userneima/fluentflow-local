"""A task's note written into the user's Obsidian vault, with its screenshots.

Which vault: the one the user chose (the ``obsidian_vault`` preference, or the
``vault`` a request names, which is then remembered), else the only vault
Obsidian knows. Obsidian lists its vaults in its own ``obsidian.json``; a
machine with several and no choice gets ``ObsidianExportError`` with code
``choose_vault`` and the list, never a guess: the most recently opened vault is
often a project's docs folder, not where notes go (2026-12-17, the owner's
machine lists ten).

Where in it: ``FluentFlow/<note title>.md``, screenshots in
``FluentFlow/附件/<first 8 of the task id>/`` linked relatively, so the note shows
them in Obsidian and in any Markdown reader. YAML properties at the top say
where the note came from and link back to the task's page (note and playback).
Like the md in the output folder, nothing else is added to the body: section
times stay in the task (decision 6.37).

Exporting again writes over the same file. When the file was changed in the
vault since FluentFlow wrote it, that version is kept first, with
``note_versions.keep``, in the task's own storage (not in the vault, where it
would show up as another note).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from backend.core import job_store, note_prompt, note_spacing, note_versions, test_copy
from backend.core.local_config import get_preference, save_preferences
from backend.core.output_folder import _note_for_folder, original_path
from backend.core.storage_paths import _artifact_storage_dir

CONFIG_ENV = "FLUENTFLOW_OBSIDIAN_CONFIG"
FOLDER = "FluentFlow"
ATTACHMENTS = "附件"
RESULT_KEY = "obsidian_export"
PREFERENCE = "obsidian_vault"
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|#^\[\]\r\n]+')


class ObsidianExportError(RuntimeError):
    def __init__(self, message: str, code: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


def _config_paths() -> list[Path]:
    named = (os.environ.get(CONFIG_ENV) or "").strip()
    if named:
        return [Path(named).expanduser()]
    home = Path.home()
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "obsidian" / "obsidian.json"]
    if sys.platform.startswith("win"):
        return [Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "obsidian" / "obsidian.json"]
    return [
        Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "obsidian" / "obsidian.json",
        home / ".var" / "app" / "md.obsidian.Obsidian" / "config" / "obsidian" / "obsidian.json",
    ]


def vaults() -> list[dict[str, Any]]:
    """The vaults Obsidian lists that still exist, most recently opened first."""
    found: dict[str, dict[str, Any]] = {}
    for config in _config_paths():
        try:
            data = json.loads(config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        listed = data.get("vaults") if isinstance(data, dict) else None
        for entry in (listed or {}).values() if isinstance(listed, dict) else []:
            raw = str((entry or {}).get("path") or "").strip()
            # Path("") is the service's working folder, not a vault.
            path = Path(raw).expanduser()
            if not raw or not path.is_absolute() or not path.is_dir():
                continue
            key = str(path.resolve())
            found[key] = {"path": key, "name": path.name, "last_opened_ms": int(entry.get("ts") or 0),
                          "open": bool(entry.get("open"))}
    return sorted(found.values(), key=lambda v: v["last_opened_ms"], reverse=True)


def _usable(path: Path, listed: list[dict[str, Any]]) -> bool:
    return path.is_dir() and (str(path) in {v["path"] for v in listed} or (path / ".obsidian").is_dir())


def is_vault(path: Path) -> bool:
    """Whether ``path`` is an Obsidian vault: one Obsidian lists, or a folder holding ``.obsidian``."""
    return _usable(path.expanduser().resolve(), vaults())


def chosen_vault(asked: str | None = None) -> Path:
    """The vault to write into, or ``ObsidianExportError`` saying what to do."""
    listed = vaults()
    if asked and asked.strip():
        path = Path(asked.strip()).expanduser().resolve()
        if not _usable(path, listed):
            raise ObsidianExportError(
                f"「{asked}」不是 Obsidian 的库：Obsidian 没打开过它，里面也没有 .obsidian 文件夹。",
                "not_a_vault", vaults=listed)
        return path
    saved = str(get_preference(PREFERENCE) or "").strip()
    if saved:
        path = Path(saved).expanduser().resolve()
        if _usable(path, listed):
            return path
        # Gone (a drive unplugged, say): ask again rather than write the note
        # into whichever vault is left, which may be one meant for other things.
        raise ObsidianExportError(
            f"之前选的库「{saved}」不在了，选一个库导出，以后都用它。", "choose_vault", vaults=listed)
    if len(listed) == 1:
        return Path(listed[0]["path"])
    if not listed:
        raise ObsidianExportError(
            "这台电脑上没找到 Obsidian 的库。装好 Obsidian、打开或新建一个库之后再导出。", "no_vault", vaults=[])
    raise ObsidianExportError("这台电脑上有几个 Obsidian 库，选一个导出，以后都用它。", "choose_vault", vaults=listed)


def note_title(note: str, result: dict[str, Any], task_id: str) -> str:
    """The note's first heading outside code, else the task's name."""
    lines = note.splitlines()
    code = note_spacing.in_code(lines)
    heading = next((line.lstrip("#").strip() for line, inside in zip(lines, code)
                    if not inside and line.startswith("# ")), "")
    return heading or str(result.get("display_title") or result.get("filename") or task_id).strip()


def _yaml(value: Any) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _properties(task_id: str, job: dict[str, Any], result: dict[str, Any], title: str, page_url: str) -> str:
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    source_url = str(metadata.get("video_source_url") or "").strip()
    original = original_path(job)
    lines = ["---", f"title: {_yaml(title)}"]
    if source_url:
        lines.append(f"source: {_yaml(source_url)}")
    elif original is not None:
        lines.append(f"source: {_yaml(str(original))}")
    seconds = result.get("audio_duration_seconds")
    if isinstance(seconds, (int, float)) and seconds > 0:
        hours, rest = divmod(int(seconds), 3600)
        lines.append(f"duration: {_yaml(f'{hours}:{rest // 60:02d}:{rest % 60:02d}' if hours else f'{rest // 60}:{rest % 60:02d}')}")
    if job.get("created_at"):
        lines.append(f"created: {_yaml(str(job['created_at'])[:10])}")
    if page_url:
        lines.append(f"fluentflow: {_yaml(page_url)}")
    lines += [f"fluentflow_task: {_yaml(task_id)}", "tags:", "  - fluentflow", "---", ""]
    return "\n".join(lines)


def _owner(path: Path) -> str:
    """The task a note in the vault was exported from, read from its properties."""
    try:
        head = path.read_text(encoding="utf-8")[:4000]
    except (OSError, UnicodeDecodeError):
        return ""
    match = re.search(r'^fluentflow_task:\s*"?([0-9a-zA-Z_-]+)"?\s*$', head, re.MULTILINE)
    return match.group(1) if match else ""


def _note_path(vault: Path, stem: str, task_id: str, previous: dict[str, Any]) -> Path:
    recorded = str(previous.get("path") or "")
    if recorded and str(previous.get("vault") or "") == str(vault):
        path = Path(recorded)
        # The user may have renamed it and another task's note taken the name since.
        if not path.exists() or _owner(path) == task_id:
            return path
    folder = vault / FOLDER
    for n in range(1, 100):
        candidate = folder / (f"{stem}.md" if n == 1 else f"{stem}-{n}.md")
        if not candidate.exists() or _owner(candidate) == task_id:
            return candidate
    raise ObsidianExportError("库里同名的笔记太多了，改一下笔记标题再导出。", "name_taken")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def obsidian_uri(path: Path) -> str:
    return "obsidian://open?path=" + quote(str(path), safe="")


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_shots(task_id: str, files: list[Path], shots: Path, written: dict[str, str]) -> dict[str, str]:
    """Copy the note's screenshots into the vault; the digest of each, as now there.

    A regenerated note reuses screenshot names for new pictures, so a changed
    one is copied again. One the user changed in the vault (marked it up,
    say) stays when FluentFlow's picture is the one it wrote last time; when
    both changed, the user's is kept in the task's storage first."""
    out: dict[str, str] = {}
    if not files:
        return out
    shots.mkdir(parents=True, exist_ok=True)
    for path in files:
        dest = shots / path.name
        source = _file_digest(path)
        if dest.exists():
            there = _file_digest(dest)
            if there == source or (there != written.get(path.name) and source == written.get(path.name)):
                out[path.name] = source
                continue
            if there != written.get(path.name):
                kept = _artifact_storage_dir() / task_id / "obsidian" / ATTACHMENTS / (
                    f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{path.name}")
                kept.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dest, kept)
        shutil.copyfile(path, dest)
        out[path.name] = source
    return out


# One export at a time: two notes of the same title exported at once would
# otherwise both pick the same free name.
_EXPORT_LOCK = threading.Lock()


def export(task_id: str, *, client_id: str | None = None, vault: str | None = None, page_url: str = "") -> dict[str, Any]:
    """Write the task's note into the vault. ``vault`` names one (and is then
    remembered); otherwise ``chosen_vault`` decides."""
    with _EXPORT_LOCK:
        return _export(task_id, client_id=client_id, vault=vault, page_url=page_url)


def _export(task_id: str, *, client_id: str | None, vault: str | None, page_url: str) -> dict[str, Any]:
    job = job_store.get_job(task_id, client_id=client_id)
    if not job:
        raise ObsidianExportError("任务不存在", "not_found")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    note = str(result.get("summary_markdown") or "").strip()
    if not note:
        raise ObsidianExportError("这个任务还没有笔记", "no_note")
    target = chosen_vault(vault)
    if test_copy.enabled() and not test_copy.inside_copy(target):
        # A test copy writes only inside itself; the vaults Obsidian lists are the owner's real ones.
        raise ObsidianExportError(test_copy.OUTSIDE_COPY, "outside_copy")
    if vault and vault.strip():
        save_preferences({PREFERENCE: str(target)})

    title = note_title(note, result, task_id)
    stem = _UNSAFE_NAME.sub(" ", title).strip()[:80].strip() or task_id
    previous = result.get(RESULT_KEY) if isinstance(result.get(RESULT_KEY), dict) else {}
    md = _note_path(target, stem, task_id, previous)
    shots = target / FOLDER / ATTACHMENTS / task_id[:8]
    body, files = _note_for_folder(task_id, note, shots, relative_to=md.parent)
    writing = md.with_name(f".{md.name}.writing")
    if test_copy.enabled() and not all(test_copy.inside_copy(path) for path in (
            md, writing, shots, *(shots / path.name for path in files))):
        # A folder or a file in the vault may be a link leading out of the copy.
        raise ObsidianExportError(test_copy.OUTSIDE_COPY, "outside_copy")
    # A note a text model wrote says so at its top (decision 5.3).
    body = note_prompt.with_text_model_line(body, result)
    text = _properties(task_id, job, result, title, page_url) + body.rstrip() + "\n"

    md.parent.mkdir(parents=True, exist_ok=True)
    kept = None
    try:
        on_disk = md.read_text(encoding="utf-8")
    except FileNotFoundError:
        on_disk = ""
    except (OSError, UnicodeDecodeError) as exc:
        # Replacing a note it cannot read would lose it with no copy kept.
        raise ObsidianExportError(f"读不了库里已有的「{md.name}」（{exc}），没有覆盖它。", "unreadable") from exc
    if on_disk and on_disk != text and _digest(on_disk) != previous.get("written_digest"):
        # Changed in the vault since FluentFlow wrote it: keep that version first.
        kept_md = _artifact_storage_dir() / task_id / "obsidian" / md.name
        kept = note_versions.keep(kept_md, on_disk, note_versions.LOCAL, note_versions.EXPORT)
    written_shots = _copy_shots(task_id, files, shots, previous.get("shot_digests") or {})
    writing.write_text(text, encoding="utf-8")
    writing.replace(md)

    record = {
        "vault": str(target),
        "path": str(md),
        "uri": obsidian_uri(md),
        "written_digest": _digest(text),
        "image_count": len(files),
        "shot_digests": written_shots,
        "exported_at": datetime.now(timezone.utc).isoformat(),
    }
    latest = job_store.get_job(task_id, client_id=client_id) or job
    before = dict(latest.get("result") or {})
    job_store.save_result_changes(task_id, before, {**before, RESULT_KEY: record}, touch_updated_at=False)
    answer = {"task_id": task_id, "title": title, "vault_name": target.name, "note_path": str(md),
              "obsidian_uri": record["uri"], "image_count": len(files)}
    if kept is not None:
        answer["kept_vault_version"] = str(kept)
    return answer


__all__ = ["ObsidianExportError", "chosen_vault", "export", "is_vault", "note_title", "obsidian_uri", "vaults"]
