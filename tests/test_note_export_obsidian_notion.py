"""A finished note goes to the user's Obsidian vault with its screenshots, or
to a Notion page the user's agent makes with its own Notion connection.

What should hold (task card 2026-12-17-Notion和Obsidian导出):
- Obsidian: written into the vault Obsidian itself lists, never a guess among
  several; the screenshots open from the note; exporting again updates the
  same file and keeps a version changed in the vault first.
- Notion: no token; the agent gets a page in Notion's Markdown with every
  screenshot as a file to upload, and the page it made is recorded on the task.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.core import job_store, notion_export, obsidian_export
from backend.core.local_config import get_preference
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.core.result_artifacts import artifact_target_path

OWNER = {"X-Client-Id": LOCAL_OWNER_ID}


def _task(note: str | None = None) -> str:
    task_id = uuid.uuid4().hex
    frame = artifact_target_path(task_id, "frames/note_0001.jpg")
    frame.write_bytes(b"\xff\xd8\xff")
    note = note if note is not None else (
        "# 最小二乘法\n\n第一段。\n\n"
        f"![公式](/jobs/{task_id}/artifacts/frame?file=note_0001.jpg)\n\n"
        "## 二、推导\n\n见[[#二、推导|第二章]]。\n\n"
        "> [!question] 为什么平方？\n> 因为可导。\n"
    )
    job_store.upsert_job(task_id=task_id, status="completed", client_id=LOCAL_OWNER_ID,
                         source_filename="lecture.mp4",
                         metadata={"video_source_url": f"https://example.com/export-test/{task_id}"},
                         result={"task_id": task_id, "summary_markdown": note, "audio_duration_seconds": 754})
    return task_id


@pytest.fixture
def obsidian_lists(monkeypatch, tmp_path):
    """Obsidian's own list of vaults, as obsidian.json keeps it."""
    def make(*names: str) -> list[Path]:
        vaults = []
        listed = {}
        for n, name in enumerate(names):
            vault = tmp_path / name
            (vault / ".obsidian").mkdir(parents=True, exist_ok=True)
            vaults.append(vault)
            listed[f"id{n}"] = {"path": str(vault), "ts": 1000 + n}
        config = tmp_path / "obsidian.json"
        config.write_text(json.dumps({"vaults": listed}), encoding="utf-8")
        monkeypatch.setenv(obsidian_export.CONFIG_ENV, str(config))
        return vaults
    return make


def _app():
    from backend.local_main import create_local_app

    return create_local_app()


# ── Obsidian ────────────────────────────────────────────────────────────────

def test_the_only_vault_gets_the_note_and_its_screenshot(obsidian_lists):
    (vault,) = obsidian_lists("学习")
    task_id = _task()

    done = obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID, page_url="http://127.0.0.1:8000/editor?task=x")

    md = Path(done["note_path"])
    assert md.parent == vault / "FluentFlow" and md.name == "最小二乘法.md"
    text = md.read_text(encoding="utf-8")
    assert text.startswith("---\n") and f'fluentflow_task: "{task_id}"' in text
    assert f'source: "https://example.com/export-test/{task_id}"' in text and 'duration: "12:34"' in text
    assert "fluentflow: \"http://127.0.0.1:8000/editor?task=x\"" in text
    # The screenshot is a file in the vault, linked from where the note sits.
    link = f"附件/{task_id[:8]}/note_0001.jpg"
    assert f"![公式]({link})" in text
    assert (md.parent / link).is_file()
    # Obsidian's own syntax stays as it is: it reads it.
    assert "[[#二、推导|第二章]]" in text and "> [!question] 为什么平方？" in text
    assert done["obsidian_uri"].startswith("obsidian://open?path=")


