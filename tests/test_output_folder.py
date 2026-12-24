"""Every output of a recording from the user's folder lands in one folder beside it.

Requirements (owner, 2026-10-14):
1. A recording the user pointed at gets a folder named after it, beside it; the
   original is not moved. Outside: the cut video and the PDF note. In 过程文件:
   the note as markdown with its screenshots, the transcript, the subtitles and
   the cut list.
2. Filled as the work goes; the note's md and PDF are refreshed when the note
   changes afterwards, and only then.
3. Processing the same recording again never overwrites the earlier folder: the
   new task gets the next free name.
4. Uploads get no folder. A video downloaded from a link gets one under
   ~/Movies/FluentFlow/ named after the video, with the downloaded original in
   it beside the cut and the note (2026-10-15); a second download of the same
   title gets the next free name; a link served as subtitles only gets none.
5. A folder that cannot be written does not fail the task; the reason is kept.
6. A folder scan skips the videos this produces.
"""

from __future__ import annotations

import uuid
import sys
from pathlib import Path

import pytest

from backend.core import job_store, local_folder_intake, note_pdf, output_folder
from backend.core.result_artifacts import _attach_result_artifacts
from backend.core.storage_paths import _artifact_storage_dir, _source_storage_dir


@pytest.fixture
def pdfs(monkeypatch):
    """Stands in for the browser: writes a file and records each export."""
    calls: list[dict] = []

    def export(task_id, *, client_id=None, output_dir=None, filename=None):
        calls.append({"task_id": task_id, "output_dir": output_dir, "filename": filename})
        path = Path(output_dir) / f"{filename}.pdf"
        path.write_bytes(b"%PDF fake")
        return {"task_id": task_id, "pdf_path": str(path), "html_path": None}

    monkeypatch.setattr(note_pdf, "export_pdf", export)
    return calls


def _recording(tmp_path: Path, name: str = "week-8.mov") -> Path:
    folder = tmp_path / "lectures"
    folder.mkdir(exist_ok=True)
    source = folder / name
    source.write_bytes(b"original")
    return source


def _task(source: Path | None, note: str = "") -> str:
    task_id = f"of-{uuid.uuid4().hex[:8]}"
    frames = _artifact_storage_dir() / task_id / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    (frames / "ts_0130_1.jpg").write_bytes(b"jpeg")
    result = _attach_result_artifacts(task_id, {
        "filename": source.name if source else "upload.mov",
        "display_title": source.stem if source else "upload",
        "transcript_text": "第一句。第二句。",
        "raw_segments": [{"start": 0.0, "end": 2.0, "text": "第一句。"}, {"start": 2.0, "end": 4.0, "text": "第二句。"}],
        "summary_markdown": note,
        "summary_status": "completed" if note else "skipped",
    })
    cut_list = _artifact_storage_dir() / task_id / "debreath" / "x_cut_list.json"
    cut_list.parent.mkdir(parents=True, exist_ok=True)
    cut_list.write_text("{}", encoding="utf-8")
    result["artifacts"]["debreath_cut_list"] = {"kind": "debreath_cut_list", "filename": "debreath/x_cut_list.json"}
    metadata = {"folder_intake": {"chosen_with": "folder_path", "original_path": str(source)}} if source else {}
    job_store.upsert_job(task_id=task_id, status="completed", result=result, metadata=metadata)
    return task_id


NOTE = "# 第八周\n\n要点。\n\n![画面](/jobs/{task}/artifacts/frame?file=ts_0130_1.jpg)\n"


def test_everything_lands_in_one_folder_beside_the_recording(tmp_path, pdfs):
    source = _recording(tmp_path)
    task = _task(source)
    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "summary_markdown": NOTE.format(task=task)})

    record = output_folder.sync(task)

    folder = source.parent / "week-8"
    process = folder / "过程文件"
    assert record["path"] == str(folder) and record["error"] is None
    assert (folder / "week-8_笔记.pdf").is_file()
    assert (process / "week-8.txt").read_text(encoding="utf-8").startswith("第一句")
    assert (process / "week-8.srt").is_file()
    assert (process / "week-8_剪辑表.json").is_file()
    # The markdown note sits beside the PDF (owner, 2026-10-18) and shows its
    # screenshots from 过程文件; no copy is left inside 过程文件.
    note = (folder / "week-8_笔记.md").read_text(encoding="utf-8")
    assert "](过程文件/截图/ts_0130_1.jpg)" in note, "the markdown shows its screenshot from beside the PDF"
    assert not (process / "week-8_笔记.md").exists()
    assert record["md_path"] == str(folder / "week-8_笔记.md") and "Obsidian" in record["md_hint"]
    assert (process / "截图" / "ts_0130_1.jpg").read_bytes() == b"jpeg"
    assert source.read_bytes() == b"original" and source.parent == tmp_path / "lectures"
    assert job_store.get_job(task)["result"]["output_folder"]["path"] == str(folder)


