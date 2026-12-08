"""Exporting with the user's own identity (lark-cli) keeps the note whole.

Requirements, from the user's side:

- The note's screenshots show up in the Feishu document, each where the note
  put it, not as broken images pointing at this computer.
- A screenshot that fails to upload does not lose the document; the user is
  told how many did not make it.
- A command that succeeded is never reported as failed because lark-cli
  printed progress text around its JSON; a command that failed says why, in
  lark-cli's own words.

No real lark-cli runs here: a fake runner stands in for ``subprocess.run``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import backend.core.lark_cli_exporter as cli
import backend.core.lark_cli_run as lark_cli_run
from backend.core.local_error_diagnostics import diagnose_error

TASK = "task-1"
DOC_ID = "doxcnNEW123"
DOC_URL = "https://example.feishu.cn/wiki/wikNODE"


def _frames(tmp_path: Path, *names: str) -> Path:
    root = tmp_path / "artifacts"
    frames = root / TASK / "frames"
    frames.mkdir(parents=True)
    for name in names:
        (frames / name).write_bytes(b"\xff\xd8 jpeg")
    return root


def _frame_src(name: str) -> str:
    return f"/jobs/{TASK}/artifacts/frame?file={name}"


def _ok(data: dict, *, prefix: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], 0, prefix + json.dumps({"ok": True, "identity": "user", "data": data}), "")


def _fail(error: dict, code: int = 1) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, "", json.dumps({"ok": False, "identity": "user", "error": error}))


class FakeCli:
    def __init__(self, *, create=None, insert=None, outline="", replace=None):
        self.calls: list[dict] = []
        self._create = create or (lambda: _ok({"document": {"document_id": DOC_ID, "url": DOC_URL, "revision_id": 3}}))
        self._insert = insert or (lambda call: _ok({"document_id": DOC_ID, "block_id": "blk1", "file_token": "file1"}))
        self._outline = outline
        self._replace = replace or (lambda call: _ok({"document": {"revision_id": 9}, "result": "success"}))

    def __call__(self, cmd, **kwargs):
        call = {"cmd": list(cmd), "input": kwargs.get("input"), "cwd": kwargs.get("cwd")}
        self.calls.append(call)
        if cmd[1:3] == ["docs", "+create"]:
            return self._create()
        if cmd[1:3] == ["docs", "+media-insert"]:
            return self._insert(call)
        if cmd[1:3] == ["drive", "metas"]:
            return _ok({"metas": [{"doc_token": DOC_ID, "latest_modify_time": "1700000000"}]})
        if cmd[1:3] == ["docs", "+fetch"]:
            return _ok({"document": {"document_id": DOC_ID, "revision_id": 5, "content": self._outline}})
        if cmd[1:3] == ["docs", "+update"]:
            return self._replace(call)
        raise AssertionError(f"unexpected command {cmd}")

    def of(self, verb: str) -> list[dict]:
        return [c for c in self.calls if c["cmd"][2] == verb]


def _flag(cmd: list[str], name: str) -> str:
    return cmd[cmd.index(name) + 1]


@pytest.fixture(autouse=True)
def _cli_on_path(monkeypatch):
    monkeypatch.setattr(lark_cli_run, "_resolve_lark_cli_bin", lambda explicit=None: "/usr/local/bin/lark-cli")


def _export(markdown: str, runner: FakeCli, artifact_root: Path | None) -> dict:
    return cli.export_markdown_via_lark_cli(
        "笔记", markdown, task_id=TASK, artifact_root=artifact_root, runner=runner
    )


# ── pictures ────────────────────────────────────────────────────────────────

def test_each_local_screenshot_is_uploaded_right_above_its_own_caption(tmp_path):
    root = _frames(tmp_path, "note_0090.jpg", "note_0120.jpg")
    note = (
        "# 标题\n\n第一段。\n"
        f"![架构图]({_frame_src('note_0090.jpg')})\n"
        "第二段。\n\n"
        f"![]({_frame_src('note_0120.jpg')})\n"
    )
    runner = FakeCli()

    result = _export(note, runner, root)

    created = runner.of("+create")[0]
    sent = created["input"]
    assert "/jobs/" not in sent, "no image may point at this computer"

    inserts = runner.of("+media-insert")
    markers = [_flag(c["cmd"], "--selection-with-ellipsis") for c in inserts]
    # Each picture is placed by a marker standing right before its own caption,
    # in a paragraph of its own where the picture was; the marker goes after.
    assert f"\n\n{markers[0]}图 1：架构图\n\n" in sent
    assert f"\n\n{markers[1]}图 2：截图" in sent
    removed = [_flag(c["cmd"], "--pattern") for c in runner.of("+update") if _flag(c["cmd"], "--content") == ""]
    assert removed == markers
    for call, name in zip(inserts, ["note_0090.jpg", "note_0120.jpg"]):
        assert _flag(call["cmd"], "--doc") == DOC_ID, "media-insert needs the document id, not the wiki link"
        assert _flag(call["cmd"], "--file") == name, "lark-cli only accepts a relative file path"
        assert Path(call["cwd"]) == root / TASK / "frames"
        assert "--before" in call["cmd"] and _flag(call["cmd"], "--as") == "user"

    assert result["url"] == DOC_URL
    assert result["image_count"] == 2
    assert result["image_upload_count"] == 2
    assert result["image_upload_errors"] == []


def test_captions_stay_unique_so_each_picture_finds_its_own_place(tmp_path):
    names = [f"note_{i:04d}.jpg" for i in range(1, 12)]
    root = _frames(tmp_path, *names)
    note = "\n\n".join(f"![同一个说明]({_frame_src(n)})" for n in names)
    runner = FakeCli()

    _export(note, runner, root)

    captions = [_flag(c["cmd"], "--selection-with-ellipsis") for c in runner.of("+media-insert")]
    assert len(captions) == len(set(captions)) == 11
    for caption in captions:
        others = [c for c in captions if c != caption]
        assert not any(caption in other for other in others), "one caption must not match inside another"


def test_a_failed_picture_does_not_fail_the_export_and_is_counted(tmp_path):
    root = _frames(tmp_path, "a.jpg", "b.jpg")
    note = f"![甲]({_frame_src('a.jpg')})\n\n![乙]({_frame_src('b.jpg')})"

    def insert(call):
        if _flag(call["cmd"], "--file") == "b.jpg":
            return _fail({"type": "api_error", "message": "upload failed"})
        return _ok({"block_id": "blk"})

    result = _export(note, FakeCli(insert=insert), root)

    assert result["ok"] is True and result["url"] == DOC_URL
    assert result["image_count"] == 2
    assert result["image_upload_count"] == 1
    assert result["image_upload_errors"] == [_frame_src("b.jpg")]


def test_a_screenshot_whose_file_is_gone_is_named_in_text_and_counted_as_not_uploaded(tmp_path):
    root = _frames(tmp_path)
    runner = FakeCli()

    result = _export(f"![流程图]({_frame_src('missing.jpg')})", runner, root)

    assert "图 1：流程图（截图没有传上去）" in runner.of("+create")[0]["input"]
    assert runner.of("+media-insert") == []
    assert (result["image_count"], result["image_upload_count"]) == (1, 0)


def test_web_images_are_left_for_feishu_to_fetch(tmp_path):
    runner = FakeCli()

    result = _export("![logo](https://example.com/logo.png)", runner, None)

    assert "![logo](https://example.com/logo.png)" in runner.of("+create")[0]["input"]
    assert runner.of("+media-insert") == []
    assert result["image_count"] == 0


def test_an_image_inside_a_code_block_is_code_not_a_picture(tmp_path):
    root = _frames(tmp_path, "a.jpg")
    note = f"```\n![甲]({_frame_src('a.jpg')})\n```"
    runner = FakeCli()

    _export(note, runner, root)

    assert runner.of("+media-insert") == []


# ── the create command ──────────────────────────────────────────────────────

def test_the_note_goes_to_my_library_as_markdown_on_stdin(tmp_path):
    runner = FakeCli()

    _export("# 标题\n\n内容", runner, None)

    cmd = runner.of("+create")[0]["cmd"]
    assert _flag(cmd, "--doc-format") == "markdown"
    assert _flag(cmd, "--content") == "-", "the note goes on stdin, not as one huge argument"
    assert _flag(cmd, "--parent-position") == "my_library"
    assert _flag(cmd, "--title") == "笔记"
    assert _flag(cmd, "--as") == "user"
    assert "--markdown" not in cmd and "--wiki-space" not in cmd, "lark-cli removed these v1 flags"
    assert "内容" in runner.of("+create")[0]["input"]


# ── reading what lark-cli printed ───────────────────────────────────────────

def test_progress_lines_before_the_json_do_not_turn_success_into_failure():
    runner = FakeCli(create=lambda: _ok(
        {"document": {"document_id": DOC_ID, "url": DOC_URL}},
        prefix="[1/2] uploading...\n[2/2] creating {doc}\n",
    ))

    result = _export("内容", runner, None)

    assert result["url"] == DOC_URL


def test_a_failure_carries_lark_clis_own_words():
    runner = FakeCli(create=lambda: _fail({
        "type": "authorization",
        "subtype": "missing_scope",
        "code": 99991679,
        "message": "用户未授权：缺少 wiki:node:create 权限",
        "hint": "lark-cli auth login --scope wiki:node:create",
        "missing_scopes": ["wiki:node:create"],
    }))

    with pytest.raises(cli.LarkCliError) as caught:
        _export("内容", runner, None)

    diagnosis = diagnose_error(caught.value)
    assert diagnosis["code"] == "feishu_missing_scope"
    assert "用户未授权" in diagnosis["detail"], "lark-cli's Chinese message is passed through"
    assert 'lark-cli auth login --scope "wiki:node:create"' in diagnosis["next_action"]


def test_unreadable_output_on_failure_keeps_the_raw_tail():
    runner = FakeCli(create=lambda: subprocess.CompletedProcess([], 2, "", "panic: something broke at step 3"))

    with pytest.raises(cli.LarkCliError) as caught:
        _export("内容", runner, None)

    assert "panic: something broke at step 3" in str(caught.value)
    assert "退出码 2" in str(caught.value)


def test_success_without_a_link_says_the_document_may_exist():
    runner = FakeCli(create=lambda: _ok({"document": {"document_id": DOC_ID}}))

    with pytest.raises(cli.LarkCliError) as caught:
        _export("内容", runner, None)

    assert "我的文档库" in str(caught.value)


def test_missing_lark_cli_is_reported_as_not_installed(monkeypatch):
    monkeypatch.setattr(lark_cli_run, "_resolve_lark_cli_bin", lambda explicit=None: None)

    with pytest.raises(cli.LarkCliError) as caught:
        cli.export_markdown_via_lark_cli("笔记", "内容", runner=FakeCli())

    assert diagnose_error(caught.value)["code"] == "lark_cli_not_installed"


def test_a_login_expiry_code_is_the_local_login_not_the_app_secret():
    """99991663 also appears when this computer's lark-cli login expires; with no
    lark-cli auth login hint it still means "sign in again", not "replace the
    app secret" (the app-credentials rule also matches that code)."""
    raw = "lark-cli 失败 [type=auth code=99991663]：登录已过期，请重新登录"

    assert diagnose_error(raw)["code"] == "lark_cli_login_required"


