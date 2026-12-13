"""The settings an agent may read and change (plan 2026-11-29, phase 1).

Requirements:
- the same ten options the page saves can be read and changed, and the page
  reads back exactly what an agent saved;
- a name that is not an option, or a value the page would refuse, is an error,
  never silently dropped;
- a Key is taken from an environment variable or a file on this machine, never
  from the conversation, and no answer returns it;
- an empty source deletes the saved Key;
- ``check_model_key`` answers whether the saved Key works, in the page's words;
- the note writing rules can be read and put back, and a save names the version
  it was read at;
- ``get_settings`` shows whether each provider has a Key but never the Key;
- ``get_service_info`` says what version this is, on which port, from which
  folder, whether a task is running, and whether the speaker engine can run.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.routers.local_agent as local_agent
from backend.core import job_store, local_config, local_entry_guards, model_key_check
from backend.core import note_skills
from backend.routers.local_system import router as page_router
from scripts import fluentflow_mcp_server as mcp
from scripts.fluentflow_mcp import core

_TOKEN = "settings-token"


@pytest.fixture(autouse=True)
def read_no_developer_env(monkeypatch):
    """A developer's .env must not decide these tests: a provider key there
    would make a deleted key look configured, or a file key look unnecessary."""
    monkeypatch.setattr(local_config, "load_project_env", lambda: None)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def no_key_files_left_by_another_test():
    """The data folder is shared by this module's tests; a key file written by
    one test must not make the next test's "missing file" exist."""
    from backend.core import agent_settings

    shutil.rmtree(agent_settings.key_files_dir(), ignore_errors=True)
    yield


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_ACCESS_TOKEN", _TOKEN)
    app = FastAPI()
    app.include_router(local_agent.router)
    app.include_router(page_router)
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"x-fluentflow-access-token": _TOKEN}


def _get_settings(client) -> dict:
    response = client.get("/agent/v1/settings", headers=_headers())
    assert response.status_code == 200, response.text
    return response.json()


def _write_key_file(client, provider: str, secret: str) -> str:
    path = Path(_get_settings(client)["key_files"][provider])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(secret + "\n", encoding="utf-8")
    return str(path)


def _update(client, changes: dict) -> dict:
    response = client.post("/agent/v1/settings", headers=_headers(), json={"changes": changes})
    assert response.status_code == 200, response.text
    return response.json()


def test_an_option_saved_by_an_agent_is_the_value_the_page_reads(client):
    before = _get_settings(client)["preferences"]
    assert before["ai_provider"] is None and before["cpu_usage"] is None

    answer = _update(client, {"ai_provider": "qwen", "cpu_usage": "light"})

    assert answer["changed"]["ai_provider"] == {"from": None, "to": "qwen"}
    assert answer["changed"]["cpu_usage"] == {"from": None, "to": "light"}
    assert answer["before"]["ai_provider"] is None and answer["after"]["ai_provider"] == "qwen"

    page = client.get("/preferences").json()["preferences"]
    assert page["ai_provider"] == "qwen" and page["cpu_usage"] == "light"
    assert _get_settings(client)["preferences"]["ai_provider"] == "qwen"


def test_a_name_that_is_not_an_option_is_refused_and_nothing_is_saved(client):
    response = client.post(
        "/agent/v1/settings", headers=_headers(), json={"changes": {"ai_providerx": "qwen"}},
    )

    assert response.status_code == 400
    assert "ai_providerx" in response.json()["detail"]
    assert _get_settings(client)["preferences"]["ai_provider"] is None


@pytest.mark.parametrize(("changes", "word"), [
    ({"ai_provider": "nope"}, "服务商"),
    ({"cpu_usage": "turbo"}, "选项"),
    ({"processing_preset": "fastest"}, "选项"),
    ({"lark_export_route": "email"}, "飞书导出路线"),
    ({"video_cookies_browser": "netscape"}, "浏览器"),
])
def test_a_value_the_page_would_refuse_is_refused(client, changes, word):
    response = client.post("/agent/v1/settings", headers=_headers(), json={"changes": changes})

    assert response.status_code == 400
    assert word in response.json()["detail"]
    assert all(value is None for value in _get_settings(client)["preferences"].values())