def test_the_note_is_refreshed_when_it_changes_and_only_then(tmp_path, pdfs):
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n第一版。\n")
    output_folder.sync(task)
    output_folder.sync(task)
    assert len(pdfs) == 1, "an unchanged note is not exported again"

    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "summary_markdown": "# 第八周\n\n改过的版本。\n"})
    output_folder.sync(task)

    assert len(pdfs) == 2
    md = source.parent / "week-8" / "week-8_笔记.md"
    assert "改过的版本" in md.read_text(encoding="utf-8")


def test_a_failed_pdf_export_is_retried_and_the_old_pdf_is_not_listed_as_current(tmp_path, pdfs, monkeypatch):
    """Requirement: when the PDF of a changed note could not be made, the old
    PDF left in the folder is not recorded as the current one, and the next
    refresh exports it again even though the note has not changed since
    (review, 2026-11-14: the new note's fingerprint was recorded anyway, so the
    stale PDF stayed and was listed as current for good)."""
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n第一版。\n")
    output_folder.sync(task)
    working = note_pdf.export_pdf
    failed: list[str] = []

    def broken(task_id, **kwargs):
        failed.append(task_id)
        raise RuntimeError("browser gone")

    monkeypatch.setattr(note_pdf, "export_pdf", broken)
    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "summary_markdown": "# 第八周\n\n第二版。\n"})
    record = output_folder.sync(task)
    assert failed and record["pdf_path"] is None and record["pdf_error"]

    monkeypatch.setattr(note_pdf, "export_pdf", working)
    exports_before = len(pdfs)
    record = output_folder.sync(task)  # nothing changed since the failure

    assert len(pdfs) == exports_before + 1, "the PDF that failed is exported again"
    assert record["pdf_error"] is None
    assert record["pdf_path"] == str(source.parent / "week-8" / "week-8_笔记.pdf")


def test_a_stale_pdf_recorded_before_the_fix_is_exported_again(tmp_path, pdfs):
    """A folder whose PDF failed before 2026-11-14 holds the old PDF under the
    new note's digest, with no record of which note the PDF came from: a PDF
    no newer than the md is exported again; one made after it is left alone."""
    import os

    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n第一版。\n")
    output_folder.sync(task)
    folder = source.parent / "week-8"
    pdf, md = folder / "week-8_笔记.pdf", folder / "week-8_笔记.md"

    def as_before_the_fix() -> None:
        result = job_store.get_job(task)["result"]
        record = {k: v for k, v in result["output_folder"].items() if k != "pdf_digest"}
        job_store.update_job_result(task, {**result, "output_folder": record})

    as_before_the_fix()
    exports = len(pdfs)
    output_folder.sync(task)
    assert len(pdfs) == exports, "a PDF made after the md is current"

    as_before_the_fix()
    os.utime(pdf, (md.stat().st_mtime - 60, md.stat().st_mtime - 60))
    output_folder.sync(task)
    assert len(pdfs) == exports + 1, "a PDF older than the md is exported again"

    # A disk that keeps coarse times can give the stale PDF the md's time.
    as_before_the_fix()
    os.utime(pdf, (md.stat().st_mtime, md.stat().st_mtime))
    output_folder.sync(task)
    assert len(pdfs) == exports + 2, "a PDF no newer than the md is exported again"


def test_a_note_saved_later_schedules_a_refresh(tmp_path, pdfs, monkeypatch):
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n第一版。\n")
    output_folder.sync(task)
    scheduled: list[str] = []
    monkeypatch.setattr(output_folder, "schedule_sync_when_quiet", scheduled.append)

    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "summary_markdown": "# 第八周\n\n编辑器里改的。\n"})

    assert scheduled == [task]


def test_subtitles_saved_later_schedule_a_refresh_and_saves_that_change_nothing_do_not(tmp_path, pdfs, monkeypatch):
    """Review 2026-10-16: subtitles saved in the editor reached the page and
    the download but not the folder beside the recording."""
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n第一版。\n")
    output_folder.sync(task)
    scheduled: list[str] = []
    monkeypatch.setattr(output_folder, "schedule_sync_when_quiet", scheduled.append)

    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "transcript_text": "改过的字幕"})
    assert scheduled == [task]

    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "stt_elapsed_seconds": 3})
    assert scheduled == [task], "a save that leaves the folder's contents alone does not refresh it"


def test_a_second_task_on_the_same_recording_gets_its_own_folder(tmp_path, pdfs):
    source = _recording(tmp_path)
    first = _task(source, note="# 第一次\n")
    second = _task(source, note="# 第二次\n")

    output_folder.sync(first)
    output_folder.sync(second)
    output_folder.sync(first)

    assert "第一次" in (source.parent / "week-8" / "week-8_笔记.md").read_text(encoding="utf-8")
    assert "第二次" in (source.parent / "week-8 (2)" / "week-8_笔记.md").read_text(encoding="utf-8")
    assert not (source.parent / "week-8 (3)").exists(), "a task keeps finding its own folder"