# ── is lark-cli ready to be the default ─────────────────────────────────────

def _status(user: dict, prefix: str = "") -> object:
    body = prefix + json.dumps({"identities": {"user": user}})
    return lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, body, "")


def test_lark_cli_counts_as_ready_only_with_a_signed_in_user(monkeypatch):
    monkeypatch.setattr(lark_cli_run, "_resolve_lark_cli_bin", lambda explicit=None: "/usr/local/bin/lark-cli")
    assert cli.lark_cli_ready(runner=_status({"available": True, "tokenStatus": "valid"})) is True
    assert cli.lark_cli_ready(runner=_status({"available": False}, prefix="checking...\n")) is False


def test_lark_cli_is_not_ready_when_it_is_not_installed(monkeypatch):
    monkeypatch.setattr(lark_cli_run, "_resolve_lark_cli_bin", lambda explicit=None: None)
    assert cli.lark_cli_ready(runner=_status({"available": True})) is False


# ── list numbers ────────────────────────────────────────────────────────────

def test_a_list_item_feishu_restarted_at_one_gets_its_note_number_back(tmp_path):
    """Feishu numbers each run of list items from 1, so a check quote under
    item 2 made item 3 of a synced note show as 1 (owner, 2026-11-05)."""
    note = "# 标题\n\n1. 甲\n2. 乙\n\n   > 核对：乙\n\n3. **Chronicle**：丙\n"
    shown = (
        '<ol><li id="doxA" seq="1" seq-marker="1. ">甲</li><li id="doxB" seq-marker="2. ">乙</li></ol>'
        '<blockquote id="doxQ"><p id="doxP">核对：乙</p></blockquote>'
        '<ol><li id="doxC" seq="1" seq-marker="1. "><b>Chronicle</b>：丙</li></ol>'
    )
    runner = FakeCli(outline=shown)

    _export(note, runner, None)

    replaced = [c["cmd"] for c in runner.of("+update") if _flag(c["cmd"], "--command") == "block_replace"]
    assert len(replaced) == 1, "only the list that restarted is touched"
    assert _flag(replaced[0], "--block-id") == "doxC"
    assert _flag(replaced[0], "--content") == '<ol><li seq="3"><b>Chronicle</b>：丙</li></ol>'


