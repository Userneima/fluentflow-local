"""Where FluentFlow keeps its data and its models, and moving those two (plan
2026-11-29, phase 3B).

Requirements:

- ``get_environment`` names the data folder, the model folder (HF_HOME and the
  hub cache the models really live in), the port and the install folder, each
  with where its value comes from (the process environment, ``.env``, or the
  product's default), the default value, and whether ``.env`` already says
  something this service has not taken (a restart would);
- an environment variable outside ``.env`` wins over the file's line, and the
  answer says so;
- ``update_environment`` writes only FLUENTFLOW_DATA_DIR and HF_HOME, into the
  repository's ``.env``, leaving every other line as it was;
- the new value takes effect after a restart, never by itself: the running
  service keeps its folders, and the answer says the restart is needed;
- a change is refused, before anything is written, while a task is being worked
  on, for a relative path, for a folder inside the code or install folder, and
  for a folder that cannot be made or written;
- the old value is kept (a copy of ``.env`` and ``how_to_revert``), and an
  empty string puts the default back;
- a failed write leaves ``.env`` as it was;
- the port is read only: it is refused as a change, and the answer says the
  install script changes it;
- the launchers read the line written here the same way (the same rule, checked
  against the shell copy);
- a test copy refuses, since ``.env`` belongs to the real install.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.routers.local_agent as local_agent
from backend.core import env_settings, job_store, local_config, release_check, runtime_paths, test_copy
from scripts import fluentflow_mcp_server as mcp
from scripts.fluentflow_mcp import core

# A one-folder install's references, with this system's separator as the
# installers write them (a "/" stays in the expanded path on Windows).
HOME_DATA = "${FLUENTFLOW_HOME}" + os.sep + "data"
HOME_MODELS = "${FLUENTFLOW_HOME}" + os.sep + "models"

ROOT = Path(__file__).resolve().parents[1]
_TOKEN = "environment-token"


@pytest.fixture(autouse=True)
def only_the_tasks_a_test_names(monkeypatch):
    """The busy check reads every task in the test database, and the tasks
    other modules leave behind would refuse these changes; each test that cares
    names its own records."""
    monkeypatch.setattr(env_settings, "list_job_states", lambda: [])


@pytest.fixture()
def env_file(tmp_path, monkeypatch) -> Path:
    """A repository .env of its own, and no data/model variable from outside it."""
    path = tmp_path / ".env"
    monkeypatch.setattr(runtime_paths, "project_env_file", lambda: path)
    from backend.core.output_folder import LINK_ROOT_ENV

    monkeypatch.setattr(runtime_paths, "default_app_data_root", lambda: tmp_path / "default-data")
    monkeypatch.setattr(runtime_paths, "default_huggingface_home", lambda: tmp_path / "default-models")
    # pin_running_paths writes even variables absent at setup. Track those too:
    # delenv alone records nothing for a name that did not exist.
    for name in [*(key for key, _ in runtime_paths._PINNED_FOLDERS), LINK_ROOT_ENV, "FLUENTFLOW_LOCAL_PORT"]:
        if name not in os.environ:
            monkeypatch.setenv(name, "")
    for name in ("FLUENTFLOW_DATA_DIR", "HF_HOME", "HF_HUB_CACHE", "FLUENTFLOW_LOCAL_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(runtime_paths, "FROM_ENV_FILE", set())
    monkeypatch.setattr(runtime_paths, "PINNED_BY_SERVICE", set())
    return path


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    app = FastAPI()
    app.include_router(local_agent.router)
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"x-fluentflow-access-token": _TOKEN}


def _environment(client) -> dict:
    response = client.get("/agent/v1/environment", headers=_headers())
    assert response.status_code == 200, response.text
    return response.json()


def _update(client, changes: dict) -> dict:
    return client.post("/agent/v1/environment", headers=_headers(), json={"changes": changes})


# ── reading ─────────────────────────────────────────────────────────────────

def test_the_folders_in_use_and_where_each_comes_from(client, env_file, monkeypatch):
    monkeypatch.setattr(release_check, "PROJECT_ROOT", env_file.parent / "code")
    answer = _environment(client)

    assert answer["ok"] is True
    assert answer["env_file"] == str(env_file)
    assert answer["data_dir"]["in_effect"] == str(runtime_paths.app_data_root())
    assert answer["data_dir"]["source"] == "default"
    assert answer["data_dir"]["default"] == str(runtime_paths.default_app_data_root())
    assert answer["data_dir"]["env"] == "FLUENTFLOW_DATA_DIR"
    assert answer["model_dir"]["in_effect"] == str(runtime_paths.default_huggingface_home())
    assert answer["model_dir"]["source"] == "default"
    # The models really live in the hub cache, not the HF_HOME root.
    assert answer["model_dir"]["hub_cache"]["in_effect"] == str(
        runtime_paths.default_huggingface_home() / "hub")
    assert answer["install_folder"]
    assert answer["install_folder_source"] == "project_root"
    assert isinstance(answer["port"]["in_effect"], int)
    assert answer["port"]["default"] == 8000
    assert "安装脚本" in answer["port"]["change_with"]


def test_a_value_from_the_environment_says_so(client, env_file, monkeypatch):
    env_file.write_text("HF_HOME=/models/shell\n", encoding="utf-8")
    monkeypatch.setenv("FLUENTFLOW_DATA_DIR", "/from/shell")
    monkeypatch.setenv("HF_HOME", "/models/shell")
    runtime_paths.FROM_ENV_FILE.update({"HF_HOME"})

    answer = _environment(client)

    assert answer["data_dir"]["in_effect"] == str(Path("/from/shell"))
    assert answer["data_dir"]["source"] == "environment"
    assert answer["model_dir"]["in_effect"] == str(Path("/models/shell"))
    assert answer["model_dir"]["source"] == ".env"  # this process took it from the file
    assert answer["model_dir"]["restart_needed"] is False


def test_a_dotenv_line_the_service_has_not_taken_says_a_restart_applies_it(client, env_file):
    env_file.write_text("HF_HOME=/models/new\nFLUENTFLOW_LOCAL_PORT=8123\n", encoding="utf-8")

    answer = _environment(client)

    assert answer["model_dir"]["source"] == ".env"
    assert answer["model_dir"]["in_env_file"] == "/models/new"
    assert answer["model_dir"]["restart_needed"] is True
    assert answer["port"]["in_env_file"] == "8123"
    assert answer["port"]["restart_needed"] is True


def test_a_variable_outside_dotenv_wins_and_the_answer_says_so(client, env_file, monkeypatch):
    env_file.write_text("FLUENTFLOW_DATA_DIR=/from/file\n", encoding="utf-8")
    monkeypatch.setenv("FLUENTFLOW_DATA_DIR", "/from/shell")

    answer = _environment(client)

    assert answer["data_dir"]["in_effect"] == str(Path("/from/shell"))
    assert answer["data_dir"]["source"] == "environment"
    assert answer["data_dir"]["in_env_file"] == "/from/file"
    assert answer["data_dir"]["overridden_by_environment"] is True
    assert answer["data_dir"]["restart_needed"] is False


def test_pinning_keeps_the_folders_when_dotenv_later_names_another(env_file):
    """A service that started on the default folder must keep it: workflow_status
    (every request) and ai_summarizer re-read .env, and they fill in a name the
    process does not have."""
    pinned = runtime_paths.pin_running_paths()
    data = runtime_paths.app_data_root()
    job_db = runtime_paths.default_job_db_path()
    home = runtime_paths.huggingface_home()
    assert Path(pinned["FLUENTFLOW_DATA_DIR"]) == Path(os.path.abspath(data))
    assert Path(pinned["HF_HOME"]) == Path(os.path.abspath(home))

    env_file.write_text('FLUENTFLOW_DATA_DIR="/elsewhere"\nHF_HOME="/models/elsewhere"\n', encoding="utf-8")
    runtime_paths.load_project_env(env_file)

    assert runtime_paths.app_data_root() == data
    assert runtime_paths.default_job_db_path() == job_db
    assert runtime_paths.huggingface_home() == home
    assert runtime_paths.huggingface_cache_root() == home / "hub"


def test_a_pinned_folder_is_reported_as_the_default_not_the_environment(client, env_file):
    pinned = runtime_paths.pin_running_paths()

    answer = _environment(client)

    assert answer["data_dir"]["in_effect"] == pinned["FLUENTFLOW_DATA_DIR"]
    assert answer["data_dir"]["source"] == "default"
    assert answer["model_dir"]["hub_cache"]["source"] == "default"


def test_a_workflow_status_read_after_dotenv_changes_keeps_the_folders(env_file, monkeypatch):
    """``workflow_status`` calls ``load_project_env`` on every request."""
    from backend.core import cut_judge, local_config, visual_note_channel, workflow_status

    monkeypatch.setattr(local_config, "DEFAULT_ENV_PATH", env_file)
    unavailable = visual_note_channel.Channel(
        name=visual_note_channel.CHANNEL_ANTHROPIC_KEY, label="anthropic", model="",
        unavailable_reason="no", write=lambda *a, **k: None)
    monkeypatch.setattr(cut_judge, "choose", lambda *a, **k: None)
    monkeypatch.setattr(visual_note_channel, "resolve_channel", lambda *a, **k: unavailable)
    monkeypatch.setattr(workflow_status, "local_ai_kwargs", lambda **k: {})
    monkeypatch.setattr(workflow_status, "diarization_status", lambda: {"available": True})
    monkeypatch.setattr(workflow_status, "_lark_cli_ready", lambda: True)
    monkeypatch.setattr(workflow_status, "get_preference", lambda name: None)
    runtime_paths.pin_running_paths()
    data = runtime_paths.app_data_root()
    env_file.write_text('FLUENTFLOW_DATA_DIR="/elsewhere"\n', encoding="utf-8")

    workflow_status.workflow_status()

    assert runtime_paths.app_data_root() == data


# ── writing ─────────────────────────────────────────────────────────────────

def test_moving_the_data_folder_writes_one_line_and_leaves_the_rest(client, env_file, tmp_path):
    env_file.write_text(
        "# 我自己的设置\nFLUENTFLOW_ACCESS_TOKEN=abc123\nFLUENTFLOW_LOCAL_PORT=8123\n", encoding="utf-8")
    target = tmp_path / "somewhere else"

    answer = _update(client, {"data_dir": str(target)})

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["changed"] == {
        "data_dir": {"env": "FLUENTFLOW_DATA_DIR", "from": None, "to": str(target.resolve())},
    }
    assert body["restart_required"] is True
    assert body["after_restart"] == {"data_dir": str(target.resolve())}
    assert target.is_dir()
    text = env_file.read_text(encoding="utf-8")
    assert "# 我自己的设置" in text
    assert "FLUENTFLOW_ACCESS_TOKEN=abc123" in text
    assert "FLUENTFLOW_LOCAL_PORT=8123" in text
    assert runtime_paths.read_env_file(env_file)["FLUENTFLOW_DATA_DIR"] == str(target.resolve())
    # Not applied by itself: this service still uses the folder it started with.
    assert runtime_paths.app_data_root() != target.resolve()
    assert body["in_effect_now"]["data_dir"] == str(runtime_paths.app_data_root())


def test_the_old_value_and_a_copy_of_dotenv_are_kept(client, env_file, tmp_path):
    env_file.write_text("FLUENTFLOW_DATA_DIR=/old/place\n", encoding="utf-8")
    backup_expected = env_file.read_text(encoding="utf-8")

    body = _update(client, {"data_dir": str(tmp_path / "new place")}).json()

    assert body["changed"]["data_dir"]["from"] == "/old/place"
    assert body["how_to_revert"]["data_dir"]["argument"] == "/old/place"
    assert "/old/place" in body["how_to_revert"]["data_dir"]["says"]
    assert body["backup"] and Path(body["backup"]).read_text(encoding="utf-8") == backup_expected


def test_an_empty_string_puts_the_default_back(client, env_file, monkeypatch):
    env_file.write_text("FLUENTFLOW_DATA_DIR=/old/place\nHF_HOME=/models/old\n", encoding="utf-8")
    # The service started on /old/place; removing the line is not "back" there.
    monkeypatch.setenv("FLUENTFLOW_DATA_DIR", "/old/place")
    runtime_paths.FROM_ENV_FILE.update({"FLUENTFLOW_DATA_DIR"})

    body = _update(client, {"data_dir": ""}).json()

    assert body["changed"]["data_dir"]["to"] is None
    assert "FLUENTFLOW_DATA_DIR" not in runtime_paths.read_env_file(env_file)
    assert runtime_paths.read_env_file(env_file)["HF_HOME"] == "/models/old"
    assert body["in_effect_now"]["data_dir"] == str(Path("/old/place"))
    assert body["after_restart"]["data_dir"] == str(runtime_paths.default_app_data_root())
    assert body["how_to_revert"]["data_dir"]["argument"] == "/old/place"


def test_both_folders_in_one_call_and_a_missing_one_is_made(client, env_file, tmp_path):
    data = tmp_path / "data" / "nested"
    models = tmp_path / "models"

    body = _update(client, {"data_dir": str(data), "model_dir": str(models)}).json()

    assert data.is_dir() and models.is_dir()
    assert body["changed"]["data_dir"]["to"] == str(data.resolve())
    assert body["changed"]["model_dir"]["to"] == str(models.resolve())
    values = runtime_paths.read_env_file(env_file)
    assert values["FLUENTFLOW_DATA_DIR"] == str(data.resolve())
    assert values["HF_HOME"] == str(models.resolve())
    assert body["after_restart"] == {"data_dir": str(data.resolve()), "model_dir": str(models.resolve())}


def test_a_line_already_in_dotenv_is_not_written_again(client, env_file, tmp_path):
    target = tmp_path / "same"
    env_file.write_text(f"FLUENTFLOW_DATA_DIR='{target}'\n", encoding="utf-8")
    before = env_file.read_text(encoding="utf-8")

    body = _update(client, {"data_dir": str(target)}).json()

    assert body["changed"] == {}
    assert body["restart_required"] is False
    assert env_file.read_text(encoding="utf-8") == before


def test_only_the_folder_that_really_changes_is_reported(client, env_file, tmp_path):
    right = tmp_path / "already"
    env_file.write_text(f"FLUENTFLOW_DATA_DIR='{right.resolve()}'\n", encoding="utf-8")

    body = _update(client, {"data_dir": str(right), "model_dir": str(tmp_path / "models")}).json()

    assert set(body["changed"]) == {"model_dir"}
    assert set(body["how_to_revert"]) == {"model_dir"}
    assert set(body["after_restart"]) == {"model_dir"}


def test_a_second_line_for_the_same_name_is_left_as_one(client, env_file, tmp_path):
    env_file.write_text(
        "FLUENTFLOW_DATA_DIR=/first\nHF_HOME=/models\nFLUENTFLOW_DATA_DIR=/second\n", encoding="utf-8")

    _update(client, {"data_dir": str(tmp_path / "third")})

    text = env_file.read_text(encoding="utf-8")
    assert text.count("FLUENTFLOW_DATA_DIR=") == 1
    assert "HF_HOME=/models" in text
    assert runtime_paths.read_env_file(env_file)["FLUENTFLOW_DATA_DIR"] == str((tmp_path / "third").resolve())


# ── a Windows one-folder install ────────────────────────────────────────────

def test_a_one_folder_install_moves_out_and_back_with_the_answer(client, env_file, tmp_path, monkeypatch):
    """The installer writes ``${FLUENTFLOW_HOME}\\data`` and ``…\\models`` inside
    the install folder, with the code one level down (``app``): those are the
    install's own places, and a revert has to write the same line back."""
    home = tmp_path / "FluentFlow"
    code = home / "app"
    code.mkdir(parents=True)
    (home / ".fluentflow-home").write_text("", encoding="utf-8")  # the one-folder marker
    (home / "data").mkdir()
    (home / "models").mkdir()
    for module in (runtime_paths, local_config, release_check):
        monkeypatch.setattr(module, "PROJECT_ROOT", code)
    monkeypatch.setenv("FLUENTFLOW_HOME", str(home))
    assert release_check.install_folder() == home
    assert _environment(client)["install_folder_source"] == ".fluentflow-home"
    env_file.write_text(
        f'FLUENTFLOW_DATA_DIR="{HOME_DATA}"\nHF_HOME="{HOME_MODELS}"\n', encoding="utf-8")

    first = _update(client, {"data_dir": str(tmp_path / "elsewhere")})
    assert first.status_code == 200, first.text
    assert first.json()["changed"]["data_dir"]["from"] == HOME_DATA
    back = _update(client, {"data_dir": first.json()["how_to_revert"]["data_dir"]["argument"]})
    assert back.status_code == 200, back.text
    assert back.json()["changed"]["data_dir"]["to"] == HOME_DATA

    # Twice, as the same line has to be accepted again.
    second = _update(client, {"data_dir": str(tmp_path / "elsewhere2")})
    assert second.status_code == 200, second.text
    back_again = _update(client, {"data_dir": second.json()["how_to_revert"]["data_dir"]["argument"]})
    assert back_again.status_code == 200, back_again.text
    assert runtime_paths.read_env_file(env_file, expand=False)["FLUENTFLOW_DATA_DIR"] == HOME_DATA
    assert runtime_paths.read_env_file(env_file)["FLUENTFLOW_DATA_DIR"] == str((home / "data").resolve())