def test_a_folder_the_user_made_is_not_taken_over(tmp_path, pdfs):
    source = _recording(tmp_path)
    mine = source.parent / "week-8"
    mine.mkdir()
    (mine / "我的笔记.txt").write_text("别动", encoding="utf-8")
    task = _task(source, note="# 第八周\n")

    record = output_folder.sync(task)

    assert record["path"] == str(source.parent / "week-8 (2)")
    assert sorted(p.name for p in mine.iterdir()) == ["我的笔记.txt"]


def test_an_upload_gets_no_folder(tmp_path, pdfs):
    task = _task(None, note="# 上传的\n")

    assert output_folder.sync(task) is None
    assert pdfs == []


def test_a_folder_that_cannot_be_written_is_reported_not_raised(tmp_path, pdfs, monkeypatch):
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n")

    def refuse(*_a, **_k):
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(output_folder, "place", refuse)

    record = output_folder.sync(task)

    assert "Operation not permitted" in record["error"]
    assert job_store.get_job(task)["status"] == "completed"


def test_a_folder_scan_skips_the_videos_it_produces(tmp_path):
    source = _recording(tmp_path)
    (source.parent / "week-8_去气口.mp4").write_bytes(b"cut")
    (source.parent / "week-8_压缩.mp4").write_bytes(b"small")

    listing = local_folder_intake.list_media(source.parent)

    assert [p.name for p in listing.files] == ["week-8.mov"]


def _inside_its_own_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "lectures" / "week-8"
    folder.mkdir(parents=True)
    source = folder / "week-8.mov"
    source.write_bytes(b"original")
    return source


def test_a_recording_moved_into_its_folder_gets_no_folder_inside_it(tmp_path, pdfs):
    """Requirement (2026-10-14): when the user has moved the recording into the
    folder named after it, outputs go into that folder, not a nested one."""
    source = _inside_its_own_folder(tmp_path)
    task = _task(source, note=NOTE.format(task="{task}"))
    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "summary_markdown": NOTE.format(task=task)})

    record = output_folder.sync(task)

    assert record["path"] == str(source.parent)
    assert not (source.parent / "week-8").exists(), "no folder nested inside it"
    assert (source.parent / "week-8_笔记.pdf").is_file()
    assert "](过程文件/截图/ts_0130_1.jpg)" in (source.parent / "week-8_笔记.md").read_text(encoding="utf-8")


def test_a_second_task_in_that_folder_overwrites_nothing(tmp_path, pdfs):
    """Requirement (2026-10-14): processing it again there keeps the earlier
    results; the new files carry (2), with their own screenshots."""
    source = _inside_its_own_folder(tmp_path)
    first = _task(source, note="# 第一次\n")
    second = _task(source, note="# 第二次\n")
    job_store.update_job_result(second, {**job_store.get_job(second)["result"], "summary_markdown": NOTE.format(task=second)})

    output_folder.sync(first)
    output_folder.sync(second)
    output_folder.sync(first)

    process = source.parent / "过程文件"
    assert "第一次" in (source.parent / "week-8_笔记.md").read_text(encoding="utf-8")
    assert "过程文件/截图 (2)/ts_0130_1.jpg" in (source.parent / "week-8_笔记 (2).md").read_text(encoding="utf-8")
    assert (source.parent / "week-8_笔记 (2).pdf").is_file()
    assert (process / "week-8 (2).txt").is_file() and (process / "week-8.txt").is_file()
    assert not (source.parent / "week-8").exists()


def test_a_cut_moved_in_with_the_recording_is_not_replaced(tmp_path, pdfs):
    """A user-made folder with no HourNote marker but an earlier cut in it:
    the new task does not take that file's name."""
    source = _inside_its_own_folder(tmp_path)
    (source.parent / "week-8_去气口.mp4").write_bytes(b"kept")
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(b"new cut")

    state = output_folder.deliver_media("t-moved", source, cut, output_folder.CUT_LABEL)

    assert (source.parent / "week-8_去气口.mp4").read_bytes() == b"kept"
    assert state["delivered_path"] == str(source.parent / "week-8_去气口 (2).mp4")



def _link_task(title: str, source_name: str = "source.mp4", note: str = "") -> str:
    task_id = _task(None, note)
    stored = _source_storage_dir() / task_id
    stored.mkdir(parents=True, exist_ok=True)
    (stored / source_name).write_bytes(b"downloaded video")
    job_store.upsert_job(task_id=task_id, status="completed", metadata={
        "video_source_url": "https://youtu.be/abc", "display_title": title,
    })
    return task_id


def test_a_link_download_gets_a_folder_with_its_original(tmp_path, pdfs, monkeypatch):
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(tmp_path / "FluentFlow"))
    task = _link_task("产品发布会: 第一场", note="# 笔记\n\n要点。\n")

    output_folder.sync(task)

    folder = tmp_path / "FluentFlow" / "产品发布会_ 第一场"
    assert (folder / "产品发布会_ 第一场.mp4").read_bytes() == b"downloaded video"
    assert (folder / "产品发布会_ 第一场_笔记.pdf").is_file()
    assert (folder / "过程文件" / "产品发布会_ 第一场.txt").is_file()
    assert job_store.get_job(task)["result"]["output_folder"]["path"] == str(folder)


