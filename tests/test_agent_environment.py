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
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.routers.local_agent as local_agent
from backend.core import env_settings, job_store, runtime_paths, test_copy
from scripts import fluentflow_mcp_server as mcp
from scripts.fluentflow_mcp import core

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
    for name in ("FLUENTFLOW_DATA_DIR", "HF_HOME", "HF_HUB_CACHE", "FLUENTFLOW_LOCAL_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(runtime_paths, "FROM_ENV_FILE", set())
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

def test_the_folders_in_use_and_where_each_comes_from(client, env_file):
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
    assert isinstance(answer["port"]["in_effect"], int)
    assert answer["port"]["default"] == 8000
    assert "安装脚本" in answer["port"]["change_with"]


def test_a_value_from_the_environment_says_so(client, env_file, monkeypatch):
    env_file.write_text("HF_HOME=/models/shell\n", encoding="utf-8")
    monkeypatch.setenv("FLUENTFLOW_DATA_DIR", "/from/shell")
    monkeypatch.setenv("HF_HOME", "/models/shell")
    runtime_paths.FROM_ENV_FILE.update({"HF_HOME"})

    answer = _environment(client)

    assert answer["data_dir"]["in_effect"] == "/from/shell"
    assert answer["data_dir"]["source"] == "environment"
    assert answer["model_dir"]["in_effect"] == "/models/shell"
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

    assert answer["data_dir"]["in_effect"] == "/from/shell"
    assert answer["data_dir"]["source"] == "environment"
    assert answer["data_dir"]["in_env_file"] == "/from/file"
    assert answer["data_dir"]["overridden_by_environment"] is True
    assert answer["data_dir"]["restart_needed"] is False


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


def test_an_empty_string_puts_the_default_back(client, env_file):
    env_file.write_text("FLUENTFLOW_DATA_DIR=/old/place\nHF_HOME=/models/old\n", encoding="utf-8")

    body = _update(client, {"data_dir": ""}).json()

    assert body["changed"]["data_dir"]["to"] is None
    assert "FLUENTFLOW_DATA_DIR" not in runtime_paths.read_env_file(env_file)
    assert runtime_paths.read_env_file(env_file)["HF_HOME"] == "/models/old"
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
    env_file.write_text(f'FLUENTFLOW_DATA_DIR="{target}"\n', encoding="utf-8")
    before = env_file.read_text(encoding="utf-8")

    body = _update(client, {"data_dir": str(target)}).json()

    assert body["changed"] == {}
    assert body["restart_required"] is False
    assert env_file.read_text(encoding="utf-8") == before


def test_only_the_folder_that_really_changes_is_reported(client, env_file, tmp_path):
    right = tmp_path / "already"
    env_file.write_text(f'FLUENTFLOW_DATA_DIR="{right.resolve()}"\n', encoding="utf-8")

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


def test_a_relative_path_is_refused(client, env_file):
    answer = _update(client, {"data_dir": "relative/data"})

    assert answer.status_code == 400
    assert "绝对路径" in answer.json()["detail"]
    assert not env_file.exists()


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