def test_a_note_whose_lists_all_start_at_one_reads_nothing_more(tmp_path):
    runner = FakeCli()

    _export("# 标题\n\n1. 甲\n2. 乙\n", runner, None)

    assert not any("full" in c["cmd"] for c in runner.of("+fetch"))


def test_an_item_that_reads_like_another_list_item_is_left_alone(tmp_path):
    note = "# 标题\n\n1. 同一句\n\n> 引用\n\n2. 同一句\n"
    shown = (
        '<ol><li id="doxA" seq="1" seq-marker="1. ">同一句</li></ol>'
        '<blockquote id="doxQ"><p id="doxP">引用</p></blockquote>'
        '<ol><li id="doxB" seq="1" seq-marker="1. ">同一句</li></ol>'
    )
    runner = FakeCli(outline=shown)

    _export(note, runner, None)

    assert not [c for c in runner.of("+update") if _flag(c["cmd"], "--command") == "block_replace"]


def test_an_item_with_an_ampersand_still_matches_feishus_escaped_text(tmp_path):
    note = "# 标题\n\n1. 甲\n\n> 引用\n\n2. 读 A & B\n"
    shown = (
        '<ol><li id="doxA" seq="1" seq-marker="1. ">甲</li></ol>'
        '<blockquote id="doxQ"><p id="doxP">引用</p></blockquote>'
        '<ol><li id="doxB" seq="1" seq-marker="1. ">读 A &amp; B</li></ol>'
    )
    runner = FakeCli(outline=shown)

    _export(note, runner, None)

    replaced = [c["cmd"] for c in runner.of("+update") if _flag(c["cmd"], "--command") == "block_replace"]
    assert [_flag(c, "--block-id") for c in replaced] == ["doxB"]