def test_a_dotenv_reference_is_reported_as_written_and_as_what_it_means(client, env_file, tmp_path, monkeypatch):
    home = tmp_path / "FluentFlow"
    (home / "data").mkdir(parents=True)
    monkeypatch.setenv("FLUENTFLOW_HOME", str(home))
    monkeypatch.setattr(runtime_paths, "PROJECT_ROOT", home / "app")
    env_file.write_text(f'FLUENTFLOW_DATA_DIR="{HOME_DATA}"\n', encoding="utf-8")

    data_dir = _environment(client)["data_dir"]

    assert data_dir["in_env_file"] == HOME_DATA
    assert data_dir["in_env_file_resolves_to"] == str((home / "data").resolve())


# ── refusals, with nothing written ──────────────────────────────────────────

def test_a_running_task_stops_the_change(client, env_file, monkeypatch):
    env_file.write_text("FLUENTFLOW_ACCESS_TOKEN=abc\n", encoding="utf-8")
    before = env_file.read_text(encoding="utf-8")
    task_id = "environment-running"
    job_store.upsert_job(task_id=task_id, status="running", client_id="local-single-user", stage="transcribe")
    try:
        monkeypatch.setattr(env_settings, "list_job_states", lambda: [job_store.get_job(task_id)])

        answer = _update(client, {"data_dir": "/tmp/elsewhere"})
    finally:
        job_store.delete_jobs([task_id], client_id="local-single-user")

    assert answer.status_code == 400
    assert "还有 1 个任务在处理" in answer.json()["detail"]
    assert env_file.read_text(encoding="utf-8") == before


