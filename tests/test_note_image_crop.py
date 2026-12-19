"""A screenshot in a note cut by hand to the box the user drew.

Written from the requirement (2026-11-30) rather than the code:

- The page shows a screenshot, the user draws a box, and the backend cuts
  exactly those pixels out of the original picture at its own resolution.
- A cut remembers the picture it came from and the box, so opening it again
  shows the whole picture with the same selection, and the whole picture can be
  restored without writing a file.
- The same picture and the same pixels are the same file; a box that is not a
  box, or a format that cannot be cut, is refused with a message the user can
  read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.core import note_image_crop as nic
from backend.core.local_request_scope import LOCAL_OWNER_ID
from backend.routers import local_job_edit

TASK = "task-crops"
OTHER = "task-other"
HEADERS = {"x-fluentflow-client-id": LOCAL_OWNER_ID}

RED, GREEN, BLUE, YELLOW = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)


def frames(task_id: str) -> Path:
    import os

    return Path(os.environ["FLUENTFLOW_ARTIFACT_DIR"]) / task_id / "frames"


@pytest.fixture
def artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    frames(TASK).mkdir(parents=True)
    frames(OTHER).mkdir(parents=True)
    return tmp_path / "artifacts"


def four_corners(name: str, size: tuple[int, int], fmt: str = "JPEG", folder: Path | None = None) -> Path:
    width, height = size
    image = Image.new("RGB", size)
    image.paste(RED, (0, 0, width // 2, height // 2))
    image.paste(GREEN, (width // 2, 0, width, height // 2))
    image.paste(BLUE, (0, height // 2, width // 2, height))
    image.paste(YELLOW, (width // 2, height // 2, width, height))
    path = (folder or frames(TASK)) / name
    image.save(path, format=fmt, quality=95)
    return path


def cut_files(task_id: str = TASK) -> list[Path]:
    return sorted(p for p in frames(task_id).iterdir() if "_crop_" in p.name)


def colors(path: Path, point: tuple[int, int]) -> tuple[int, int, int]:
    with Image.open(path) as picture:
        red, green, blue = picture.convert("RGB").getpixel(point)[:3]
    return red, green, blue


def assert_color(actual: tuple[int, int, int], expected: tuple[int, int, int]) -> None:
    assert all(abs(a - e) < 40 for a, e in zip(actual, expected)), (actual, expected)


# ── the pixels that come out ────────────────────────────────────────────────


def test_a_landscape_picture_cut_to_its_top_right_quarter_is_just_that_quarter(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    answer = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])

    assert answer["ok"] is True
    assert re.fullmatch(r"note_0001_crop_[0-9a-f]{8}\.jpg", answer["file"])
    assert answer["url"] == f"/jobs/{TASK}/artifacts/frame?file={answer['file']}"
    with Image.open(frames(TASK) / answer["file"]) as picture:
        assert picture.size == (100, 50)
    assert_color(colors(frames(TASK) / answer["file"], (50, 25)), GREEN)


def test_a_portrait_picture_cut_to_its_bottom_left_quarter_is_just_that_quarter(artifacts):
    four_corners("note_0002.jpg", (100, 200))

    answer = nic.crop(TASK, "note_0002.jpg", [0, 0.5, 0.5, 1])

    with Image.open(frames(TASK) / answer["file"]) as picture:
        assert picture.size == (50, 100)
    assert_color(colors(frames(TASK) / answer["file"], (25, 50)), BLUE)


def test_the_same_selection_is_the_same_file(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    first = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])
    second = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])

    assert first["file"] == second["file"]
    assert [path.name for path in cut_files()] == [first["file"]]


def test_two_selections_are_two_files(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    top = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])
    bottom = nic.crop(TASK, "note_0001.jpg", [0.5, 0.5, 1, 1])

    assert top["file"] != bottom["file"]
    assert_color(colors(frames(TASK) / bottom["file"], (50, 25)), YELLOW)


def test_two_requests_at_once_leave_one_whole_picture(artifacts, monkeypatch):
    writes = []
    replace = nic.os.replace

    def publish(src, dst):
        if Path(dst).parent == frames(TASK):
            writes.append(Path(dst).name)
        return replace(src, dst)

    monkeypatch.setattr(nic.os, "replace", publish)
    four_corners("note_0001.jpg", (400, 200))

    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(lambda _: nic.crop(TASK, "note_0001.jpg", [0.25, 0.25, 0.75, 0.75]), range(4)))

    assert len({answer["file"] for answer in answers}) == 1
    assert writes == [answers[0]["file"], nic.RECORD_NAME]
    assert [path.name for path in cut_files()] == [answers[0]["file"]]
    with Image.open(frames(TASK) / answers[0]["file"]) as picture:
        assert picture.size == (200, 100)
    assert not [path for path in frames(TASK).iterdir() if path.suffix == ".tmp"]


# ── going back to the whole picture ─────────────────────────────────────────


def test_the_whole_picture_comes_back_without_a_new_file(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    assert nic.crop(TASK, "note_0001.jpg", None)["file"] == "note_0001.jpg"
    assert nic.crop(TASK, "note_0001.jpg", [0, 0, 1, 1])["file"] == "note_0001.jpg"
    assert nic.crop(TASK, "note_0001.jpg", [0.001, 0.001, 0.999, 0.999])["file"] == "note_0001.jpg"
    assert cut_files() == []


def test_a_recorded_cut_opens_on_the_picture_it_came_from(artifacts):
    four_corners("note_0001.jpg", (200, 100))
    cut = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])

    seen = nic.describe(TASK, cut["file"])

    assert seen["file"] == "note_0001.jpg"
    assert seen["url"] == f"/jobs/{TASK}/artifacts/frame?file=note_0001.jpg"
    assert seen["width"] == 200 and seen["height"] == 100
    assert seen["box"] == [0.5, 0.0, 1.0, 0.5]


def test_going_back_from_a_recorded_cut_returns_its_picture(artifacts):
    four_corners("note_0001.jpg", (200, 100))
    cut = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])

    restored = nic.crop(TASK, cut["file"], None)

    assert restored["file"] == "note_0001.jpg"
    assert [path.name for path in cut_files()] == [cut["file"]]


def test_cutting_a_recorded_cut_cuts_from_the_original(artifacts):
    four_corners("note_0001.jpg", (200, 100))
    cut = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])

    again = nic.crop(TASK, cut["file"], [0, 0, 0.5, 0.5])

    assert again["file"] != cut["file"]
    with Image.open(frames(TASK) / again["file"]) as picture:
        assert picture.size == (100, 50)
    assert_color(colors(frames(TASK) / again["file"], (50, 25)), RED)


def test_the_record_says_which_picture_and_which_box(artifacts):
    source = four_corners("note_0001.jpg", (200, 100))
    cut = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])

    record = json.loads((frames(TASK) / nic.RECORD_NAME).read_text(encoding="utf-8"))

    assert record[cut["file"]]["base"] == "note_0001.jpg"
    assert record[cut["file"]]["box"] == [0.5, 0.0, 1.0, 0.5]
    assert record[cut["file"]]["stamp"] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_a_picture_replaced_under_the_same_name_is_cut_again(artifacts):
    # A task rewritten from new frames can keep note_0001.jpg as the name while
    # what it shows changes; the cut cited by the note must follow it.
    source = four_corners("note_0001.jpg", (200, 100))
    cut = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])
    before = (frames(TASK) / cut["file"]).read_bytes()

    image = Image.new("RGB", (200, 100), GREEN)
    image.save(source, format="JPEG", quality=95)
    os.utime(source, ns=(source.stat().st_atime_ns, source.stat().st_mtime_ns + 1_000_000))
    again = nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])

    # The new cut takes a new name and the old one is left as it was, so a
    # copy made by name elsewhere is never left pointing at another picture.
    assert again["file"] != cut["file"]
    with Image.open(frames(TASK) / again["file"]) as picture:
        assert picture.size == (100, 50)
        red, green, blue = picture.convert("RGB").getpixel((50, 25))
        assert green > 200 and red < 60 and blue < 60
    assert (frames(TASK) / cut["file"]).read_bytes() == before


def test_a_broken_record_is_ignored(artifacts):
    four_corners("note_0001.jpg", (200, 100))
    (frames(TASK) / nic.RECORD_NAME).write_text("{not json", encoding="utf-8")

    seen = nic.describe(TASK, "note_0001.jpg")

    assert seen["box"] is None
    assert nic.crop(TASK, "note_0001.jpg", [0.5, 0, 1, 0.5])["ok"] is True


# ── formats ─────────────────────────────────────────────────────────────────


def test_png_keeps_transparency(artifacts):
    image = Image.new("RGBA", (100, 100), (255, 0, 0, 255))
    for x in range(50, 100):
        for y in range(100):
            image.putpixel((x, y), (0, 0, 0, 0))
    image.save(frames(TASK) / "note_0003.png")

    answer = nic.crop(TASK, "note_0003.png", [0.5, 0, 1, 1])

    assert answer["file"].endswith(".png")
    with Image.open(frames(TASK) / answer["file"]) as picture:
        assert picture.size == (50, 100)
        assert picture.mode == "RGBA"
        assert picture.getpixel((25, 50))[3] == 0


def test_webp_is_saved_as_webp(artifacts):
    four_corners("note_0004.webp", (200, 100), fmt="WEBP")

    answer = nic.crop(TASK, "note_0004.webp", [0.5, 0, 1, 0.5])

    assert answer["file"].endswith(".webp")
    with Image.open(frames(TASK) / answer["file"]) as picture:
        assert picture.format == "WEBP"
        assert picture.size == (100, 50)


def test_a_gif_is_refused(artifacts):
    first = Image.new("RGB", (100, 100), RED)
    second = Image.new("RGB", (100, 100), BLUE)
    first.save(frames(TASK) / "clip.gif", save_all=True, append_images=[second])

    with pytest.raises(nic.NoteImageCropError) as raised:
        nic.crop(TASK, f"/jobs/{TASK}/artifacts/frame?file=clip.gif", [0.5, 0, 1, 1])

    assert raised.value.status_code == 400
    assert "GIF" in raised.value.message and "不能裁" in raised.value.message
    assert cut_files() == []


def test_an_unsupported_still_format_is_refused(artifacts):
    four_corners("note_0005.bmp", (100, 100), fmt="BMP")

    with pytest.raises(nic.NoteImageCropError) as raised:
        nic.crop(TASK, f"/jobs/{TASK}/artifacts/frame?file=note_0005.bmp", [0.5, 0, 1, 1])

    assert "BMP" in raised.value.message and raised.value.status_code == 400


# ── boxes that are not boxes ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "box",
    [
        [0, 0, 0, 1],
        [-0.1, 0, 1, 1],
        [0, 0, 1.1, 1],
        [0.6, 0, 0.4, 1],
        [0, 0.6, 1, 0.4],
        [0, 0.5, 1, 0.5],
        [float("nan"), 0, 1, 1],
        [0, 0, float("inf"), 1],
        "0,0,1,1",
        [0, 0, 1],
        [0, 0, 1, 1, 1],
    ],
)
def test_a_box_that_is_not_a_box_is_refused(artifacts, box):
    four_corners("note_0001.jpg", (200, 100))

    with pytest.raises(nic.NoteImageCropError) as raised:
        nic.crop(TASK, "note_0001.jpg", box)

    assert raised.value.status_code == 400
    assert "选区" in raised.value.message
    assert cut_files() == []


def test_a_selection_shorter_than_sixteen_pixels_is_refused(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    with pytest.raises(nic.NoteImageCropError) as raised:
        nic.crop(TASK, "note_0001.jpg", [0, 0, 0.05, 0.5])

    assert raised.value.status_code == 400
    assert "16 像素" in raised.value.message


def test_a_picture_narrower_than_sixteen_pixels_takes_its_whole_side(artifacts):
    four_corners("note_0006.png", (10, 40), fmt="PNG")

    answer = nic.crop(TASK, "note_0006.png", [0, 0, 1, 0.5])

    with Image.open(frames(TASK) / answer["file"]) as picture:
        assert picture.size == (10, 20)


# ── where the picture is, and what is not this task's ──────────────────────


def test_only_this_tasks_frames_are_accepted(artifacts):
    four_corners("note_0001.jpg", (200, 100))
    four_corners("theirs.jpg", (200, 100), folder=frames(OTHER))

    for src in (
        "../note_0001.jpg",
        str(frames(TASK) / "note_0001.jpg"),
        f"/jobs/{OTHER}/artifacts/frame?file=theirs.jpg",
        "missing.jpg",
        f"/jobs/{TASK}/artifacts/frame?file=missing.jpg",
    ):
        with pytest.raises(nic.NoteImageCropError) as raised:
            nic.describe(TASK, src)
        assert raised.value.status_code == 404, src


def test_an_empty_reference_is_refused(artifacts):
    with pytest.raises(nic.NoteImageCropError) as raised:
        nic.describe(TASK, "  ")

    assert raised.value.status_code == 400


def test_the_app_address_and_the_bare_name_mean_the_same_picture(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    bare = nic.describe(TASK, "note_0001.jpg")
    address = nic.describe(TASK, f"http://127.0.0.1:8000/jobs/{TASK}/artifacts/frame?file=note_0001.jpg")

    assert bare == address
    assert bare["width"] == 200 and bare["height"] == 100
    assert bare["box"] is None


def test_a_crop_fragment_is_the_starting_box(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    from_name = nic.describe(TASK, "note_0001.jpg#crop=0.5,0,1,0.5")
    from_address = nic.describe(TASK, f"/jobs/{TASK}/artifacts/frame?file=note_0001.jpg#crop=0.5,0,1,0.5")

    assert from_name["file"] == "note_0001.jpg"
    assert from_name["box"] == [0.5, 0.0, 1.0, 0.5]
    assert from_address["box"] == [0.5, 0.0, 1.0, 0.5]


def test_a_fragment_that_is_not_a_box_is_ignored(artifacts):
    four_corners("note_0001.jpg", (200, 100))

    seen = nic.describe(TASK, "note_0001.jpg#crop=a,b,c,d")

    assert seen["box"] is None


# ── the picture as the browser shows it ─────────────────────────────────────


def test_size_and_pixels_follow_the_direction_the_browser_shows(artifacts):
    four_corners("note_0007.jpg", (200, 100))
    exif = Image.Exif()
    exif[274] = 6  # ver. 6: turn the picture a quarter clockwise for display.
    with Image.open(frames(TASK) / "note_0007.jpg") as picture:
        picture.save(frames(TASK) / "note_0007.jpg", format="JPEG", quality=95, exif=exif)

    seen = nic.describe(TASK, "note_0007.jpg")
    answer = nic.crop(TASK, "note_0007.jpg", [0, 0, 0.5, 1])

    assert seen["width"] == 100 and seen["height"] == 200
    with Image.open(frames(TASK) / answer["file"]) as picture:
        assert picture.size == (50, 200)


# ── the routes ──────────────────────────────────────────────────────────────


@pytest.fixture
def job(monkeypatch):
    record = {"task_id": TASK, "client_id": LOCAL_OWNER_ID, "result": {}}

    def fake_get_job(task_id, client_id=None):
        if task_id != TASK:
            return None
        return record if client_id == LOCAL_OWNER_ID else None

    monkeypatch.setattr(local_job_edit, "get_job", fake_get_job)
    return record


@pytest.fixture
def client(job):
    app = FastAPI()
    app.include_router(local_job_edit.router)
    return TestClient(app)


def test_get_describes_the_picture(client, artifacts):
    four_corners("note_0001.jpg", (200, 100))

    response = client.get(f"/jobs/{TASK}/note/image-crop", params={"src": "note_0001.jpg"}, headers=HEADERS)

    assert response.status_code == 200
    assert response.json()["width"] == 200
    assert response.json()["file"] == "note_0001.jpg"


def test_post_cuts_the_picture(client, artifacts):
    four_corners("note_0001.jpg", (200, 100))

    response = client.post(
        f"/jobs/{TASK}/note/image-crop",
        json={"src": "note_0001.jpg", "box": [0.5, 0, 1, 0.5]},
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert (frames(TASK) / response.json()["file"]).is_file()


def test_post_without_a_box_restores_the_whole_picture(client, artifacts):
    four_corners("note_0001.jpg", (200, 100))

    response = client.post(f"/jobs/{TASK}/note/image-crop", json={"src": "note_0001.jpg"}, headers=HEADERS)

    assert response.status_code == 200
    assert response.json()["file"] == "note_0001.jpg"
    assert cut_files() == []


def test_get_without_a_picture_is_a_400_in_chinese(client, artifacts):
    response = client.get(f"/jobs/{TASK}/note/image-crop", headers=HEADERS)

    assert response.status_code == 400
    assert "没有给出" in response.json()["detail"]


def test_get_of_a_missing_picture_is_a_404_in_chinese(client, artifacts):
    response = client.get(f"/jobs/{TASK}/note/image-crop", params={"src": "missing.jpg"}, headers=HEADERS)

    assert response.status_code == 404
    assert "找不到" in response.json()["detail"]


def test_post_of_a_bad_box_is_a_400_in_chinese(client, artifacts):
    four_corners("note_0001.jpg", (200, 100))

    response = client.post(
        f"/jobs/{TASK}/note/image-crop",
        json={"src": "note_0001.jpg", "box": [0, 0, 0.01, 0.01]},
        headers=HEADERS,
    )

    assert response.status_code == 400
    assert "选区" in response.json()["detail"]


def test_post_without_a_picture_is_a_400(client, artifacts):
    response = client.post(f"/jobs/{TASK}/note/image-crop", json={"box": None}, headers=HEADERS)

    assert response.status_code == 400


def test_another_clients_task_is_a_404(client, artifacts, monkeypatch):
    four_corners("note_0001.jpg", (200, 100))
    monkeypatch.setattr(local_job_edit, "request_client_id", lambda request: "desktop-b")

    seen = client.get(f"/jobs/{TASK}/note/image-crop", params={"src": "note_0001.jpg"}, headers=HEADERS)
    cut = client.post(
        f"/jobs/{TASK}/note/image-crop",
        json={"src": "note_0001.jpg", "box": [0.5, 0, 1, 0.5]},
        headers=HEADERS,
    )

    assert seen.status_code == 404
    assert cut.status_code == 404
    assert cut_files() == []
