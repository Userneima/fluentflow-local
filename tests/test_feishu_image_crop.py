"""A screenshot cropped in the Feishu copy comes back into the note.

Requirement (owner, 2026-12-01): cropping a picture in Feishu and having it
stay only there is not enough — the note, its md and its PDF must show the
same cut.

- The box is read from the document itself (a picture block's ``crop``), and a
  picture never cropped, or cropped to the whole picture, is not a cut.
- The cut is a file of its own beside the note's picture, cut at the
  original's resolution, and the note line is pointed at it.
- Cropping the same picture to the same box again changes nothing; undoing the
  crop in Feishu puts the whole picture back.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from PIL import Image

import backend.core.lark_cli_run as lark_cli_run
from backend.core import feishu_image_crop as fic
from backend.core import feishu_sync, job_store, output_folder
from backend.core.storage_paths import _artifact_storage_dir
from tests.test_feishu_chapter_update import FakeDoc
import backend.core.lark_cli_exporter as cli

RED, GREEN, BLUE, YELLOW = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(lark_cli_run, "_resolve_lark_cli_bin", lambda explicit=None: "/usr/local/bin/lark-cli")
    monkeypatch.setattr(feishu_sync, "schedule_push_when_quiet", lambda task_id, delay=None: None)
    monkeypatch.setattr(output_folder, "schedule_sync_when_quiet", lambda task_id: None)


# ── the box a picture carries ───────────────────────────────────────────────


def test_a_cropped_picture_is_read_by_its_token():
    xml = ('<p id="a">话</p>'
           '<img id="b" name="note_0001.jpg" align="center" '
           'crop="[0.202100,0.224400,1.000000,1.000000]" src="TOK" width="480"/>')

    assert fic.crops(xml) == {"TOK": (0.2021, 0.2244, 1.0, 1.0)}


def test_the_whole_picture_and_no_box_are_not_cuts():
    xml = ('<img id="a" src="ONE" crop="[0.000000,0.000000,1.000000,1.000000]"/>'
           '<img id="b" src="TWO"/>'
           '<img id="c" src="THREE" crop="oops"/>')

    assert fic.crops(xml) == {}


# ── cutting it into the note ────────────────────────────────────────────────


def _picture(path: Path, size=(400, 200)) -> Path:
    width, height = size
    image = Image.new("RGB", size)
    image.paste(RED, (0, 0, width // 2, height // 2))
    image.paste(GREEN, (width // 2, 0, width, height // 2))
    image.paste(BLUE, (0, height // 2, width // 2, height))
    image.paste(YELLOW, (width // 2, height // 2, width, height))
    image.save(path, "JPEG")
    return path


def _cut_name(text: str) -> str:
    return text.split("?file=")[1].split(")")[0]


def test_the_note_points_at_the_cut_and_the_whole_picture_stays(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    task = "task-cut"
    frames = _artifact_storage_dir() / task / "frames"
    frames.mkdir(parents=True)
    _picture(frames / "note_0001.jpg")
    note = f"# 访谈\n\n![架构图](/jobs/{task}/artifacts/frame?file=note_0001.jpg)\n"
    images = [{"file_token": "TOK", "line": f"![架构图](/jobs/{task}/artifacts/frame?file=note_0001.jpg)"}]

    after, cut, now = fic.apply(note, images, {"TOK": (0.5, 0.5, 1.0, 1.0)}, task)
    assert now["TOK"].startswith("![架构图](/")

    assert cut == {"TOK": [0.5, 0.5, 1.0, 1.0]}
    assert "note_0001.jpg)" not in after
    name = _cut_name(after)
    assert name.startswith("note_0001_crop_")
    with Image.open(frames / name) as picture:
        assert picture.size == (200, 100), "cut at the original's resolution"
        red, green, blue = picture.getpixel((10, 10))
        assert red > 215 and green > 215 and blue < 40, "the bottom-right corner kept"


def test_undoing_the_crop_puts_the_whole_picture_back(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    from backend.core import note_image_crop

    task = "task-undone"
    frames = _artifact_storage_dir() / task / "frames"
    frames.mkdir(parents=True)
    _picture(frames / "note_0001.jpg")
    cut = note_image_crop.crop(task, "note_0001.jpg", [0.5, 0.5, 1.0, 1.0])
    note = f"![架构图]({cut['url']})\n"
    images = [{"file_token": "TOK", "line": note.strip()}]

    after, taken, _ = fic.apply(note, images, {"TOK": None}, task)

    assert taken == {"TOK": None}
    assert "?file=note_0001.jpg)" in after


# ── a crop made in Feishu, through a look ───────────────────────────────────


def _task_with_picture(doc: FakeDoc) -> tuple[str, Path]:
    task = f"fimg-{uuid.uuid4().hex[:8]}"
    frames = _artifact_storage_dir() / task / "frames"
    frames.mkdir(parents=True)
    _picture(frames / "note_0001.jpg")
    note = (
        "# 访谈\n\n"
        "## 一、开场\n\n开场的话。\n\n"
        f"## 二、架构\n\n![架构图](/jobs/{task}/artifacts/frame?file=note_0001.jpg)\n"
    )
    response = cli.export_markdown_via_lark_cli(
        "访谈", note, task_id=task, artifact_root=_artifact_storage_dir(), runner=doc
    )
    job_store.upsert_job(task_id=task, status="completed", result={
        "summary_markdown": note, "summary_status": "completed", "lark_doc_title": "访谈",
        "lark_response": response, "output_folder": {"md_path": ""},
    })
    return task, frames


def test_a_crop_made_in_feishu_is_taken_into_the_note_once():
    doc = FakeDoc()
    task, frames = _task_with_picture(doc)
    picture = next(block for block in doc.walk() if block["tag"] == "img")
    picture["crop"] = "[0.500000,0.500000,1.000000,1.000000]"
    doc.modified += 100

    assert feishu_sync.pull(task, modified_at=doc.modified, runner=doc) == "pulled"

    note = job_store.get_job(task)["result"]["summary_markdown"]
    name = _cut_name(note)
    assert name.startswith("note_0001_crop_")
    assert (frames / name).is_file()
    with Image.open(frames / name) as cut:
        assert cut.size == (200, 100)

    # Looked at again, nothing is cut a second time.
    doc.modified += 100
    assert feishu_sync.pull(task, modified_at=doc.modified, runner=doc) == "nothing"
    assert job_store.get_job(task)["result"]["summary_markdown"] == note


def test_a_crop_undone_in_feishu_puts_the_whole_picture_back():
    doc = FakeDoc()
    task, frames = _task_with_picture(doc)
    picture = next(block for block in doc.walk() if block["tag"] == "img")
    picture["crop"] = "[0.500000,0.500000,1.000000,1.000000]"
    doc.modified += 100
    assert feishu_sync.pull(task, modified_at=doc.modified, runner=doc) == "pulled"
    cut_note = job_store.get_job(task)["result"]["summary_markdown"]
    assert "note_0001_crop_" in cut_note

    picture.pop("crop")
    doc.modified += 100
    assert feishu_sync.pull(task, modified_at=doc.modified, runner=doc) == "pulled"

    restored = job_store.get_job(task)["result"]["summary_markdown"]
    assert "?file=note_0001.jpg)" in restored
    assert "note_0001_crop_" not in restored


def test_a_save_made_while_feishu_is_read_is_not_written_over(monkeypatch):
    """The pull read the note, then waited on Feishu; a save made meanwhile was
    lost when the cut wrote back the note it had read (2026-12-04 review, A1)."""
    doc = FakeDoc()
    task, _frames = _task_with_picture(doc)
    picture = next(block for block in doc.walk() if block["tag"] == "img")
    picture["crop"] = "[0.500000,0.500000,1.000000,1.000000]"
    doc.modified += 100
    reading = feishu_sync._crops_now

    def saved_meanwhile(*args, **kwargs):
        found = reading(*args, **kwargs)
        before = job_store.get_job(task)["result"]
        newer = before["summary_markdown"].replace("开场的话。", "刚保存的新开场。")
        job_store.save_result_changes(task, before, {**before, "summary_markdown": newer})
        return found

    monkeypatch.setattr(feishu_sync, "_crops_now", saved_meanwhile)
    feishu_sync.pull(task, modified_at=doc.modified, runner=doc)

    assert "刚保存的新开场。" in job_store.get_job(task)["result"]["summary_markdown"]


# ── a picture already cut, or written twice (2026-12-04 review, A2/A3) ──────


def _frames(tmp_path, monkeypatch, task: str) -> Path:
    monkeypatch.setenv("FLUENTFLOW_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    frames = _artifact_storage_dir() / task / "frames"
    frames.mkdir(parents=True)
    _picture(frames / "note_0001.jpg")
    return frames


def _colour(path: Path) -> tuple[tuple[int, int], tuple[int, int, int]]:
    with Image.open(path) as picture:
        return picture.size, picture.getpixel((picture.size[0] // 2, picture.size[1] // 2))


def test_a_box_drawn_on_a_cut_picture_cuts_that_part_of_it(tmp_path, monkeypatch):
    """Feishu holds the left half; its top half is the red quarter, not the
    top strip of the whole frame."""
    from backend.core import note_image_crop

    task = "task-recut"
    frames = _frames(tmp_path, monkeypatch, task)
    left = note_image_crop.crop(task, "note_0001.jpg", [0.0, 0.0, 0.5, 1.0])
    line = f"![架构图]({left['url']})"
    images = [{"file_token": "TOK", "line": line}]

    after, _, _ = fic.apply(line + "\n", images, {"TOK": (0.0, 0.0, 1.0, 0.5)}, task)

    size, (red, green, blue) = _colour(frames / _cut_name(after))
    assert size == (200, 100)
    assert red > 215 and green < 40 and blue < 40


def test_undoing_a_crop_made_in_feishu_puts_back_what_feishu_was_sent(tmp_path, monkeypatch):
    from backend.core import note_image_crop

    task = "task-reundo"
    _frames(tmp_path, monkeypatch, task)
    left = note_image_crop.crop(task, "note_0001.jpg", [0.0, 0.0, 0.5, 1.0])
    pushed = f"![架构图]({left['url']})"
    narrower = note_image_crop.crop(task, "note_0001.jpg", [0.0, 0.0, 0.5, 0.5])
    now = f"![架构图]({narrower['url']})"
    images = [{"file_token": "TOK", "line": now, "pushed_line": pushed}]

    after, taken, _ = fic.apply(now + "\n", images, {"TOK": None}, task)

    assert taken == {"TOK": None}
    assert after.strip() == pushed


def test_the_second_copy_of_a_picture_is_the_one_cut(tmp_path, monkeypatch):
    task = "task-twice"
    _frames(tmp_path, monkeypatch, task)
    line = f"![图](/jobs/{task}/artifacts/frame?file=note_0001.jpg)"
    note = f"{line}\n\n中间的话\n\n{line}\n"
    images = [{"file_token": "ONE", "line": line}, {"file_token": "TWO", "line": line}]

    after, _, _ = fic.apply(note, images, {"TWO": (0.5, 0.5, 1.0, 1.0)}, task)

    first, _, second = after.strip().split("\n\n")
    assert first == line
    assert "note_0001_crop_" in second


def test_a_recrop_then_undo_in_feishu_ends_on_the_picture_sent(tmp_path, monkeypatch):
    """Crop, crop again, undo: the note goes back to what was pushed."""
    monkeypatch.setenv("FLUENTFLOW_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    doc = FakeDoc()
    task, _ = _task_with_picture(doc)
    picture = next(block for block in doc.walk() if block["tag"] == "img")
    for box in ("[0.500000,0.500000,1.000000,1.000000]", "[0.000000,0.000000,0.500000,0.500000]", None):
        if box is None:
            picture.pop("crop")
        else:
            picture["crop"] = box
        doc.modified += 100
        assert feishu_sync.pull(task, modified_at=doc.modified, runner=doc) == "pulled"

    note = job_store.get_job(task)["result"]["summary_markdown"]
    assert "?file=note_0001.jpg)" in note
    assert "_crop_" not in note