def test_a_port_is_not_changeable_and_says_where_it_is(client, env_file):
    env_file.write_text("FLUENTFLOW_LOCAL_PORT=8123\n", encoding="utf-8")

    answer = _update(client, {"port": 9000})

    assert answer.status_code == 400
    assert "安装脚本" in answer.json()["detail"]
    assert env_file.read_text(encoding="utf-8") == "FLUENTFLOW_LOCAL_PORT=8123\n"


def test_a_folder_set_by_the_environment_is_not_written_to_dotenv(client, env_file, monkeypatch, tmp_path):
    # The relaunched service inherits the variable, so .env would never be the
    # one that decides; the answer must not promise the new folder.
    monkeypatch.setenv("FLUENTFLOW_DATA_DIR", str(tmp_path / "from-environment"))
    answer = client.post("/agent/v1/environment", headers=_headers(),
                         json={"changes": {"data_dir": str(tmp_path / "elsewhere")}})

    assert answer.status_code == 400 and "环境变量" in answer.json()["detail"]


def test_a_relative_path_is_refused(client, env_file):
    answer = _update(client, {"data_dir": "relative/data"})

    assert answer.status_code == 400
    assert "绝对路径" in answer.json()["detail"]
    assert not env_file.exists()


@pytest.mark.parametrize("key", ["data_dir", "model_dir"])
def test_only_dedicated_folders_below_shared_roots_are_allowed(client, env_file, tmp_path, monkeypatch, key):
    home = tmp_path / "users" / "person"
    home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    shared = home / ("AppData" if os.name == "nt" else "Library")
    for root in (Path(tmp_path.anchor), home, shared):
        response = _update(client, {key: str(root)})
        assert response.status_code == 400
        assert "专用子目录" in response.json()["detail"]
        assert not env_file.exists()
    assert not shared.exists()
    dedicated = shared / "FluentFlow" / key
    assert _update(client, {key: str(dedicated)}).status_code == 200
    assert dedicated.is_dir()