def test_a_second_download_with_the_same_title_gets_its_own_folder(tmp_path, pdfs, monkeypatch):
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(tmp_path / "FluentFlow"))
    first, second = _link_task("同名视频"), _link_task("同名视频")

    output_folder.sync(first)
    output_folder.sync(second)
    output_folder.sync(first)

    assert (tmp_path / "FluentFlow" / "同名视频" / "同名视频.mp4").is_file()
    assert (tmp_path / "FluentFlow" / "同名视频 (2)" / "同名视频 (2).mp4").is_file()
    assert not (tmp_path / "FluentFlow" / "同名视频 (3)").exists()


def test_a_link_served_as_subtitles_gets_no_folder(tmp_path, pdfs, monkeypatch):
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(tmp_path / "FluentFlow"))
    task = _link_task("只有字幕", source_name="source.srt")

    assert output_folder.sync(task) is None
    assert not (tmp_path / "FluentFlow" / "只有字幕").exists()



def test_a_link_download_keeps_working_after_fluentflows_copy_is_cleaned_up(tmp_path, pdfs, monkeypatch):
    from backend.core import debreath_job
    from backend.core.storage_paths import _source_storage_dir as stored

    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(tmp_path / "FluentFlow"))
    task = _link_task("会被清理的视频")
    output_folder.sync(task)
    (stored() / task / "source.mp4").unlink()

    kept = tmp_path / "FluentFlow" / "会被清理的视频" / "会被清理的视频.mp4"
    assert kept.read_bytes() == b"downloaded video"
    assert debreath_job.resolve_source(task) == kept
    assert output_folder.sync(task)["path"] == str(kept.parent)



def test_a_link_folder_moved_to_a_new_link_root_keeps_being_updated(tmp_path, pdfs, monkeypatch):
    """Owner, 2026-10-26: link downloads were pointed at his short-video folder
    and the finished folder moved there by hand. Its later updates land in the
    moved folder, and nothing is recreated where it used to be."""
    old_root, new_root = tmp_path / "Movies", tmp_path / "短视频"
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(old_root))
    task = _link_task("抖音视频", note="# 笔记\n\n第一版。\n")
    output_folder.sync(task)

    new_root.mkdir()
    (old_root / "抖音视频").rename(new_root / "抖音视频")
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(new_root))
    record = output_folder.sync(task)

    assert not record.get("error")
    assert record["path"] == str(new_root / "抖音视频")
    assert (new_root / "抖音视频" / "抖音视频_笔记.pdf").is_file()
    assert list(old_root.iterdir()) == []


@pytest.mark.parametrize("copy_cleaned_up", [False, True])
def test_a_link_folder_sorted_into_a_subfolder_keeps_being_updated(tmp_path, pdfs, monkeypatch, copy_cleaned_up):
    """Owner, 2026-10-29: the short-video folders are sorted by hand into topic
    folders (2.AI, 3.求职 ...) under the link root. A sorted folder keeps being
    updated where it now is, and nothing is recreated at the top."""
    root = tmp_path / "短视频"
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(root))
    task = _link_task("抖音视频", note="# 笔记\n\n第一版。\n")
    output_folder.sync(task)
    if copy_cleaned_up:
        (_source_storage_dir() / task / "source.mp4").unlink()

    (root / "2.AI").mkdir()
    (root / "抖音视频").rename(root / "2.AI" / "抖音视频")
    record = output_folder.sync(task)

    sorted_folder = root / "2.AI" / "抖音视频"
    assert not record.get("error")
    assert record["path"] == str(sorted_folder)
    assert record["md_path"] == str(sorted_folder / "抖音视频_笔记.md")
    assert sorted(p.name for p in root.iterdir()) == ["2.AI"]


def test_an_edit_made_after_sorting_into_a_subfolder_reaches_the_task(tmp_path, pdfs, monkeypatch):
    """The md moved with its folder is still the one Obsidian edits: the watch
    looks for a note whose recorded place is gone once, the sync finds the
    folder and takes the edit in, and the note is not looked for again."""
    import os

    root = tmp_path / "短视频"
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(root))
    task = _link_task("抖音视频", note="# 笔记\n\n第一版。\n")
    output_folder.sync(task)
    (root / "3.求职").mkdir()
    (root / "抖音视频").rename(root / "3.求职" / "抖音视频")
    md = root / "3.求职" / "抖音视频" / "抖音视频_笔记.md"
    md.write_text("# 笔记\n\n在 Obsidian 里改过。\n", encoding="utf-8")
    later = md.stat().st_mtime + 120
    os.utime(md, (later, later))

    assert task in output_folder.notes_to_find_again()
    assert task not in output_folder.notes_to_find_again(), "looked for once, not every check"
    output_folder.sync(task)

    assert "在 Obsidian 里改过" in job_store.get_job(task)["result"]["summary_markdown"]
    assert task not in output_folder.notes_to_find_again()