def test_several_vaults_and_no_choice_asks_and_then_remembers(obsidian_lists):
    work, study = obsidian_lists("项目文档", "学习")
    task_id = _task()

    with pytest.raises(obsidian_export.ObsidianExportError) as asked:
        obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)
    assert asked.value.code == "choose_vault"
    assert [v["name"] for v in asked.value.details["vaults"]] == ["学习", "项目文档"], "most recently opened first"
    assert not (work / "FluentFlow").exists() and not (study / "FluentFlow").exists()

    obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID, vault=str(study))
    assert get_preference("obsidian_vault") == str(study.resolve())
    again = obsidian_export.export(_task(), client_id=LOCAL_OWNER_ID)
    assert Path(again["note_path"]).parent == study.resolve() / "FluentFlow"


def test_a_folder_that_is_not_a_vault_is_refused(obsidian_lists, tmp_path):
    obsidian_lists("学习", "工作")
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(obsidian_export.ObsidianExportError) as refused:
        obsidian_export.export(_task(), client_id=LOCAL_OWNER_ID, vault=str(plain))
    assert refused.value.code == "not_a_vault"


def test_exporting_again_updates_the_same_file_and_keeps_an_edit_made_in_the_vault(obsidian_lists):
    obsidian_lists("学习")
    task_id = _task()
    first = Path(obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)["note_path"])
    first.write_text(first.read_text(encoding="utf-8") + "\n我在 Obsidian 里加的一句。\n", encoding="utf-8")

    job = job_store.get_job(task_id)
    job_store.save_result_changes(task_id, job["result"], {
        **job["result"], "summary_markdown": "# 最小二乘法（改了标题）\n\n新正文。\n"})
    second = obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)

    assert Path(second["note_path"]) == first, "a renamed note still updates its file"
    assert "新正文" in first.read_text(encoding="utf-8")
    kept = Path(second["kept_vault_version"])
    assert "我在 Obsidian 里加的一句" in kept.read_text(encoding="utf-8")
    assert "FluentFlow" not in kept.parts[-4:], "the kept version is not left in the vault"


def test_a_note_of_another_task_with_the_same_title_is_not_written_over(obsidian_lists):
    obsidian_lists("学习")
    one = Path(obsidian_export.export(_task(), client_id=LOCAL_OWNER_ID)["note_path"])
    two = Path(obsidian_export.export(_task(), client_id=LOCAL_OWNER_ID)["note_path"])
    assert one != two and two.name == "最小二乘法-2.md" and one.is_file()


def test_a_note_it_cannot_read_is_not_written_over(obsidian_lists):
    obsidian_lists("学习")
    task_id = _task()
    note = Path(obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)["note_path"])
    note.write_text("用户改过的内容\n", encoding="utf-8")
    note.chmod(0)
    try:
        if os.access(note, os.R_OK):
            pytest.skip("running as a user who reads any file")
        # Whose note it is cannot be read either, so the export goes to a name of its own.
        again = Path(obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)["note_path"])
        assert again != note
    finally:
        note.chmod(0o644)
    assert note.read_text(encoding="utf-8") == "用户改过的内容\n"


def test_a_renamed_note_whose_old_name_another_task_took_is_not_written_over(obsidian_lists):
    obsidian_lists("学习")
    first = _task()
    path = Path(obsidian_export.export(first, client_id=LOCAL_OWNER_ID)["note_path"])
    path.rename(path.with_name("改了名.md"))
    second = _task()
    assert Path(obsidian_export.export(second, client_id=LOCAL_OWNER_ID)["note_path"]) == path
    again = Path(obsidian_export.export(first, client_id=LOCAL_OWNER_ID)["note_path"])
    assert again != path and f'fluentflow_task: "{second}"' in path.read_text(encoding="utf-8")


def test_a_folder_that_is_not_a_vault_cannot_be_saved_as_the_choice(obsidian_lists, tmp_path):
    from backend.core.local_config import save_preferences

    (vault,) = obsidian_lists("学习")
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError):
        save_preferences({"obsidian_vault": str(plain)})
    save_preferences({"obsidian_vault": str(vault)})
    assert get_preference("obsidian_vault") == str(vault.resolve())