def test_a_key_from_an_environment_variable_is_configured_and_never_returned(client, monkeypatch):
    secret = "sk-deepseek-from-env-123"
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)

    answer = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": "env:DEEPSEEK_API_KEY"},
    ).json()

    assert answer["ok"] is True and answer["action"] == "saved"
    assert answer["configured"] is True and answer["saved_in_settings"] is True
    # The variable still holds one, so it would keep working after a delete.
    assert answer["from_environment"] is True
    assert secret not in json.dumps(answer, ensure_ascii=False)

    settings = _get_settings(client)
    assert settings["keys_configured"]["deepseek"] is True
    assert secret not in json.dumps(settings, ensure_ascii=False)
    assert client.get("/credentials/status").json()["deepseek_api_key_configured"] is True


def test_a_qwen_key_is_saved_where_the_page_saves_it_and_deleting_clears_both(client, monkeypatch):
    """The page saves ``dashscope_api_key``; the older ``qwen_api_key`` is the
    same key. An agent writing or deleting only one left the page and the
    actual writer disagreeing."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("QWEN_API_KEY", raising=False)
    client.post("/credentials", json={"dashscope_api_key": "sk-from-the-page"})
    agent_key = _write_key_file(client, "qwen", "sk-from-the-agent")

    saved = client.post("/agent/v1/settings/model-key", headers=_headers(),
                        json={"provider": "qwen", "source": f"file:{agent_key}"}).json()

    assert saved["action"] == "saved" and saved["configured"] is True
    secrets = local_config.load_config()["secrets"]
    assert secrets["dashscope_api_key"] == "sk-from-the-agent"
    assert "qwen_api_key" not in secrets
    # The page's status and the key the writer would use are the same key.
    assert client.get("/credentials/status").json()["dashscope_api_key_configured"] is True
    assert local_config.get_sensitive_setting("qwen_api_key") == "sk-from-the-agent"

    # A later change on the page wins now that both write the same field.
    client.post("/credentials", json={"dashscope_api_key": "sk-from-the-page-again"})
    assert local_config.get_sensitive_setting("qwen_api_key") == "sk-from-the-page-again"

    removed = client.post("/agent/v1/settings/model-key", headers=_headers(),
                          json={"provider": "qwen", "source": ""}).json()

    assert removed["action"] == "removed" and removed["configured"] is False
    secrets = local_config.load_config()["secrets"]
    assert "dashscope_api_key" not in secrets and "qwen_api_key" not in secrets


def test_a_request_without_source_is_refused_and_deletes_nothing(client, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    keep = _write_key_file(client, "deepseek", "sk-keep-me")
    client.post("/agent/v1/settings/model-key", headers=_headers(),
                json={"provider": "deepseek", "source": f"file:{keep}"})

    response = client.post("/agent/v1/settings/model-key", headers=_headers(),
                           json={"provider": "deepseek"})

    assert response.status_code == 400
    assert "source" in response.json()["detail"]
    assert local_config.load_config()["secrets"]["deepseek_api_key"] == "sk-keep-me"


def test_a_plaintext_key_in_the_request_is_refused_and_not_saved(client):
    for body in (
        {"provider": "deepseek", "source": "", "api_key": "sk-pasted"},
        {"provider": "deepseek", "source": "", "secret": "sk-pasted"},
        {"provider": "deepseek", "source": "", "token": "sk-pasted"},
    ):
        response = client.post("/agent/v1/settings/model-key", headers=_headers(), json=body)

        assert response.status_code == 400
        assert "不能经过对话" in response.json()["detail"]
        assert "deepseek_api_key" not in (local_config.load_config().get("secrets") or {})


def test_the_speech_model_path_points_at_the_hub_cache_not_the_home_root(client, monkeypatch, tmp_path):
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf-home"))
    assert _get_settings(client)["paths"]["speech_models"] == str(tmp_path / "hf-home" / "hub")

    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub-cache"))
    assert _get_settings(client)["paths"]["speech_models"] == str(tmp_path / "hub-cache")


def test_an_old_qwen_field_never_outranks_the_page_field(client, monkeypatch):
    """Settings can still hold the older ``qwen_api_key``. The page's field
    (``dashscope_api_key``) is what the page reads and what a note uses, so an
    old spelling must not win anywhere: writing, checking or deleting."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("QWEN_API_KEY", raising=False)
    local_config.save_secret_patch(
        {"qwen_api_key": "sk-old-field"}, allowed_fields=local_config.LOCAL_SENSITIVE_FIELDS,
    )
    client.post("/credentials", json={"dashscope_api_key": "sk-page-new"})

    assert local_entry_guards.local_ai_kwargs(ai_provider="qwen")["api_key"] == "sk-page-new"

    seen = {}

    def listing(method, url, **kwargs):
        seen["auth"] = kwargs["headers"]["Authorization"]
        return httpx.Response(200, json={"data": []}, request=httpx.Request(method, url))

    monkeypatch.setattr(model_key_check, "_http_request", listing)
    checked = client.post("/agent/v1/settings/model-key/check", headers=_headers(),
                          json={"provider": "qwen"}).json()
    assert checked["ok"] is True and seen["auth"] == "Bearer sk-page-new"

    agent_key = _write_key_file(client, "qwen", "sk-agent-new")
    client.post("/agent/v1/settings/model-key", headers=_headers(),
                json={"provider": "qwen", "source": f"file:{agent_key}"})
    assert local_entry_guards.local_ai_kwargs(ai_provider="qwen")["api_key"] == "sk-agent-new"

    removed = client.post("/agent/v1/settings/model-key", headers=_headers(),
                          json={"provider": "qwen", "source": ""}).json()

    assert removed["configured"] is False
    secrets = local_config.load_config()["secrets"]
    assert "dashscope_api_key" not in secrets and "qwen_api_key" not in secrets
    assert local_entry_guards.local_ai_kwargs(ai_provider="qwen").get("api_key") in (None, "")


