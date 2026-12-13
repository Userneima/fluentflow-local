"""Append approved increments without replacing any existing Feishu blocks."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from backend.core import lark_cli_images, lark_cli_run, test_copy
from backend.core.topic_writing import TopicError


def store(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _run(*args, text=None):
    if test_copy.enabled():
        raise TopicError(test_copy.NO_FEISHU)
    binary = lark_cli_run._resolve_lark_cli_bin()
    if not binary:
        raise TopicError("请先安装并登录飞书 CLI。")
    return lark_cli_run._run(subprocess.run, [binary, *args, "--as", "user"], timeout=150, input_text=text)


def _document(url):
    parsed = urlsplit(url)
    match = re.fullmatch(r"/docx/([a-zA-Z0-9]+)/?", parsed.path)
    if not (match and parsed.scheme == "https" and (parsed.hostname or "").endswith(".feishu.cn")):
        raise TopicError("请先核对总笔记的飞书文档地址。")
    return match[1]


def _library():
    listing = _run("wiki", "+node-list", "--space-id", "my_library", "--page-all")
    nodes = listing.get("nodes", listing.get("items"))
    if not isinstance(nodes, list) or listing.get("has_more"):
        raise TopicError("飞书文档库未读全，未重新发送。请重试核对。")
    return nodes


def current(url):
    if not url:
        if not lark_cli_run.lark_cli_ready():
            raise TopicError("请先登录飞书 CLI，再生成总笔记。")
        return ""
    key = _document(url)
    node = _run("wiki", "+node-get", "--obj-type", "docx", "--node-token", key)
    node = node.get("node", node)
    space = _run("wiki", "spaces", "get", "--params", json.dumps({"space_id": node["space_id"]}))
    if space.get("space", {}).get("space_type") != "my_library" or node.get("obj_token") != key:
        raise TopicError("总笔记不在当前账号的「我的文档库」，未写入。")
    return _read(key)


def _read(key):
    data = _run("docs", "+fetch", "--doc", key, "--doc-format", "markdown")
    doc = data.get("document", data)
    if not doc.get("content") or doc.get("has_more") or data.get("has_more"):
        raise TopicError("没有读到完整飞书文档，已暂停。")
    return doc["content"]


def check_receipt(folder: Path, title: str, url: str, previous: str) -> dict | None:
    """Recover a completed write, or ask again before allowing an absent write."""
    receipt = folder / "delivery.json"
    state = json.loads(receipt.read_text(encoding="utf-8"))
    marker = f"整理批次 {folder.name}"
    if not state.get("url"):
        for node in _library():
            if node.get("title") == f"{title}｜短视频总笔记" and node.get("obj_type") == "docx":
                key = node["obj_token"]
                if marker not in _read(key):
                    raise TopicError("飞书有同名文档但批次不符，请核对文档，未重复新建。")
                state["url"] = f"https://my.feishu.cn/docx/{key}"
                store(receipt, state)
                break
    if state.get("url"):
        content = current(state["url"])
        if marker in content:
            return state
        if not url or content != previous:
            raise TopicError("飞书文档已变化但未找到本次批次，请先核对文档。")
    if not state.get("absent"):
        store(receipt, {**state, "absent": True})
        raise TopicError("未查到上次写入。请核对飞书账号和文档，确认未写入后再点重试，系统会再次核对并重新生成。")
    return None


def publish(folder: Path, title: str, url: str, previous: str, markdown: str) -> str:
    if test_copy.enabled():
        raise TopicError(test_copy.NO_FEISHU)
    receipt = folder / "delivery.json"
    stamp = folder.name
    marker = f"整理批次 {stamp}"
    body, pending, missing = lark_cli_images._prepare_images(
        markdown, task_id=stamp, artifact_root=folder.parent, push=stamp,
    )
    if missing:
        raise TopicError("有截图无法读取，未写入飞书。")
    doc_title = f"{title}｜短视频总笔记"
    if "⟦FFIMG-" in previous:
        raise TopicError("原文有尚未完成的配图，请先核对飞书文档。")
    if receipt.exists():
        state = check_receipt(folder, title, url, previous)
        if not state:
            raise TopicError("未查到上次写入，请重新确认。")
    else:
        if url and current(url) != previous:
            raise TopicError("生成期间飞书原文有修改，未追加。请按最新内容重试。")
        state = {"url": url, "pictures": lark_cli_images.first_push(stamp, pending, [])}
        store(receipt, state)
        content = f"{body}\n\n{marker}"
        try:
            if url:
                _run("docs", "+update", "--doc", _document(url), "--command", "append",
                     "--doc-format", "markdown", "--content", "-", text="\n\n" + content)
            else:
                created = _run("docs", "+create", "--title", doc_title, "--parent-position", "my_library",
                               "--doc-format", "markdown", "--content", "-", text=content)
                doc = created.get("document") or created
                state["url"] = doc.get("url") or doc.get("doc_url") or created.get("url")
                if not state["url"]:
                    raise TopicError("飞书未返回新文档地址，请重试核对整理批次。")
                store(receipt, state)
        except lark_cli_run.LarkCliError as exc:
            # Only a clear refusal can be sent again without checking for a receipt.
            if any(code in str(exc) for code in ("type=validation", "type=authentication", "type=permission")):
                receipt.unlink(missing_ok=True)
            raise
    key = _document(state["url"])
    if pending:
        images, errors, *_ = lark_cli_images.resume_pictures(
            subprocess.run, lark_cli_run._resolve_lark_cli_bin(), key, markdown, state["pictures"],
            lark_cli_images.recorded_pictures(state["pictures"], []),
            task_id=stamp, artifact_root=folder.parent, save=lambda: store(receipt, state),
        )
        if errors or len(images) < len(pending):
            raise TopicError("正文已写入，部分配图未完成。请重试补图。")
    readback = _read(key)
    if marker not in readback or f"⟦FFIMG-{stamp}-" in readback:
        raise TopicError("飞书回读未完成，请重试核对。")
    return state["url"]