def test_protected_root_alias_and_legacy_revert(client, env_file, tmp_path, monkeypatch):
    home = tmp_path / "users" / "person"
    home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(home, target_is_directory=True)
    except OSError:
        pytest.skip("Cannot create symlinks here")
    monkeypatch.setenv("FLUENTFLOW_HOME", str(alias))
    assert _update(client, {"model_dir": "${FLUENTFLOW_HOME}"}).status_code == 400
    assert not env_file.exists()
    env_file.write_bytes(f"HF_HOME={alias}\n".encode())
    result = _update(client, {"model_dir": str(home / "models")}).json()
    assert result["how_to_revert"]["model_dir"]["argument"] is None
    assert Path(result["backup"]).read_bytes() == f"HF_HOME={alias}\n".encode()


def test_a_folder_inside_the_code_folder_is_refused_and_not_made(client, env_file):
    inside = ROOT / "environment-test-folder"

    answer = _update(client, {"data_dir": str(inside)})

    assert answer.status_code == 400
    assert "代码目录" in answer.json()["detail"]
    assert not inside.exists()
    assert not env_file.exists()


def test_a_folder_that_cannot_be_made_is_refused_with_why(client, env_file, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("not a folder", encoding="utf-8")

    answer = _update(client, {"data_dir": str(blocker / "data")})

    assert answer.status_code == 400
    assert "建不了" in answer.json()["detail"]
    assert not env_file.exists()


def test_a_folder_that_cannot_be_written_is_refused(client, env_file, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        if os.access(locked, os.W_OK):  # running as root: every folder is writable
            pytest.skip("this user can write any folder")
        answer = _update(client, {"data_dir": str(locked)})
    finally:
        locked.chmod(0o700)

    assert answer.status_code == 400
    assert "不能写入" in answer.json()["detail"]
    assert not env_file.exists()


def test_a_write_that_fails_leaves_dotenv_as_it_was(client, env_file, tmp_path):
    """``.env`` is a folder here: the rename over it fails, and neither the
    target nor a half-written temporary file is left behind."""
    env_file.mkdir()

    answer = _update(client, {"data_dir": str(tmp_path / "elsewhere")})

    assert answer.status_code == 400
    assert env_file.is_dir() and not any(env_file.iterdir())
    assert not list(tmp_path.glob(".env.*.tmp"))


def test_a_failed_write_removes_the_copy_it_made(client, env_file, tmp_path, monkeypatch):
    env_file.write_text("FLUENTFLOW_ACCESS_TOKEN=abc\n", encoding="utf-8")

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(env_settings, "_write_env", broken)

    answer = _update(client, {"data_dir": str(tmp_path / "elsewhere")})

    assert answer.status_code == 400
    assert "disk full" in answer.json()["detail"]
    assert env_file.read_text(encoding="utf-8") == "FLUENTFLOW_ACCESS_TOKEN=abc\n"
    assert not list(tmp_path.glob(".env.bak-*"))


def test_a_value_that_is_not_a_path_is_refused(client, env_file):
    answer = _update(client, {"data_dir": 5})

    assert answer.status_code == 400
    assert "字符串" in answer.json()["detail"]
    assert not env_file.exists()


def test_the_two_folders_may_not_be_the_same_or_nested(client, env_file, tmp_path):
    same = _update(client, {"data_dir": str(tmp_path / "one"), "model_dir": str(tmp_path / "one")})
    nested = _update(client, {"data_dir": str(tmp_path / "two"), "model_dir": str(tmp_path / "two" / "models")})
    inside = _update(client, {"data_dir": str(tmp_path / "three" / "data"), "model_dir": str(tmp_path / "three")})

    assert same.status_code == 400 and "不能是同一个目录" in same.json()["detail"]
    assert nested.status_code == 400 and "不能是同一个目录" in nested.json()["detail"]
    assert inside.status_code == 400 and "不能是同一个目录" in inside.json()["detail"]
    assert not env_file.exists()
    assert not (tmp_path / "one").exists() and not (tmp_path / "two").exists()


def test_two_saves_at_once_cannot_leave_the_two_folders_on_one_place(env_file, tmp_path):
    """Each save alone looks fine; judged against the file the other one wrote,
    the second must be refused. Without that, the Windows uninstaller would
    remove the model folder that now holds the task data too."""
    shared = str((tmp_path / "shared").resolve())
    outcomes: list[Any] = []
    barrier = threading.Barrier(2)

    def save(changes: dict) -> None:
        barrier.wait(timeout=5)
        try:
            outcomes.append(("ok", env_settings.update_environment(changes)))
        except ValueError as exc:
            outcomes.append(("refused", str(exc)))

    threads = [
        threading.Thread(target=save, args=({"data_dir": shared},)),
        threading.Thread(target=save, args=({"model_dir": shared},)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert sorted(outcome for outcome, _ in outcomes) == ["ok", "refused"]
    refusal = next(value for outcome, value in outcomes if outcome == "refused")
    assert "不能是同一个目录" in refusal
    values = runtime_paths.read_env_file(env_file)
    data = values.get("FLUENTFLOW_DATA_DIR")
    models = values.get("HF_HOME")
    assert data != shared or models != shared
    assert not (data and models and (data == models or data.startswith(models + os.sep)
                                     or models.startswith(data + os.sep)))


def test_a_target_that_is_a_file_is_named(client, env_file, tmp_path):
    target = tmp_path / "a-file"
    target.write_text("not a folder", encoding="utf-8")

    answer = _update(client, {"data_dir": str(target)})

    assert answer.status_code == 400
    assert "是一个文件，不是文件夹" in answer.json()["detail"]
    assert not env_file.exists()


def test_a_refused_second_folder_leaves_no_folder_behind(client, env_file, tmp_path):
    """Nothing is made while the values are being checked."""
    target = tmp_path / "made" / "data"

    answer = _update(client, {"data_dir": str(target), "model_dir": "relative/models"})

    assert answer.status_code == 400
    assert not (tmp_path / "made").exists()
    assert not env_file.exists()


def test_a_failed_save_removes_the_folder_it_made(client, env_file, tmp_path, monkeypatch):
    env_file.write_text("FLUENTFLOW_ACCESS_TOKEN=abc\n", encoding="utf-8")
    target = tmp_path / "made" / "data"

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(env_settings, "_write_env", broken)

    answer = _update(client, {"data_dir": str(target)})

    assert answer.status_code == 400
    assert "disk full" in answer.json()["detail"]
    assert not (tmp_path / "made").exists()
    assert env_file.read_text(encoding="utf-8") == "FLUENTFLOW_ACCESS_TOKEN=abc\n"


def test_the_answer_names_tasks_waiting_for_the_agent_to_judge_their_cut(
        client, env_file, tmp_path, monkeypatch):
    waiting = "environment-waiting-cut"
    job_store.upsert_job(
        task_id=waiting, status="completed", client_id="local-single-user",
        result={"agent_cut": {"status": "waiting"}})
    try:
        monkeypatch.setattr(env_settings, "list_job_states", lambda: [job_store.get_job(waiting)])

        answer = _update(client, {"data_dir": str(tmp_path / "elsewhere")})
    finally:
        job_store.delete_jobs([waiting], client_id="local-single-user")

    assert answer.status_code == 200, answer.text
    notes = "\n".join(answer.json()["notes"])
    assert waiting in notes and "判断剪辑" in notes


def test_the_answer_says_the_backup_holds_the_access_token(client, env_file, tmp_path):
    env_file.write_text("FLUENTFLOW_ACCESS_TOKEN=abc\n", encoding="utf-8")

    answer = _update(client, {"data_dir": str(tmp_path / "elsewhere")})

    assert answer.status_code == 200
    assert "访问令牌" in "\n".join(answer.json()["notes"])


def test_a_backup_that_fails_leaves_no_half_copy(client, env_file, tmp_path, monkeypatch):
    env_file.write_text("FLUENTFLOW_ACCESS_TOKEN=abc\n", encoding="utf-8")

    def half_copy(_source, target, **_kwargs):
        Path(target).write_text("half", encoding="utf-8")
        raise OSError("no space left")

    monkeypatch.setattr(env_settings.shutil, "copy2", half_copy)

    answer = _update(client, {"data_dir": str(tmp_path / "elsewhere")})

    assert answer.status_code == 400
    assert "备份" in answer.json()["detail"]
    assert not list(tmp_path.glob(".env.bak-*"))
    assert not (tmp_path / "elsewhere").exists()


def test_a_test_copy_refuses(client, env_file, monkeypatch):
    monkeypatch.setenv(test_copy.ENV, "1")
    test_copy.reset()
    try:
        answer = _update(client, {"data_dir": "/tmp/elsewhere"})
    finally:
        test_copy.reset()

    assert answer.status_code == 400
    assert "测试副本" in answer.json()["detail"]
    assert not env_file.exists()


def test_a_dotenv_port_that_is_not_the_one_in_use_waits_for_a_restart(client, env_file, monkeypatch):
    """A launcher may start `uvicorn --port` and a later `load_project_env`
    fills the variable in from .env: the variable says 9000 while the service
    still answers on its own port."""
    env_file.write_text("FLUENTFLOW_LOCAL_PORT=9000\n", encoding="utf-8")
    monkeypatch.setenv("FLUENTFLOW_LOCAL_PORT", "9000")
    runtime_paths.FROM_ENV_FILE.add("FLUENTFLOW_LOCAL_PORT")

    answer = _environment(client)["port"]

    assert answer["in_use"] == 80
    assert answer["source"] == "command"
    assert answer["restart_needed"] is True
    assert answer["in_env_file"] == "9000"


def test_a_dotenv_port_that_is_the_one_in_use_needs_no_restart(client, env_file, monkeypatch):
    env_file.write_text("FLUENTFLOW_LOCAL_PORT=80\n", encoding="utf-8")
    monkeypatch.setenv("FLUENTFLOW_LOCAL_PORT", "80")
    runtime_paths.FROM_ENV_FILE.add("FLUENTFLOW_LOCAL_PORT")

    answer = _environment(client)["port"]

    assert answer["in_use"] == 80
    assert answer["source"] == ".env"
    assert answer["restart_needed"] is False


# ── the same rule in the launchers ──────────────────────────────────────────

_BASHES = sorted({b for b in ("/bin/bash", "/opt/homebrew/bin/bash", "/usr/local/bin/bash",
                              shutil.which("bash")) if b and os.path.isfile(b)})


@pytest.mark.skipif(sys.platform == "win32" or not _BASHES, reason="the macOS scripts, run by bash")
def test_the_launchers_read_the_written_line_the_same_way(client, env_file, tmp_path):
    target = tmp_path / 'a "quoted" \\ folder' / "data"
    assert _update(client, {"data_dir": str(target)}).status_code == 200
    expected = str(target.resolve())
    helper = ROOT / "launchers" / "macos" / "fluentflow-env.sh"
    script = f'set -euo pipefail; source "{helper}"; ff_env_file_value "{tmp_path}" FLUENTFLOW_DATA_DIR'
    for bash in _BASHES:
        result = subprocess.run([bash, "-c", script], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (bash, result.stderr)
        assert result.stdout == expected, bash


# ── the tools ───────────────────────────────────────────────────────────────

def test_the_mcp_tools_send_what_the_routes_name(monkeypatch):
    sent = []

    def fake(method, api_base, path, **kwargs):
        sent.append((method, path, kwargs.get("payload")))
        return {"ok": True}

    monkeypatch.setattr(core, "api_request", fake)

    mcp.get_environment()
    mcp.update_environment(data_dir="/data/here")
    mcp.update_environment(model_dir="/models/here")

    assert sent == [
        ("GET", "/agent/v1/environment", None),
        ("POST", "/agent/v1/environment", {"changes": {"data_dir": "/data/here"}}),
        ("POST", "/agent/v1/environment", {"changes": {"model_dir": "/models/here"}}),
    ]
    names = {tool["name"] for tool in mcp.TOOL_DEFINITIONS}
    assert {"get_environment", "update_environment"} <= names


@pytest.mark.parametrize("quote", ["'", '"'])
def test_folder_update_preserves_multiline_values_and_windows_newlines(client, env_file, tmp_path, quote):
    prefix = f'\ufeffOTHER={quote}first\r\nFLUENTFLOW_DATA_DIR=inside\r\nlast{quote}\r\n# keep\r\n'
    env_file.write_bytes((prefix + 'export FLUENTFLOW_DATA_DIR="old\r\nfolder"\r\nEND=1').encode())
    target = tmp_path / "new data"
    assert _update(client, {"data_dir": str(target)}).status_code == 200
    line = runtime_paths.env_line("FLUENTFLOW_DATA_DIR", str(target.resolve()))
    assert env_file.read_bytes() == (prefix + line + "\r\nEND=1").encode()
    assert runtime_paths.read_env_file(env_file)["OTHER"] == "first\nFLUENTFLOW_DATA_DIR=inside\nlast"


def test_unclosed_quote_cannot_swallow_a_new_folder_setting(client, env_file, tmp_path):
    original = b'OTHER="not closed\r\n'
    env_file.write_bytes(original)
    answer = _update(client, {"model_dir": str(tmp_path / "models")})
    assert answer.status_code == 400
    assert env_file.read_bytes() == original


@pytest.mark.skipif(not (shutil.which("pwsh") or shutil.which("powershell")), reason="needs PowerShell")
def test_windows_launcher_reads_the_saved_folder(client, env_file, tmp_path):
    target = tmp_path / "模型 cache's"
    env_file.write_bytes(b"# test\r\n")
    assert _update(client, {"model_dir": str(target)}).status_code == 200
    helper = ROOT / "launchers" / "windows" / "fluentflow-env.ps1"
    result = subprocess.run(
        [shutil.which("pwsh") or shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding = [Text.Encoding]::UTF8; . $env:TEST_HELPER; "
         "[Console]::Write((Get-FluentFlowEnvFileValue $env:TEST_REPO HF_HOME))"],
        env={**os.environ, "TEST_HELPER": str(helper), "TEST_REPO": str(tmp_path)},
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == str(target.resolve())
    assert env_file.read_bytes().endswith(b"\r\n")