def test_a_renamed_folder_is_found_and_a_moved_one_is_not_recreated(tmp_path, pdfs, tmp_path_factory):
    source = _recording(tmp_path)
    task = _task(source, note="# 笔记\n")
    first = output_folder.sync(task)
    folder = Path(first["path"])

    renamed = folder.with_name("第八周（改过名）")
    folder.rename(renamed)
    assert output_folder.sync(task)["path"] == str(renamed)

    # Out of the course folder (here tmp_path, two levels above the folder).
    moved = tmp_path_factory.mktemp("elsewhere")
    renamed.rename(moved / renamed.name)
    record = output_folder.sync(task)
    assert "不在原来的位置" in record["error"]
    assert sorted(p.name for p in source.parent.iterdir()) == [source.name]


def test_a_folder_moved_within_the_course_folder_is_found_and_kept_in_step(tmp_path, pdfs):
    """Owner, 2026-11-03: the lessons' recordings went into 1.源视频/<类别>/ and
    each lesson's whole folder into 2.剪后视频/<类别>/, both inside the course
    folder. HourNote finds the folder there, records where it is now, and
    an Obsidian edit made there still reaches the task."""
    import os

    course = tmp_path / "张和"
    lessons = course / "实战 1"
    lessons.mkdir(parents=True)
    source = lessons / "3-第一次汇报.mp4"
    source.write_bytes(b"original")
    task = _task(source, note="# 笔记\n\n第一版。\n")
    folder = Path(output_folder.sync(task)["path"])
    output_folder._WORKER.submit(lambda: None).result()

    (course / "1.源视频" / "实战 1").mkdir(parents=True)
    source.rename(course / "1.源视频" / "实战 1" / source.name)
    target = course / "2.剪后视频" / "实战 1"
    target.mkdir(parents=True)
    folder.rename(target / folder.name)
    md = target / folder.name / f"{source.stem}_笔记.md"
    md.write_text("# 笔记\n\n挪过去以后在 Obsidian 里改的。\n", encoding="utf-8")
    later = md.stat().st_mtime + 120
    os.utime(md, (later, later))

    assert task in output_folder.notes_to_find_again()
    record = output_folder.sync(task)

    assert record["error"] is None
    assert record["path"] == str(target / folder.name)
    assert "挪过去以后在 Obsidian 里改的" in job_store.get_job(task)["result"]["summary_markdown"]
    # Not even an empty 过程文件 for the change log of the edit taken in.
    output_folder._WORKER.submit(lambda: None).result()
    assert not (lessons / folder.name).exists(), "nothing made again at the old place"


RULE = "# HourNote 产出位置\n\n这里的录像，笔记文件夹建在：\n\n产出位置：../2.剪后视频\n"


def test_a_rule_file_puts_the_note_folder_where_it_says(tmp_path, pdfs):
    """Owner, 2026-11-04: recordings in 张和/1.源视频/<类别>/, each lesson's
    folder made straight in 张和/2.剪后视频/<类别>/, nothing beside the
    recording."""
    sources = tmp_path / "张和" / "1.源视频"
    (sources / "实战 1").mkdir(parents=True)
    (sources / output_folder.OUTPUT_RULE_NAME).write_text(RULE, encoding="utf-8")
    source = sources / "实战 1" / "4-第二次汇报.mp4"
    source.write_bytes(b"original")
    task = _task(source, note="# 笔记\n")

    record = output_folder.sync(task)

    expected = tmp_path / "张和" / "2.剪后视频" / "实战 1" / "4-第二次汇报"
    assert record["error"] is None and record["path"] == str(expected)
    assert (expected / "4-第二次汇报_笔记.md").is_file()
    assert sorted(p.name for p in source.parent.iterdir()) == [source.name]


def test_a_rule_file_named_before_the_rename_still_counts(tmp_path, pdfs):
    """Owner, 2026-12-24: FluentFlow became HourNote; a 「FluentFlow 产出位置.md」
    set up earlier keeps putting note folders where it says."""
    sources = tmp_path / "张和" / "1.源视频"
    (sources / "实战 1").mkdir(parents=True)
    (sources / output_folder.LEGACY_OUTPUT_RULE_NAME).write_text(RULE, encoding="utf-8")
    source = sources / "实战 1" / "4-第二次汇报.mp4"

    assert output_folder.output_parent(source) == tmp_path / "张和" / "2.剪后视频" / "实战 1"


def test_without_a_rule_the_folder_stays_beside_the_recording(tmp_path, pdfs):
    source = _recording(tmp_path)
    task = _task(source, note="# 笔记\n")

    assert output_folder.sync(task)["path"] == str(source.parent / source.stem)


