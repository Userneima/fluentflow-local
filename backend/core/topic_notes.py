"""Explicit, local-only generation requests. A run's source IDs are frozen at confirmation."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import threading
import uuid
from pathlib import Path
from urllib.parse import quote

from backend.core import (
    claude_text, job_store, runtime_paths, short_recording, study_topics, test_copy,
    topic_feishu, topic_writing,
)
from backend.core.lark_exporter import _resolve_markdown_artifact_image
from backend.core.storage_paths import _artifact_storage_dir
from backend.core.topic_writing import TopicError

_LOCK = threading.RLock()
_active: dict[str, dict] = {}
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


def _root(title: str) -> Path:
    return runtime_paths.app_data_root() / "topic-notes" / hashlib.sha256(title.encode()).hexdigest()


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _scope(owner: str) -> dict:
    rows = job_store.list_job_summaries(limit=None, client_id=owner)
    assigned = study_topics.topics_for(rows)
    groups = {}
    for row in rows:
        key = row["task_id"]
        info = assigned.get(key)
        result = row.get("result") or {}
        if (not info or row.get("status") != "completed" or (row.get("metadata") or {}).get("study_skipped")
                or not (result.get("summary_chars") or result.get("summary_markdown"))):
            continue
        original = ((result.get("debreath") or {}).get("plan") or {}).get("source_duration_seconds")
        if not short_recording.is_short(short_recording.length_seconds(
                {"result": {"audio_duration_seconds": original}} if original else row)):
            continue
        title = info["title"]
        if title not in groups:
            published = _load(_root(title) / "published.json")
            groups[title] = {"title": title, "url": published.get("url") or info["url"],
                             "covered": set(published.get("sources", [])), "ids": []}
        group = groups[title]
        if info["covered"]:
            group["covered"].add(key)
        group["ids"].append(key)
    for group in groups.values():
        ids = sorted(set(group["ids"]) - group["covered"])
        group["new"] = ids
        group["revision"] = hashlib.sha256(json.dumps([group["url"], ids]).encode()).hexdigest()
    return groups


def activity_label(task_id: str) -> str:
    with _LOCK:
        return next((run["stage"] for run in _active.values() if task_id in run["ids"]), "")


def _state(group: dict) -> dict:
    title = group["title"]
    run = _active.get(title)
    failure = _load(_root(title) / "pending.json") if not run else {}
    return {"title": title, "url": group["url"], "count": len(group["new"]),
            "revision": group["revision"], "stage": run["stage"] if run else "",
            "error": (failure.get("error") or "上次生成中断，请重试。") if failure else ""}


def states(owner: str) -> list[dict]:
    groups = _scope(owner)
    with _LOCK:
        return [_state(group) for group in groups.values()]


def start(owner: str, title: str, revision: str) -> dict:
    if test_copy.enabled():
        raise TopicError(test_copy.NO_FEISHU)
    from backend.core import task_activity

    with _LOCK:
        group = _scope(owner).get(title)
        if not group or group["revision"] != revision:
            raise TopicError("主题内容已变化，请刷新后重新确认。")
        if title in _active or not group["new"]:
            return _state(group)
        if _active:
            raise TopicError("另一个主题正在生成，请稍后再试。")
        path = _root(title) / "pending.json"
        prior = _load(path)
        folder = path.parent / prior.get("run", uuid.uuid4().hex)
        if (folder / "delivery.json").exists():
            if not set(prior["ids"]).issubset(group["new"]) or prior["url"] != group["url"]:
                raise TopicError("上次飞书写入尚未核实，来源已变化，请先核对原文。")
            group["new"] = prior["ids"]
        else:
            folder = path.parent / uuid.uuid4().hex
        for key in group["new"]:
            job = job_store.get_job(key, client_id=owner)
            if not job or task_activity.activity(job).busy:
                raise TopicError("有来源正在处理或已移除，请稍后重试。")
        folder.mkdir(parents=True, exist_ok=True)
        request = {"run": folder.name, "ids": group["new"], "url": group["url"], "title": title}
        topic_feishu.store(path, request)
        _active[title] = {"ids": group["new"], "stage": "准备笔记"}
        try:
            threading.Thread(target=_generate, args=(owner, group, folder, request), daemon=True).start()
        except RuntimeError:
            _active.pop(title, None)
            raise
        return _state(group)


def _sources(owner: str, ids: list, folder: Path) -> list:
    frames = folder / "frames"
    frames.mkdir(exist_ok=True)
    root = Path(_artifact_storage_dir())
    sources = []
    for number, key in enumerate(ids, 1):
        row = job_store.get_job(key, client_id=owner) or {}
        result = row.get("result") or {}
        text = result.get("summary_markdown") or ""
        if not text.strip():
            raise TopicError("来源笔记已移除或为空，请刷新后重试。")
        figures = {}

        def figure(match):
            label, src = match.groups()
            image = _resolve_markdown_artifact_image(src, task_id=key, artifact_root=root)
            if not image or not image.is_relative_to(root.resolve()) or image.suffix.lower() not in {
                ".jpg", ".jpeg", ".png", ".webp",
            }:
                return f"（未取到原图：{label}）"
            tag = f"{number}-{len(figures)+1}"
            name = f"{tag}{image.suffix}"
            shutil.copyfile(image, frames / name)
            figures[tag] = f"![{label}](/jobs/{folder.name}/artifacts/frame?file={name})"
            return f"【图{tag}】{label}"

        sources.append({"id": key, "title": result.get("note_title") or row.get("source_filename") or f"视频 {number}",
                        "digest": hashlib.sha256(text.encode()).hexdigest(),
                        "note": _IMAGE.sub(figure, text), "figures": figures})
    return sources


def _generate(owner: str, group: dict, folder: Path, request: dict) -> None:
    title, url = group["title"], group["url"]
    path = folder.parent / "pending.json"

    def progress(stage):
        with _LOCK:
            _active[title]["stage"] = stage

    try:
        if test_copy.enabled():
            raise TopicError(test_copy.NO_FEISHU)
        old = folder / "previous.md"
        output = folder / "note.md"
        receipt = folder / "delivery.json"
        if _load(receipt).get("absent"):
            progress("再次核对上次写入")
            if not topic_feishu.check_receipt(folder, title, url, old.read_text(encoding="utf-8")):
                # Keep the old draft and receipt. Start a fresh, verified batch.
                folder = folder.parent / uuid.uuid4().hex
                folder.mkdir()
                request["run"] = folder.name
                topic_feishu.store(path, request)
                old, output = folder / "previous.md", folder / "note.md"
        if not (folder / "delivery.json").exists():
            channel = claude_text.subscription_chat()
            if not channel or channel[1] != claude_text.CHANNEL_SUBSCRIPTION:
                raise TopicError("本机 Claude 订阅不可用，请检查登录和订阅配置。不会改用付费 API。")
            progress("核对飞书文档和来源")
            previous = topic_feishu.current(url)
            old.write_text(previous, encoding="utf-8")
            sources = _sources(owner, group["new"], folder)
            topic_feishu.store(folder / "sources.json", {"sources": sources})
            draft = topic_writing.synthesize(title, sources, previous, folder, channel[0], progress)
            refs = []
            for number, src in enumerate(sources, 1):
                name = re.sub(r"[\[\]<>\n\r]", " ", src["title"])
                refs.append(f'{number}. [{name}](http://127.0.0.1:8000/editor?task={quote(src["id"], safe="")})')
            heading = "## 本次增补\n\n" if url else ""
            output.write_text(heading + draft + "\n\n## 本次来源（篇号.要点号）\n\n" + "\n".join(refs), encoding="utf-8")
            if _scope(owner).get(title, {}).get("revision") != group["revision"]:
                raise TopicError("生成期间主题来源变化，尚未写入，请重新确认。")
            for src in sources:
                row = job_store.get_job(src["id"], client_id=owner) or {}
                text = (row.get("result") or {}).get("summary_markdown") or ""
                if hashlib.sha256(text.encode()).hexdigest() != src["digest"]:
                    raise TopicError("生成期间有来源笔记被修改，请重试。")
        progress("写入飞书并回读核对")
        link = topic_feishu.publish(folder, title, url, old.read_text(encoding="utf-8"), output.read_text(encoding="utf-8"))
        topic_feishu.store(folder.parent / "published.json", {
            "title": title, "url": link, "sources": sorted(group["covered"].union(group["new"])), "run": folder.name,
        })
        path.unlink(missing_ok=True)
    except Exception as exc:
        logging.exception("Topic generation failed at %s", folder.name)
        message = str(exc) if isinstance(exc, TopicError) else f'{activity_label(group["new"][0])}失败，请检查本机登录和网络后重试。'
        topic_feishu.store(path, {**request, "error": message})
    finally:
        with _LOCK:
            _active.pop(title, None)