def test_an_unknown_provider_is_named_as_a_choice_without_echoing_the_input(client):
    marker = "sk-not-a-provider-secret"

    response = client.post("/agent/v1/settings/model-key", headers=_headers(),
                           json={"provider": marker, "source": ""})

    assert response.status_code == 400
    assert marker not in response.json()["detail"]
    assert "可选" in response.json()["detail"]


def test_an_invalid_environment_variable_name_is_not_echoed(client):
    response = client.post("/agent/v1/settings/model-key", headers=_headers(),
                           json={"provider": "deepseek", "source": "env:not a name/sk-secret"})

    assert response.status_code == 400
    assert "not a name" not in response.json()["detail"]
    assert "环境变量名不合法" in response.json()["detail"]


def test_a_field_other_than_provider_or_source_is_refused_before_anything_is_deleted(client, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    keep = _write_key_file(client, "deepseek", "sk-keep-me")
    client.post("/agent/v1/settings/model-key", headers=_headers(),
                json={"provider": "deepseek", "source": f"file:{keep}"})

    for extra in ({"value": "sk-pasted"}, {"foo": "bar"}):
        body = {"provider": "deepseek", "source": "", **extra}
        response = client.post("/agent/v1/settings/model-key", headers=_headers(), json=body)

        assert response.status_code == 400
        assert "只接受 provider 和 source" in response.json()["detail"]
        assert local_config.load_config()["secrets"]["deepseek_api_key"] == "sk-keep-me"


def test_options_at_the_top_and_inside_changes_are_saved_together(client):
    answer = client.post(
        "/agent/v1/settings", headers=_headers(),
        json={"changes": {"cpu_usage": "light"}, "ai_provider": "qwen"},
    ).json()

    assert answer["after"]["cpu_usage"] == "light"
    assert answer["after"]["ai_provider"] == "qwen"


def test_a_key_is_read_from_a_file_and_the_file_is_not_the_answer(client):
    secret = "sk-kimi-from-a-file-456"
    key_file = _get_settings(client)["key_files"]["kimi"]
    Path(key_file).parent.mkdir(parents=True, exist_ok=True)
    Path(key_file).write_text(secret + "\n", encoding="utf-8")

    answer = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "kimi", "source": f"file:{key_file}"},
    ).json()

    assert answer["action"] == "saved"
    assert answer["source"] == f"file:{key_file}"
    assert secret not in json.dumps(answer, ensure_ascii=False)
    assert local_config.load_config()["secrets"]["kimi_api_key"] == secret
    assert _get_settings(client)["keys_configured"]["kimi"] is True