def test_a_chosen_vault_that_is_gone_is_asked_about_again_not_swapped_for_another(obsidian_lists):
    import shutil

    personal, work = obsidian_lists("个人", "工作")
    obsidian_export.export(_task(), client_id=LOCAL_OWNER_ID, vault=str(personal))
    shutil.rmtree(personal)  # an unplugged drive, say
    obsidian_lists("工作")
    with pytest.raises(obsidian_export.ObsidianExportError) as asked:
        obsidian_export.export(_task(), client_id=LOCAL_OWNER_ID)
    assert asked.value.code == "choose_vault" and not (work / "FluentFlow").exists()


def test_a_regenerated_screenshot_replaces_the_old_one_in_the_vault(obsidian_lists):
    obsidian_lists("学习")
    task_id = _task()
    shot = Path(obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)["note_path"]).parent / "附件" / task_id[:8] / "note_0001.jpg"
    artifact_target_path(task_id, "frames/note_0001.jpg").write_bytes(b"\xff\xd8\xffnew")
    obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)
    assert shot.read_bytes() == b"\xff\xd8\xffnew"


def test_a_screenshot_the_user_marked_up_in_the_vault_is_not_lost(obsidian_lists):
    obsidian_lists("学习")
    task_id = _task()
    note = Path(obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)["note_path"])
    shot = note.parent / "附件" / task_id[:8] / "note_0001.jpg"
    shot.write_bytes(b"marked up")

    obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)
    assert shot.read_bytes() == b"marked up", "FluentFlow's picture did not change, so the user's stays"

    artifact_target_path(task_id, "frames/note_0001.jpg").write_bytes(b"\xff\xd8\xffnew")
    obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)
    assert shot.read_bytes() == b"\xff\xd8\xffnew"
    from backend.core.storage_paths import _artifact_storage_dir
    (kept,) = (_artifact_storage_dir() / task_id / "obsidian" / "附件").iterdir()
    assert kept.read_bytes() == b"marked up", "both changed: the user's is kept first"


def test_a_heading_inside_code_is_not_taken_for_the_title():
    task_id = _task("```sh\n# install\n```\n\n# 真标题\n\n正文\n")
    package = notion_export.package(task_id, client_id=LOCAL_OWNER_ID)
    page = Path(package["markdown_path"]).read_text(encoding="utf-8")
    assert package["title"] == "真标题" and "# install" in page and "# 真标题" not in page


def test_no_obsidian_on_the_machine_says_so(obsidian_lists):
    obsidian_lists()
    with pytest.raises(obsidian_export.ObsidianExportError) as refused:
        obsidian_export.export(_task(), client_id=LOCAL_OWNER_ID)
    assert refused.value.code == "no_vault"


def test_the_page_lists_vaults_and_exports(obsidian_lists):
    work, study = obsidian_lists("项目文档", "学习")
    task_id = _task()
    client = TestClient(_app())

    listed = client.get("/obsidian/vaults", headers=OWNER).json()
    assert [v["name"] for v in listed["vaults"]] == ["学习", "项目文档"] and listed["chosen"] == ""
    asked = client.post(f"/jobs/{task_id}/export-obsidian", json={}, headers=OWNER)
    assert asked.status_code == 409 and asked.json()["detail"]["code"] == "choose_vault"
    done = client.post(f"/jobs/{task_id}/export-obsidian", json={"vault": str(study)}, headers=OWNER)
    assert done.status_code == 200 and Path(done.json()["note_path"]).is_file()
    assert client.get("/obsidian/vaults", headers=OWNER).json()["chosen"] == str(study.resolve())


# ── Notion ──────────────────────────────────────────────────────────────────