def test_a_recording_and_its_folder_moved_apart_are_found_again(tmp_path, pdfs, monkeypatch):
    """Lessons 1 and 2 (owner, 2026-11-04): the recording went from
    Downloads/张和/实战 1/ to 张和/1.源视频/实战 1/, its folder to
    张和/2.剪后视频/实战 1/. The recording is found by name and checked to be
    the same file, the folder by the rule beside it; the task follows both."""
    from backend.core import original_locator

    old = tmp_path / "Downloads" / "张和" / "实战 1"
    old.mkdir(parents=True)
    source = old / "2-答疑.mp4"
    source.write_bytes(b"original")
    task = _task(source, note="# 笔记\n")
    folder = Path(output_folder.sync(task)["path"])
    output_folder._WORKER.submit(lambda: None).result()

    course = tmp_path / "研二" / "张和"
    (course / "1.源视频" / "实战 1").mkdir(parents=True)
    (course / "1.源视频" / output_folder.OUTPUT_RULE_NAME).write_text(RULE, encoding="utf-8")
    (course / "2.剪后视频" / "实战 1").mkdir(parents=True)
    moved_source = course / "1.源视频" / "实战 1" / source.name
    source.rename(moved_source)
    folder.rename(course / "2.剪后视频" / "实战 1" / folder.name)
    import shutil

    shutil.rmtree(tmp_path / "Downloads")
    monkeypatch.setattr(original_locator, "spotlight", lambda name: [moved_source] if name == source.name else [])

    record = output_folder.sync(task)

    assert record["error"] is None
    assert record["path"] == str(course / "2.剪后视频" / "实战 1" / folder.name)
    assert output_folder.original_path(job_store.get_job(task)) == moved_source


def test_a_different_file_with_the_same_name_is_not_followed(tmp_path, pdfs, monkeypatch):
    from backend.core import original_locator

    old = tmp_path / "旧" / "实战 1"
    old.mkdir(parents=True)
    source = old / "2-答疑.mp4"
    source.write_bytes(b"original")
    task = _task(source, note="# 笔记\n")
    job_store.update_job_metadata(task, {original_locator.FINGERPRINT_KEY: original_locator.fingerprint(source)})
    folder = Path(output_folder.sync(task)["path"])
    output_folder._WORKER.submit(lambda: None).result()
    other = tmp_path / "别处" / "2-答疑.mp4"
    other.parent.mkdir()
    other.write_bytes(b"another recording")
    import shutil

    shutil.rmtree(tmp_path / "旧")
    monkeypatch.setattr(original_locator, "spotlight", lambda name: [other])

    assert "不在原来的位置" in output_folder.sync(task)["error"]
    assert output_folder.original_path(job_store.get_job(task)) == source
    assert not folder.exists()


def test_link_videos_go_to_the_platforms_own_video_folder(monkeypatch):
    """Owner, 2026-10-16: on Windows the user's video folder is Videos; a
    Movies folder there would be a stray new one."""
    monkeypatch.delenv(output_folder.LINK_ROOT_ENV, raising=False)
    monkeypatch.setattr(output_folder, "windows_videos_folder", lambda: None)
    assert output_folder.link_root("darwin").parts[-2:] == ("Movies", "FluentFlow")
    assert output_folder.link_root("win32").parts[-2:] == ("Videos", "FluentFlow")
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, "/tmp/elsewhere")
    assert output_folder.link_root("win32") == Path("/tmp/elsewhere")


def test_a_moved_windows_videos_folder_is_followed(monkeypatch, tmp_path):
    """Owner's Windows machine, 2026-10-16: Videos had been moved to D:/视频, and
    the empty C:/Users/<name>/Videos left behind is not what Explorer shows."""
    monkeypatch.delenv(output_folder.LINK_ROOT_ENV, raising=False)
    moved = tmp_path / "视频"
    monkeypatch.setattr(output_folder, "windows_videos_folder", lambda: moved)
    assert output_folder.link_root("win32") == moved / "FluentFlow"
    assert output_folder.link_root("darwin").parts[-2:] == ("Movies", "FluentFlow")


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows where the Videos folder is")
def test_windows_says_where_its_videos_folder_is():
    found = output_folder.windows_videos_folder()
    assert found is not None and found.is_absolute()


# Writing a shortcut beside the note only happens where the system opens one
# (macOS's .webloc, Windows's .url); Linux writes none, so the tests that
# check what is written there skip instead of looking for a file that is not
# meant to exist.
needs_shortcut = pytest.mark.skipif(
    not output_folder.OPEN_HERE_SUFFIX,
    reason="a shortcut is written only on macOS and Windows",
)


@needs_shortcut
def test_a_shortcut_to_the_task_page_sits_beside_the_note(tmp_path, pdfs):
    """Owner, 2026-11-30: the folder holds something to click that opens this task in
    HourNote, where the note follows the recording."""
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n要点。\n")
    output_folder.sync(task)

    folder = source.parent / "week-8"
    shortcut = folder / f"用 HourNote 打开{output_folder.OPEN_HERE_SUFFIX}"
    assert shortcut.is_file()
    text = shortcut.read_text(encoding="utf-8")
    assert f"/editor?task={task}" in text
    assert "127.0.0.1:8000" in text
    assert job_store.get_job(task)["result"]["output_folder"]["open_here_path"] == str(shortcut)