def test_an_empty_source_deletes_the_saved_key(client, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    key = _write_key_file(client, "deepseek", "sk-to-delete")
    client.post("/agent/v1/settings/model-key", headers=_headers(),
                json={"provider": "deepseek", "source": f"file:{key}"})

    answer = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": ""},
    ).json()

    assert answer["action"] == "removed"
    assert answer["configured"] is False
    assert "deepseek_api_key" not in (local_config.load_config().get("secrets") or {})
    assert _get_settings(client)["keys_configured"]["deepseek"] is False


def test_a_source_that_is_not_a_string_is_a_bad_request(client):
    answer = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": 42},
    )

    assert answer.status_code == 400 and "source 要是字符串" in answer.json()["detail"]


def test_a_key_that_is_not_a_variable_or_a_file_is_refused(client):
    missing_path = _get_settings(client)["key_files"]["deepseek"]
    plain = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": "sk-pasted-into-the-chat"},
    )
    missing = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": f"file:{missing_path}"},
    )

    assert plain.status_code == 400 and "env:" in plain.json()["detail"]
    assert missing.status_code == 400
    assert _get_settings(client)["keys_configured"]["deepseek"] is False


def test_another_variables_value_or_another_file_cannot_become_a_key(client, monkeypatch, tmp_path):
    # A misled agent must not be able to point the tool at an unrelated local
    # secret and have it sent to a provider (2026-11-29 review, P0).
    monkeypatch.setenv("LARK_APP_SECRET", "lark-secret-value")
    foreign = tmp_path / "id_rsa"
    foreign.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")

    other_env = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": "env:LARK_APP_SECRET"},
    )
    other_file = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": f"file:{foreign}"},
    )

    assert other_env.status_code == 400 and "DEEPSEEK_API_KEY" in other_env.json()["detail"]
    assert other_file.status_code == 400 and "keys" in other_file.json()["detail"]
    assert _get_settings(client)["keys_configured"]["deepseek"] is False