def test_the_notion_page_lists_each_screenshot_to_upload():
    task_id = _task()
    package = notion_export.package(task_id, client_id=LOCAL_OWNER_ID, page_url="http://127.0.0.1:8000/editor?task=x")

    assert package["title"] == "最小二乘法"
    page = Path(package["markdown_path"]).read_text(encoding="utf-8")
    assert not page.startswith("# "), "Notion keeps the title as the page's property"
    (image,) = package["images"]
    assert image["placeholder"] == "ffimg-1" and Path(image["path"]).is_file()
    assert "\n\n![公式](ffimg-1)\n\n" in page, "an image is a block of its own"
    assert "[[" not in page and "见第二章。" in page
    assert '<callout icon="❓" color="yellow_bg">\n**为什么平方？**\n\n因为可导。\n</callout>' in page
    assert "[在 FluentFlow 里打开](http://127.0.0.1:8000/editor?task=x)" in page
    assert "existing_url" not in package and "notion-create-pages" in package["next_steps"]


def test_a_recorded_notion_page_is_left_alone_and_the_next_export_makes_a_new_one():
    task_id = _task()
    with pytest.raises(notion_export.NotionExportError):
        notion_export.record(task_id, "https://example.com/not-notion", client_id=LOCAL_OWNER_ID)
    with pytest.raises(notion_export.NotionExportError):
        notion_export.record(task_id, "https://notion.so.example.com/x", client_id=LOCAL_OWNER_ID)
    # Every form the Notion connector or the address bar gives counts.
    for url in ("https://www.notion.so/abc123", "https://team.notion.site/abc123"):
        notion_export.record(task_id, url, client_id=LOCAL_OWNER_ID)
    # The address the Notion connector answered with when the page was made (2026-12-17).
    page = "https://app.notion.com/p/0123456789abcdef0123456789abcdef?pvs=204"
    notion_export.record(task_id, page, client_id=LOCAL_OWNER_ID)

    assert job_store.get_job(task_id)["result"]["notion_export"]["url"] == page
    package = notion_export.package(task_id, client_id=LOCAL_OWNER_ID)
    assert package["existing_url"] == page
    # FluentFlow cannot read back what the user added in Notion, so the page is never replaced.
    assert "replace_content" not in package["next_steps"]
    assert "do not change existing_url" in package["next_steps"] and "notion-create-pages" in package["next_steps"]


def test_notion_separates_bare_addresses_from_chinese_prose():
    protected = "[pi.dev/packages](https://pi.dev/packages)和 `pi.dev/packages，例` <https://pi.dev> me@example.com"
    note = f"看pi.dev/packages，画面上写着 @scope/pkg、@amaster.ai。\n{protected}\n> [!note] https://example.org看这里"
    body, _ = notion_export.notion_markdown("t", note)
    assert "看[pi.dev/packages](https://pi.dev/packages)，画面上写着 `@scope/pkg`、`@amaster.ai`。" in body
    assert protected in body
    path, _ = notion_export.notion_markdown("t", "https://example.org/中文，@scope/…、")
    assert "[https://example.org/中文](https://example.org/中文)，`@scope/…`、" in path
    assert "**[https://example.org](https://example.org)看这里**" in body


def test_code_blocks_reach_notion_unchanged():
    body, images = notion_export.notion_markdown("t", "# T\n\n```md\n> [!note] x\n[[#a|b]]\n\n\n\nend\n```\n\n\n\nafter\n")
    assert "> [!note] x\n[[#a|b]]\n\n\n\nend" in body and images == [], "blank lines in code stay as written"
    assert "```\n\nafter" in body, "outside code, blank lines still run together"


def test_screenshots_and_heading_links_inside_a_callout_go_to_notion_too():
    task_id = _task()
    note = f"# T\n\n> [!tip] 看图\n> ![框里](/jobs/{task_id}/artifacts/frame?file=note_0001.jpg)\n> 见[[#二|第二章]]。\n"
    body, images = notion_export.notion_markdown(task_id, note)
    assert [i["placeholder"] for i in images] == ["ffimg-1"]
    assert "![框里](ffimg-1)" in body and "/artifacts/" not in body
    assert "见第二章。" in body and "[[" not in body
    assert body.index("<callout") < body.index("ffimg-1") < body.index("</callout>")


