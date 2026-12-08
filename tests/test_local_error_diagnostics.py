import pytest

from backend.core.local_error_diagnostics import diagnose_error


def test_local_error_diagnostics_cover_local_workflow_failures():
    cases = [
        ("媒体中没有可转录的音轨", "media_audio_stream_missing", "包含系统声音"),
        ("Queued source file is missing", "source_file_missing", "重新选择原文件"),
        ("HTTP Error 403: Forbidden", "platform_forbidden", "视频链接下载登录态"),
        ("AI summarization returned empty result", "empty_ai_note", "「写笔记」"),
        ("lark-cli is not logged in", "lark_cli_login_required", "重新登录"),
    ]

    for raw, code, action in cases:
        diagnosis = diagnose_error(raw)
        assert diagnosis["code"] == code
        assert action in diagnosis["next_action"]


def test_local_diarization_failure_does_not_recommend_remote_processing():
    diagnosis = diagnose_error("No position encodings are defined")

    assert diagnosis["code"] == "diarization_unsupported"
    assert "关闭说话人区分" in diagnosis["next_action"]
    assert "云端" not in diagnosis["detail"] + diagnosis["next_action"]


def test_local_error_diagnostics_keep_unknown_detail():
    diagnosis = diagnose_error("vendor exploded with code 999")

    assert diagnosis["code"] == "unknown_error"
    assert diagnosis["detail"] == "vendor exploded with code 999"


def test_a_backend_that_lost_its_own_folder_is_not_told_to_retry():
    for raw in ("[Errno 1] Operation not permitted", "后台服务失去了访问自己程序文件夹的权限（macOS 隐私保护），转写没法启动。"):
        diagnosis = diagnose_error(raw)
        assert diagnosis["code"] == "backend_folder_access_lost"
        assert diagnosis["retryable"] is False
        assert "文稿" in diagnosis["next_action"]


def test_a_permission_error_on_a_named_file_is_not_mistaken_for_the_folder():
    diagnosis = diagnose_error("[Errno 1] Operation not permitted: '/Volumes/USB/a.mov'")
    assert diagnosis["code"] != "backend_folder_access_lost"


def test_a_permission_error_points_at_what_exists_on_this_system(monkeypatch):
    """10-19 review, item 2: the macOS privacy settings were named on Windows too."""
    import backend.core.local_error_diagnostics as led

    raw = "[Errno 13] Permission denied: 'C:\\Users\\a\\Videos\\会.mp4'"
    monkeypatch.setattr(led.sys, "platform", "win32")
    windows = diagnose_error(raw)
    assert windows["code"] == "file_permission"
    assert "完全磁盘访问" not in windows["next_action"] and "系统设置" not in windows["next_action"]
    assert "C:\\Users\\a\\Videos\\会.mp4" in windows["detail"]

    monkeypatch.setattr(led.sys, "platform", "darwin")
    mac = diagnose_error("[Errno 1] Operation not permitted: '/Users/a/Downloads/会.mp4'")
    assert "完全磁盘访问权限" in mac["next_action"]


# Delivery review of the merged rule chain (2026-12-08).


@pytest.mark.parametrize(("raw", "context", "code"), [
    # A 404 from a model service or a website is not a missing task.
    ("Error code: 404 - {'error': {'message': 'The model `gpt-5` does not exist'}}", {}, "unknown_error"),
    ("HTTP Error 404: Not Found", {}, "unknown_error"),
    ("任务不存在", {}, "job_not_found"),
    # On a link task, the AI service limiting the note is not the platform.
    ("DeepSeek 请求过于频繁，请稍后重试", {"provider": "deepseek", "source_type": "video_link"}, "ai_rate_limited"),
    ("AI 笔记没有生成：AI 服务说请求过于频繁或额度用完，暂时被限流，转录和字幕仍会保留。",
     {"source_type": "video_link"}, "ai_rate_limited"),
    ("抖音限制了请求，请稍后再试", {"provider": "deepseek", "source_type": "video_link"}, "video_link_rate_limited"),
    # Words the backend recognised before the merge.
    ("Authentication Fails, Your api key: ****abcd is invalid", {}, "invalid_api_key"),
    ("lark-cli CreateWikiNodeInSpace failed", {}, "feishu_missing_scope"),
    ("lark-cli failed code=99991668", {}, "lark_cli_login_required"),
    ("lark-cli failed code=99991677", {}, "lark_cli_login_required"),
    ("Feishu error: invalid app_secret", {}, "feishu_app_credentials_invalid"),
    ("Feishu error: app_secret invalid", {}, "feishu_app_credentials_invalid"),
    # The service's own refusals of a request from elsewhere.
    ("请求来源不是本机页面，已拒绝。", {}, "non_local_request_refused"),
    ("请求的地址不是这台电脑，已拒绝。请用 http://127.0.0.1 打开 FluentFlow。", {}, "non_local_request_refused"),
])
def test_the_merged_chain_names_these_causes(raw, context, code):
    assert diagnose_error(raw, **context)["code"] == code


def test_a_bare_scope_in_a_lark_refusal_becomes_the_login_command():
    out = diagnose_error("lark-cli 失败 [type=authorization code=99991679]：需要 wiki:node:create 权限")
    assert 'lark-cli auth login --scope "wiki:node:create"' in out["next_action"]


def test_every_english_detail_says_more_than_its_next_step():
    out = diagnose_error("这个 B 站链接打不开")
    assert out["en"]["detail"] != out["en"]["next_action"]
    refused = diagnose_error("请求来源不是本机页面，已拒绝。")
    assert not any("一" <= ch <= "鿿" for ch in refused["en"]["detail"])