@needs_shortcut
def test_the_shortcut_follows_the_port_the_service_runs_on(tmp_path, pdfs, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_LOCAL_PORT", "8123")
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n要点。\n")
    output_folder.sync(task)

    text = (source.parent / "week-8" / f"用 HourNote 打开{output_folder.OPEN_HERE_SUFFIX}").read_text(encoding="utf-8")
    assert "127.0.0.1:8123" in text


def test_no_note_means_no_shortcut(tmp_path, pdfs):
    source = _recording(tmp_path)
    task = _task(source)
    output_folder.sync(task)

    assert not any(p.name.startswith("用 HourNote 打开") for p in (source.parent / "week-8").iterdir())


@needs_shortcut
def test_a_file_of_the_user_with_the_same_name_is_left_alone(tmp_path, pdfs):
    """Only our own shortcut is rewritten: the name is common enough that a
    person may already keep something else under it."""
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n第一版。\n")
    output_folder.sync(task)
    shortcut = source.parent / "week-8" / f"用 HourNote 打开{output_folder.OPEN_HERE_SUFFIX}"
    shortcut.write_text("我自己放的东西\n", encoding="utf-8")

    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "summary_markdown": "# 第八周\n\n第二版。\n"})
    output_folder.sync(task)

    assert shortcut.read_text(encoding="utf-8") == "我自己放的东西\n"


@needs_shortcut
def test_a_symlink_with_that_name_is_not_written_through(tmp_path, pdfs):
    """Writing a shortcut over a link replaces the file it points at."""
    source = _recording(tmp_path)
    task = _task(source, note="# 第八周\n\n第一版。\n")
    output_folder.sync(task)
    folder = source.parent / "week-8"
    elsewhere = tmp_path / "my-own.webloc"
    elsewhere.write_text("http://127.0.0.1:8000/editor?task=别的任务\n", encoding="utf-8")
    shortcut = folder / f"用 HourNote 打开{output_folder.OPEN_HERE_SUFFIX}"
    shortcut.unlink()
    shortcut.symlink_to(elsewhere)

    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "summary_markdown": "# 第八周\n\n第二版。\n"})
    output_folder.sync(task)

    assert elsewhere.read_text(encoding="utf-8") == "http://127.0.0.1:8000/editor?task=别的任务\n"


def test_manage_folder_without_original_and_reconnect(tmp_path, pdfs):
    from backend.core import record_folder
    source = _recording(tmp_path)
    task = _task(source, "test note")
    folder = Path(output_folder.sync(task)["path"])
    source.unlink()
    (folder / "week-8_去气口.mp4").write_bytes(b"media")
    (folder / "week-8_压缩.wav").write_bytes(b"private")
    result = job_store.get_job(task)["result"]
    result["output_folder"]["cut_path"] = str(folder / "week-8_去气口.mp4")
    job_store.update_job_result(task, result)
    (folder / "personal.txt").write_text("unchanged")
    record_folder.change(task, None, name="New")
    new = folder.with_name("New")
    assert (new / "New_去气口.mp4").read_bytes() == b"media"
    assert (new / "week-8_压缩.wav").read_bytes() == b"private"
    assert (new / "personal.txt").read_text() == "unchanged"
    assert (new / "过程文件/New.srt").exists()
    assert (new / "New_笔记.pdf").is_file()
    assert not folder.exists()
    moved = tmp_path / "Moved"
    new.rename(moved)
    record_folder.change(task, None, selected=moved)
    assert output_folder.sync(task)["md_path"] == str(moved / "New_笔记.md")
    assert not (moved / "week-8_笔记.md").exists()
    record_folder.change(task, None, name="week-8")
    assert (tmp_path / "week-8/week-8_笔记.md").is_file()


def test_manage_folder_conflict_and_rollback(tmp_path, pdfs, monkeypatch):
    from backend.core import record_folder
    task = _task(_recording(tmp_path), "text")
    folder = Path(output_folder.sync(task)["path"])
    conflict = folder / "New_笔记.md"
    conflict.write_text("private")
    with pytest.raises(output_folder.OutputFolderError):
        record_folder.change(task, None, name="New")
    assert conflict.read_text() == "private"
    for name in ("..", "bad/name", " "):
        with pytest.raises(output_folder.OutputFolderError):
            record_folder.change(task, None, name=name)
    with pytest.raises(output_folder.OutputFolderError):
        record_folder.change(task, None, selected=tmp_path)
    monkeypatch.setattr(job_store, "save_folder_location", lambda *_: False)
    with pytest.raises(output_folder.OutputFolderError):
        record_folder.change(task, None, name="Other")
    assert (folder / "week-8_笔记.md").is_file()
    assert not (folder.parent / "Other").exists()