def test_the_agent_route_exports_both(obsidian_lists, monkeypatch):
    (vault,) = obsidian_lists("学习")
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", "tok")
    task_id = _task()
    client = TestClient(_app())
    auth = {"Authorization": "Bearer tok", **OWNER}

    done = client.post(f"/agent/v1/tasks/{task_id}/exports", json={"target": "obsidian"}, headers=auth).json()
    assert done["ok"] and Path(done["note_path"]).parent == vault.resolve() / "FluentFlow"
    assert f"/editor?task={task_id}" in Path(done["note_path"]).read_text(encoding="utf-8")

    package = client.post(f"/agent/v1/tasks/{task_id}/exports", json={"target": "notion"}, headers=auth).json()
    assert package["ok"] and package["images"][0]["placeholder"] == "ffimg-1"
    recorded = client.post(f"/agent/v1/tasks/{task_id}/exports",
                           json={"target": "notion", "notion_url": "https://www.notion.so/p-1"}, headers=auth)
    assert recorded.json()["notion_url"] == "https://www.notion.so/p-1"
    bad = client.post(f"/agent/v1/tasks/{task_id}/exports",
                      json={"target": "notion", "notion_url": "nope"}, headers=auth)
    assert bad.status_code == 409 and bad.json()["detail"]["code"] == "bad_url"


def test_a_test_copy_writes_only_into_a_vault_inside_the_copy(obsidian_lists, monkeypatch, tmp_path):
    from backend.core import test_copy

    (real,) = obsidian_lists("学习")
    task_id = _task()
    monkeypatch.setenv(test_copy.ENV, "1")
    monkeypatch.setenv("FLUENTFLOW_DATA_DIR", str(tmp_path / "copy"))
    with pytest.raises(obsidian_export.ObsidianExportError) as refused:
        obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID)
    assert refused.value.code == "outside_copy" and not (real / "FluentFlow").exists()
    inside = tmp_path / "copy" / "vault"
    (inside / ".obsidian").mkdir(parents=True)
    assert Path(obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID, vault=str(inside))["note_path"]).is_file()

    # A folder in that vault linking out of the copy is refused too.
    linked = tmp_path / "copy" / "linked"
    (linked / ".obsidian").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (linked / "FluentFlow").symlink_to(outside, target_is_directory=True)
    with pytest.raises(obsidian_export.ObsidianExportError) as refused:
        obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID, vault=str(linked))
    assert refused.value.code == "outside_copy" and list(outside.iterdir()) == []

    # So is a screenshot in it linking to a real file.
    real_file = tmp_path / "real.jpg"
    real_file.write_bytes(b"real")
    shots = inside / "FluentFlow" / "附件" / task_id[:8]
    (shots / "note_0001.jpg").unlink()
    (shots / "note_0001.jpg").symlink_to(real_file)
    artifact_target_path(task_id, "frames/note_0001.jpg").write_bytes(b"\xff\xd8\xffnew")
    with pytest.raises(obsidian_export.ObsidianExportError) as refused:
        obsidian_export.export(task_id, client_id=LOCAL_OWNER_ID, vault=str(inside))
    assert refused.value.code == "outside_copy" and real_file.read_bytes() == b"real"


def test_a_vault_entry_with_no_path_is_not_the_working_folder(monkeypatch, tmp_path):
    config = tmp_path / "obsidian.json"
    config.write_text(json.dumps({"vaults": {"a": {"path": ""}, "b": {"ts": 1}, "c": {"path": "relative"}}}), encoding="utf-8")
    monkeypatch.setenv(obsidian_export.CONFIG_ENV, str(config))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "relative").mkdir()
    assert obsidian_export.vaults() == []