def test_an_item_with_angle_brackets_in_its_text_still_matches(tmp_path):
    note = "# 标题\n\n1. 甲\n\n> 引用\n\n2. 保留 > 2 且 < 5 的值\n"
    shown = (
        '<ol><li id="doxA" seq="1" seq-marker="1. ">甲</li></ol>'
        '<blockquote id="doxQ"><p id="doxP">引用</p></blockquote>'
        '<ol><li id="doxB" seq="1" seq-marker="1. ">保留 &gt; 2 且 &lt; 5 的值</li></ol>'
    )
    runner = FakeCli(outline=shown)

    _export(note, runner, None)

    replaced = [c["cmd"] for c in runner.of("+update") if _flag(c["cmd"], "--command") == "block_replace"]
    assert [_flag(c, "--block-id") for c in replaced] == ["doxB"]


def test_an_item_with_an_inline_tag_in_the_note_still_matches(tmp_path):
    note = "# 标题\n\n1. 甲\n\n> 引用\n\n2. <b>重点</b> 和 a < b\n"
    shown = (
        '<ol><li id="doxA" seq="1" seq-marker="1. ">甲</li></ol>'
        '<blockquote id="doxQ"><p id="doxP">引用</p></blockquote>'
        '<ol><li id="doxB" seq="1" seq-marker="1. "><b>重点</b> 和 a &lt; b</li></ol>'
    )
    runner = FakeCli(outline=shown)

    _export(note, runner, None)

    replaced = [c["cmd"] for c in runner.of("+update") if _flag(c["cmd"], "--command") == "block_replace"]
    assert [_flag(c, "--block-id") for c in replaced] == ["doxB"]


def test_no_test_replaces_a_name_on_the_exporter_that_its_own_module_calls():
    """A name the exporter's modules call is replaced where it lives
    (``lark_cli_run._run``, ``lark_cli_images._insert_images``...). The
    exporter keeps ``_run`` and ``_resolve_lark_cli_bin`` only as pass-throughs
    for other modules, so replacing them there would leave every call inside
    the export untouched, and a test could reach the real lark-cli."""
    import ast

    replaceable_on_exporter = {"export_markdown_via_lark_cli"}
    stale = []
    for path in sorted(Path(__file__).parent.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
            if alias.name.endswith("lark_cli_exporter")
        }
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            target = node.args[0]
            if isinstance(target, ast.Name) and target.id in aliases and len(node.args) > 1:
                name = node.args[1].value if isinstance(node.args[1], ast.Constant) else None
            elif isinstance(target, ast.Constant) and str(target.value).startswith("backend.core.lark_cli_exporter."):
                name = str(target.value).rsplit(".", 1)[1]
            else:
                continue
            if ast.unparse(node.func).split(".")[-1] in ("setattr", "patch", "object") \
                    and name not in replaceable_on_exporter:
                stale.append(f"{path.name}:{node.lineno} {name}")
    assert not stale, "replace these on the module that owns them: " + ", ".join(stale)