def test_anything_with_whitespace_is_not_taken_for_a_key(client, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    key = _write_key_file(client, "deepseek", "-----BEGIN OPENSSH PRIVATE KEY-----")
    answer = client.post(
        "/agent/v1/settings/model-key", headers=_headers(),
        json={"provider": "deepseek", "source": f"file:{key}"},
    )

    assert answer.status_code == 400 and "不像一个模型 Key" in answer.json()["detail"]
    assert _get_settings(client)["keys_configured"]["deepseek"] is False


def test_check_model_key_says_whether_the_saved_key_works(client, monkeypatch):
    monkeypatch.delenv("FLUENTFLOW_FAKE_MODEL", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    key = _write_key_file(client, "deepseek", "sk-bad")
    client.post("/agent/v1/settings/model-key", headers=_headers(),
                json={"provider": "deepseek", "source": f"file:{key}"})
    seen = {}

    def refuse(method, url, **kwargs):
        seen["url"] = url
        return httpx.Response(401, request=httpx.Request(method, url))

    monkeypatch.setattr(model_key_check, "_http_request", refuse)

    answer = client.post("/agent/v1/settings/model-key/check", headers=_headers(),
                         json={"provider": "deepseek"}).json()

    assert seen["url"].endswith("/user/balance")
    assert answer["ok"] is False and answer["reason"] == "invalid_key" and "Key 不对" in answer["message"]


def test_check_model_key_without_a_saved_key_says_so_and_sends_nothing(client, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("no key, no request")

    monkeypatch.setattr(model_key_check, "_http_request", forbidden)
    answer = client.post("/agent/v1/settings/model-key/check", headers=_headers(),
                         json={"provider": "deepseek"}).json()

    assert answer["ok"] is False and answer["reason"] == "missing"


def test_the_writing_rules_can_be_read_and_a_kept_version_put_back(client, monkeypatch, tmp_path):
    monkeypatch.setenv("FLUENTFLOW_NOTE_SKILL_DIR", str(tmp_path / "mine"))
    read = client.get("/agent/v1/note-style", headers=_headers()).json()
    assert read["skill"]["is_default"] is True
    assert read["history"] == []

    saved = client.post("/agent/v1/note-style", headers=_headers(), json={
        "text": read["skill"]["text"] + "\n\n- 每章先给一句话结论。\n",
        "base_version": read["skill"]["version"],
    }).json()

    assert saved["skill"]["is_default"] is False
    assert saved["skill"]["version"] != read["skill"]["version"]
    assert [entry["name"] for entry in saved["history"]] == [saved["history"][0]["name"]]

    restored = client.post("/agent/v1/note-style/restore", headers=_headers(), json={
        "use_default": True, "base_version": saved["skill"]["version"],
    }).json()

    assert restored["skill"]["is_default"] is True
    assert restored["skill"]["version"] == read["skill"]["version"]
    assert len(restored["history"]) == 2


def test_saving_writing_rules_without_the_version_read_is_refused(client, monkeypatch, tmp_path):
    monkeypatch.setenv("FLUENTFLOW_NOTE_SKILL_DIR", str(tmp_path / "mine"))

    response = client.post("/agent/v1/note-style", headers=_headers(), json={"text": "# 新写法"})

    assert response.status_code == 409
    assert client.get("/agent/v1/note-style", headers=_headers()).json()["skill"]["is_default"] is True


def test_service_info_reports_a_running_task_and_the_speaker_engine(client):
    task_id = "settings-running-task"
    job_store.upsert_job(task_id=task_id, status="running", client_id="local-single-user", stage="transcribe")
    try:
        answer = client.get("/agent/v1/service-info", headers=_headers()).json()

        assert answer["version"] and isinstance(answer["port"], int)
        assert answer["install_folder"]
        assert answer["busy"] is True
        assert task_id in [item["task_id"] for item in answer["running"]]
        assert "available" in answer["speaker"]
    finally:
        job_store.delete_jobs([task_id], client_id="local-single-user")


def test_the_mcp_tools_send_what_the_routes_and_the_skill_name(monkeypatch):
    sent = []

    def fake(method, api_base, path, **kwargs):
        sent.append((method, path, kwargs.get("payload")))
        return {"ok": True}

    monkeypatch.setattr(core, "api_request", fake)

    mcp.update_settings({"ai_provider": "qwen"})
    mcp.set_model_key("deepseek", "env:DEEPSEEK_API_KEY")
    mcp.check_model_key("deepseek")
    mcp.note_style("read")
    mcp.note_style("restore", use_default=True, base_version="v1")
    mcp.get_service_info()

    assert sent == [
        ("POST", "/agent/v1/settings", {"changes": {"ai_provider": "qwen"}}),
        ("POST", "/agent/v1/settings/model-key", {"provider": "deepseek", "source": "env:DEEPSEEK_API_KEY"}),
        ("POST", "/agent/v1/settings/model-key/check", {"provider": "deepseek"}),
        ("GET", "/agent/v1/note-style", None),
        ("POST", "/agent/v1/note-style/restore", {"use_default": True, "base_version": "v1"}),
        ("GET", "/agent/v1/service-info", None),
    ]
    names = {tool["name"] for tool in mcp.TOOL_DEFINITIONS}
    assert {"get_settings", "update_settings", "set_model_key", "check_model_key",
            "note_style", "get_service_info"} <= names


def test_reading_settings_does_not_change_the_writing_rules(client, monkeypatch, tmp_path):
    monkeypatch.setenv("FLUENTFLOW_NOTE_SKILL_DIR", str(tmp_path / "mine"))
    before = note_skills.load_note_skill().version

    _get_settings(client)

    assert note_skills.load_note_skill().version == before