def test_renaming_link_keeps_original_name_and_checks_missing_video_target(tmp_path, pdfs, monkeypatch):
    from backend.core import record_folder
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(tmp_path / "Links"))
    task = _link_task("Old", note="notes")
    folder = Path(output_folder.sync(task)["path"])
    (folder / "New_去气口.mp4").write_bytes(b"user")
    with pytest.raises(output_folder.OutputFolderError):
        record_folder.change(task, None, name="New")
    record_folder.change(task, None, name="Renamed")
    new = folder.with_name("Renamed")
    assert (new / "New_去气口.mp4").read_bytes() == b"user"
    assert output_folder.sync(task)["md_path"] == str(new / "Renamed_笔记.md")
    assert (new / "Old.mp4").exists() and not (new / "Renamed.mp4").exists()
    (new / "Old.mp4").unlink()
    moved = tmp_path / "another"
    new.rename(moved)
    record_folder.change(task, None, selected=moved)
    assert output_folder.sync(task)["md_path"] == str(moved / "Renamed_笔记.md")
    assert not (moved / "Old.mp4").exists()


def test_renaming_keeps_history_and_review_discoverable(tmp_path, pdfs):
    from backend.core import note_versions, record_folder, review_note, review_note_feishu
    task = _task(_recording(tmp_path), "note")
    md = Path(output_folder.sync(task)["md_path"])
    note_versions.keep(md, "before edit", note_versions.LOCAL)
    review = review_note.review_path_for(md)
    review.write_text("review")
    review.with_suffix(".pdf").write_bytes(b"pdf")
    paths = {"path": str(review), "pdf_path": str(review.with_suffix(".pdf"))}
    job_store.update_job_result(task, {
        **job_store.get_job(task)["result"],
        "review_note": {**paths, "last_revision": paths, "last_edit": paths},
    })
    record_folder.change(task, None, name="Updated")
    updated = Path(output_folder.sync(task)["md_path"])
    assert [p.read_text() for p in note_versions.versions(updated)] == ["before edit"]
    renamed = review_note.review_path_for(updated)
    assert renamed.read_text() == "review"
    assert renamed.with_suffix(".pdf").read_bytes() == b"pdf"
    assert review_note_feishu._review_path(job_store.get_job(task)["result"]) == renamed
    moved = tmp_path / "Relocated"
    updated.parent.rename(moved)
    record_folder.change(task, None, selected=moved)
    saved = job_store.get_job(task)["result"]
    assert review_note_feishu._review_path(saved) == moved / renamed.name
    for item in (saved["review_note"], saved["review_note"]["last_revision"], saved["review_note"]["last_edit"]):
        assert Path(item["path"]).read_text() == "review"
        assert Path(item["pdf_path"]).read_bytes() == b"pdf"


def test_rename_repoints_both_compression_records_and_future_writes(tmp_path, pdfs):
    from backend.core import record_folder
    source = _recording(tmp_path)
    task = _task(source, "note")
    folder = Path(output_folder.sync(task)["path"])
    compressed = folder / "week-8_压缩.mp4"
    compressed.write_bytes(b"compressed")
    state = {"compressed_path": str(compressed), "compressed_name": compressed.name, "output_folder": str(folder)}
    job_store.update_job_result(task, {**job_store.get_job(task)["result"], "compressed_copy": state, "debreath": state})
    record_folder.change(task, None, name="New")
    target = output_folder.media_target(task, source, output_folder.COMPRESSED_LABEL, ".mp4")
    assert target == folder.with_name("New") / "New_压缩.mp4"
    assert target.read_bytes() == b"compressed"
    for field in ("debreath", "compressed_copy"):
        saved = job_store.get_job(task)["result"][field]
        assert saved["compressed_path"] == str(target)
        assert saved["compressed_name"] == target.name
        assert saved["output_folder"] == str(target.parent)


def test_sorting_link_folder_does_not_recreate_deleted_video(tmp_path, pdfs, monkeypatch):
    monkeypatch.setenv(output_folder.LINK_ROOT_ENV, str(tmp_path / "Links"))
    task = _link_task("Lesson", note="notes")
    folder = Path(output_folder.sync(task)["path"])
    (folder / "Lesson.mp4").unlink()
    moved = folder.parent / "Course" / folder.name
    moved.parent.mkdir()
    folder.rename(moved)
    assert output_folder.sync(task)["md_path"] == str(moved / "Lesson_笔记.md")
    assert not (moved / "Lesson.mp4").exists()


def test_untracked_video_is_not_renamed_or_overwritten_on_return(tmp_path, pdfs):
    from backend.core import record_folder
    task = _task(_recording(tmp_path), "text")
    folder = Path(output_folder.sync(task)["path"])
    (folder / "week-8_压缩.mp4").write_bytes(b"personal")
    record_folder.change(task, None, name="New")
    with pytest.raises(output_folder.OutputFolderError):
        record_folder.change(task, None, name="week-8")
    assert (folder.with_name("New") / "week-8_压缩.mp4").read_bytes() == b"personal"
