"""A screenshot an agent crops in its note comes out as the part it meant.

Written from the requirement (2026-12-11, the Kickoff-0724 note: eight crops
were worked out on a sheet of four screenshots the agent had pasted together to
look at, not on the screenshots themselves, and changing them with
replace_note_text cut nothing new):

1. The note material says a crop's four numbers are fractions of that one
   screenshot, and gives each screenshot's width and height in pixels, so an
   agent that measured a region in pixels on the screenshot turns it into the
   box FluentFlow cuts, and the cut shows that region.
2. Changing a screenshot's box with replace_note_text cuts the picture again at
   the new box; the note shows the new region.
3. A screenshot replaced under the same name, even with the same size and
   modification time (restored from a backup, ``cp -p``), is cut from what it
   shows now, both by the note writer's crops and by a box drawn on the page.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from PIL import Image

import backend.core.agent_note as an
import backend.core.visual_note_job as vn
from backend.core import note_image_crop as nic
from test_visual_note_job import TASK, job_store, no_ambient_key, vn_result  # noqa: F401

SIZE = (400, 200)
# The region a reader needs, in the screenshot's own pixels.
REGION = (300, 20, 380, 100)
RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)


def _screenshot(path: Path, region_color=RED, background=WHITE) -> None:
    image = Image.new("RGB", SIZE, background)
    image.paste(region_color, REGION)
    image.save(path, format="JPEG", quality=95)


def _extractor(count: int = 3):
    """Stands in for ffmpeg with real pictures: a white screen with a red block."""

    def extract(video_path, output_dir, segments=None, **kwargs):
        frames = []
        for index in range(count):
            path = Path(output_dir) / f"scene_{index + 1:04d}.jpg"
            _screenshot(path)
            frames.append({"path": str(path), "timestamp_seconds": 30.0 * index, "source": "scene",
                           "scene_threshold": 0.05, "low_information": False})
        return vn_result(frames)

    return extract


def _color(path: Path, point: tuple[int, int]) -> tuple[int, int, int]:
    with Image.open(path) as picture:
        return picture.convert("RGB").getpixel(point)[:3]


def _near(actual, expected) -> bool:
    return all(abs(a - e) < 40 for a, e in zip(actual, expected))


def _cited_file(markdown: str) -> Path:
    name = re.search(r"file=(note_\d+_crop_[0-9a-f]{8}\.jpg)", markdown).group(1)
    return vn._frame_artifact_path(TASK, name)


# ── 1. the material says what the numbers are measured on ──────────────────


@pytest.mark.usefixtures("job_store")
def test_a_box_measured_as_the_material_says_cuts_the_region_out_of_that_screenshot():
    material = an.material(TASK, client_id="anonymous", keyframe_extractor=_extractor())

    assert "单张截图" in material["instructions"], "the rules say the box is of one screenshot"
    frame = material["frames"][0]
    assert (frame["width"], frame["height"]) == SIZE
    left, top, right, bottom = REGION
    box = (left / frame["width"], top / frame["height"], right / frame["width"], bottom / frame["height"])
    spec = ",".join(f"{value:.3f}" for value in box)

    updated = an.save(TASK, note_markdown=f"# 笔记\n\n![红块]({frame['filename']}#crop={spec})\n\n正文。",
                      client_id="anonymous")

    cut = _cited_file(updated["result"]["summary_markdown"])
    with Image.open(cut) as picture:
        assert picture.size == (right - left, bottom - top)
    for point in [(2, 2), (40, 40), (77, 77)]:
        assert _near(_color(cut, point), RED), "every corner of the cut is the red region"


# ── 3. a screenshot replaced under its own name ───────────────────────────


def _same_size_and_time(path: Path, write) -> None:
    """Write new content over ``path`` keeping its byte size and modification time."""
    stat = path.stat()
    old_size = stat.st_size
    write(path)
    data = path.read_bytes()
    assert len(data) <= old_size, "the new picture must not be larger than the old one for this test"
    # A JPEG or PNG reader stops at the picture's end; the padding is not read.
    path.write_bytes(data + b"\0" * (old_size - len(data)))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (old_size, stat.st_mtime_ns)


@pytest.mark.usefixtures("job_store")
def test_the_note_writer_cuts_a_screenshot_replaced_under_its_name_from_what_it_shows_now():
    material = an.material(TASK, client_id="anonymous", keyframe_extractor=_extractor())
    frame = material["frames"][0]
    note = "# 笔记\n\n![右上角](%s#crop=0.7,0,1,0.6)\n\n正文。" % frame["filename"]
    first = _cited_file(an.save(TASK, note_markdown=note, client_id="anonymous")["result"]["summary_markdown"])
    assert _near(_color(first, (40, 40)), RED)

    _same_size_and_time(Path(frame["path"]), lambda path: _screenshot(path, region_color=BLUE, background=BLUE))
    again = _cited_file(an.save(TASK, note_markdown=note, client_id="anonymous")["result"]["summary_markdown"])

    assert _near(_color(again, (40, 40)), BLUE), "the cut shows the picture as it is now"


def test_a_drawn_box_on_a_screenshot_replaced_with_the_same_size_and_time_is_cut_again(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    folder = Path(os.environ["FLUENTFLOW_ARTIFACT_DIR"]) / "task-replaced" / "frames"
    folder.mkdir(parents=True)
    source = folder / "note_0001.jpg"
    _screenshot(source)
    cut = nic.crop("task-replaced", "note_0001.jpg", [0.7, 0, 1, 0.6])
    assert _near(_color(folder / cut["file"], (40, 40)), RED)

    _same_size_and_time(source, lambda path: _screenshot(path, region_color=BLUE, background=BLUE))
    again = nic.crop("task-replaced", "note_0001.jpg", [0.7, 0, 1, 0.6])

    assert _near(_color(folder / again["file"], (40, 40)), BLUE)
    # 2026-12-11 extra review: the new cut takes a new name, so an output
    # folder or Feishu document that copied the old one by name is not left
    # with an address that now shows something else, and the old one stays.
    assert again["file"] != cut["file"]
    assert _near(_color(folder / cut["file"], (40, 40)), RED)


def _swap_while_opening(monkeypatch, path: Path, color, at: int = 1) -> None:
    """Stands in for a frame taken again at the moment a cut is made: the
    ``at``-th time a picture is opened, the file under the name changes."""
    import PIL.Image

    real_open = PIL.Image.open
    opened = []

    def opening(source, *args, **kwargs):
        opened.append(source)
        if len(opened) == at:
            _screenshot(path, region_color=color, background=color)
        return real_open(source, *args, **kwargs)

    monkeypatch.setattr(PIL.Image, "open", opening)


@pytest.mark.usefixtures("job_store")
def test_a_cut_made_while_its_screenshot_is_replaced_never_answers_for_the_other_picture(monkeypatch):
    # 2026-12-11 extra review: the name was worked out from the bytes read
    # first and the cut from the file opened after; a frame replaced in
    # between left a cut named for one picture showing the other, and every
    # later cut of the first picture reused it.
    material = an.material(TASK, client_id="anonymous", keyframe_extractor=_extractor())
    frame = Path(material["frames"][0]["path"])
    note = "# 笔记\n\n![右上角](%s#crop=0.7,0,1,0.6)\n\n正文。" % frame.name
    with monkeypatch.context() as swapping:
        _swap_while_opening(swapping, frame, BLUE)
        an.save(TASK, note_markdown=note, client_id="anonymous")

    _screenshot(frame)
    again = _cited_file(an.save(TASK, note_markdown=note, client_id="anonymous")["result"]["summary_markdown"])

    assert _near(_color(again, (40, 40)), RED), "the red picture's cut shows red"


def test_a_drawn_box_made_while_its_screenshot_is_replaced_never_answers_for_the_other_picture(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    folder = Path(os.environ["FLUENTFLOW_ARTIFACT_DIR"]) / "task-swapped" / "frames"
    folder.mkdir(parents=True)
    source = folder / "note_0001.jpg"
    _screenshot(source)
    # The page measures the picture, then cuts it: the swap lands between.
    with monkeypatch.context() as swapping:
        _swap_while_opening(swapping, source, BLUE, at=2)
        nic.crop("task-swapped", "note_0001.jpg", [0.7, 0, 1, 0.6])

    _screenshot(source)
    again = nic.crop("task-swapped", "note_0001.jpg", [0.7, 0, 1, 0.6])

    assert _near(_color(folder / again["file"], (40, 40)), RED)
