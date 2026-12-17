"""Who does each step a recording goes through, and what needs the person.

Decision 6.24 (owner, 2026-10-22): Settings opens with this, one line per step,
and the same list answers the start page and an agent asking over MCP, so no
screen works the rules out again on its own. Each line is built from what the
pipeline itself uses to pick: ``cut_judge.choose`` for the cut, the visual note
channel and ``local_ai_kwargs`` for the note, ``device_profile`` for the
effective preset and processor share (an environment variable wins there),
``diarization_status`` for speaker labels, the saved preferences, the agent
access status.

The note's text provider and model, speaker labels and auto export to Feishu
are saved in the service (decision 6.31) and read here like any other
preference, so the page and an agent asking get the same lines. Voice cleanup
and the start page's default source still live in the browser and come in
``choices``; without them (an agent asking) the line describes a job an agent
submits, and the cut is judged by that agent when FluentFlow has no model of
its own.

Every sentence comes in Chinese and English: ``{"zh": ..., "en": ...}``.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any, Mapping

from backend.core import claude_code_note, cut_judge, device_profile, local_intake_flow, visual_note_channel
from backend.core import job_store, local_readiness, model_usage, speech_model_download, text_providers
from backend.core.lark_cli_exporter import lark_cli_ready
from backend.core.local_config import get_preference, load_project_env, normalize_cookie_browser, resolve_secret
from backend.core.local_entry_guards import local_ai_kwargs
from backend.core.local_request_scope import agent_access_status
from backend.core.speaker_diarization import diarization_status

_BROWSERS = {
    "chrome": "Chrome", "edge": "Edge", "firefox": "Firefox", "safari": "Safari", "brave": "Brave",
    "chromium": "Chromium", "opera": "Opera", "vivaldi": "Vivaldi",
}
_PRESETS = {"quality": ("画质优先", "picture first"), "size": ("省空间", "save space")}
_CPU = {
    "light": ("省着用电脑", "light on the computer"),
    "balanced": ("给电脑留出余量", "leaves the computer room"),
    "full": ("电脑占用不限制", "no limit on the computer"),
}
_LARK_ROUTES = {
    "auto": ("自动选择导出方式", "export route chosen automatically"),
    "local_cli": ("以你本人的飞书身份导出", "exported as yourself"),
    "openapi": ("用你的飞书应用导出", "exported with your Feishu app"),
}


def _t(zh: str, en: str) -> dict[str, str]:
    return {"zh": zh, "en": en}


def _flag(choices: Mapping[str, Any], name: str) -> bool:
    return str(choices.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _provider_label(provider: str) -> str:
    entry = text_providers.PROVIDERS.get(provider)
    return entry.label if entry else provider


def _claude_who(channel_name: str) -> tuple[str, str]:
    if channel_name == visual_note_channel.CHANNEL_SUBSCRIPTION:
        return "Claude（本机已登录的订阅）", "Claude (the subscription signed in on this machine)"
    return "Claude（你的 Anthropic API Key）", "Claude (your Anthropic API key)"


def _model_name(model_id: str) -> str:
    """``claude-opus-5-5`` as people say it, ``Opus 5.5``; any other id as is."""
    found = re.fullmatch(r"claude-([a-z]+)-(\d+)-(\d+)(?:-\d{8})?", model_id)
    return f"{found[1].capitalize()} {found[2]}.{found[3]}" if found else model_id


def _last_note_model(channel_name: str) -> str:
    """Which Claude wrote the last finished note on this channel. The
    subscription asks for the newest Opus by alias, so the model is known only
    once a note has been written (owner, 2026-12-17: he wants to see it)."""
    try:
        return _model_name(job_store.latest_note_model(channel_name))
    except Exception:  # noqa: BLE001 - the line reads fine without the model
        return ""


def _download_login() -> str:
    """Whose login a link download carries, as the download decides it: the
    remembered browser (routers/local_video_sources._video_cookies_browser),
    else ``YT_DLP_COOKIES_FROM_BROWSER``, else a cookie file
    (video_source._yt_dlp_cookies_args). '' for none."""
    remembered = normalize_cookie_browser(get_preference("video_cookies_browser"))
    if remembered:
        return _BROWSERS.get(remembered, remembered)
    env_browser = (os.environ.get("YT_DLP_COOKIES_FROM_BROWSER") or "").strip()
    if env_browser:
        name = env_browser.split(":", 1)[0].split("+", 1)[0].strip().lower()
        return _BROWSERS.get(name, name)
    cookie_file = (os.environ.get("YT_DLP_COOKIES_FILE") or "").strip()
    if cookie_file and os.path.isfile(cookie_file):
        return "cookie file"
    return ""


def _intake(choices: Mapping[str, Any], for_agent: bool) -> dict[str, Any]:
    browser = _download_login()
    if browser == "cookie file":
        zh, en = "下载链接时带上 cookie 文件里的登录", "Links download with the login in the cookie file"
    elif browser:
        zh, en = f"下载链接时借用 {browser} 的登录状态", f"Links download with {browser}'s login"
    else:
        zh, en = "下载链接时不借用浏览器登录，B 站最高约 480p", "Links download without a browser login (Bilibili up to about 480p)"
    if not for_agent:
        upload = str(choices.get("default_source") or "") == "upload"
        zh += f"；首页默认停在「{'本机文件' if upload else '链接'}」"
        en += f"; the start page opens on {'local files' if upload else 'a link'}"
    return {"id": "intake", "title": _t("拿到素材", "Getting material"), "summary": _t(zh + "。", en + "."), "level": "ok"}


def _cutting(for_agent: bool) -> dict[str, Any]:
    preset = _PRESETS.get(device_profile.preset(), _PRESETS["quality"])
    cpu = _CPU.get(device_profile.cpu_usage(), _CPU["balanced"])
    tail = (f"；{preset[0]}，{cpu[0]}。", f"; {preset[1]}, {cpu[1]}.")
    # The order processing follows (local_intake_flow): no automatic cut at
    # all, or a cut by loudness before anything reads the recording, or the
    # model's reading of the whole transcript.
    if not local_intake_flow.cut_first_enabled():
        return {"id": "cutting", "title": _t("剪辑", "Cutting"), "level": "ok",
                "judge": "none",
                "summary": _t("不自动剪空白，转录和笔记都用原片" + tail[0],
                              "Gaps are not cut automatically; transcript and note use the original" + tail[1])}
    if not local_intake_flow.survey_first_enabled():
        return {"id": "cutting", "title": _t("剪辑", "Cutting"), "level": "ok",
                "judge": "loudness",
                "summary": _t("转录前先按音量剪掉空白，不用模型判断" + tail[0],
                              "Gaps are cut by loudness before transcription, without a model" + tail[1])}
    if for_agent:
        return {"id": "cutting", "title": _t("剪辑", "Cutting"), "level": "ok", "judge": "agent",
                "summary": _t("由你正在使用的 agent 看转录和截图，判断剪哪里" + tail[0],
                              "Your current agent decides cuts from the transcript and frames" + tail[1])}
    judge = cut_judge.choose()
    name = judge.name if judge else ""
    kind = ("claude" if name in (visual_note_channel.CHANNEL_SUBSCRIPTION, visual_note_channel.CHANNEL_ANTHROPIC_KEY)
            else "vision" if name.startswith("vision:") else "text_model" if name == "text_model"
            else "agent" if for_agent else "loudness")
    if name in (visual_note_channel.CHANNEL_SUBSCRIPTION, visual_note_channel.CHANNEL_ANTHROPIC_KEY):
        who_zh, who_en = _claude_who(name)
        who = (f"{who_zh}判断剪哪里，会看截图", f"{who_en} decides the cuts, looking at screenshots")
    elif name.startswith("vision:"):
        model = name.split(":", 1)[1]
        who = (f"看图模型 {model} 判断剪哪里，会看截图", f"The picture model {model} decides the cuts, looking at screenshots")
    elif name == "text_model":
        label = _provider_label(str(local_ai_kwargs().get("provider") or ""))
        who = (f"{label} 只按转录稿判断剪哪里", f"{label} decides the cuts from the transcript only")
    elif for_agent:
        who = ("FluentFlow 没有判断模型，由提交任务的 agent 判断剪哪里", "FluentFlow has no model, so the agent that submits decides the cuts")
    else:
        who = ("没有判断模型，只按音量剪", "No model to decide, so cuts follow loudness only")
    return {
        "id": "cutting",
        "title": _t("剪辑", "Cutting"),
        "summary": _t(who[0] + tail[0], who[1] + tail[1]),
        "level": "ok",
        "judge": kind,
    }


# The startup readiness report's required checks (local_readiness): without
# one, no recording can be processed, so the start page holds submissions back
# (`blocks_submit`) and says what to install. A `which` and an import lookup
# each, plus a write probe in the data folder; Settings reads this list every
# few seconds, so the answer is reused for a minute, as the lark-cli one is.
# One reader at a time: the data-folder check writes and deletes one probe
# file, and two requests running it together would see each other's delete as
# an unwritable folder, then keep that answer for the minute.
_READINESS_TTL = 60.0
_readiness_cache: tuple[float, list[Any]] | None = None
_readiness_lock = threading.Lock()
# Missing these stops a download as well (it is merged and saved with them);
# the rest only stop transcription, so 只下载视频 stays open.
_DOWNLOAD_NEEDS = frozenset({"ffmpeg", "ffprobe", "data-dir"})


def _missing_components() -> list[Any]:
    global _readiness_cache
    with _readiness_lock:
        now = time.monotonic()
        if _readiness_cache is None or now - _readiness_cache[0] > _READINESS_TTL:
            try:
                failed = local_readiness.failed_required_checks(local_readiness.run_readiness_checks())
            except Exception:  # noqa: BLE001 - a status line never fails the status
                failed = []
            _readiness_cache = (now, failed)
        return _readiness_cache[1]


def _speech_model(attention: list[dict[str, Any]]) -> bool:
    """Says what the transcription model needs, and returns whether it is on
    disk. Not blocking: a recording submitted meanwhile waits for it under
    「正在下载转录模型」 (local_stt). ``download_speech_model`` is the button
    that starts or retries it (speech_model_download.start); ``state`` is
    missing, downloading or failed, and the start page starts a missing one
    by itself."""
    try:
        model = speech_model_download.status()
    except Exception:  # noqa: BLE001 - a status line never fails the status
        return True
    if model["ready"]:
        return True
    if model["downloading"]:
        attention.append({"id": "speech-model", "target": "transcription", "action": "none", "state": "downloading",
                          "text": _t("转录模型正在下载，只有第一次要下，有几 GB。现在提交也行，下完会自动接着转录。",
                                     "The transcription model is downloading (first time only, a few GB). "
                                     "You can submit now; transcription starts once it is here.")})
    elif model["error"]:
        attention.append({"id": "speech-model", "target": "transcription", "action": "download_speech_model",
                          "state": "failed",
                          "text": _t("转录模型没下载成功，多半是网络连不上下载源，或磁盘空间不够"
                                     f"（{model['error']}）。检查后点「重新下载」。",
                                     "The transcription model failed to download, usually because the download "
                                     f"host cannot be reached or the disk is full ({model['error']}). Check, then download again.")})
    else:
        attention.append({"id": "speech-model", "target": "transcription", "action": "download_speech_model",
                          "state": "missing",
                          "text": _t("转录模型还没下载，有几 GB，只要下一次。现在提交，任务会先等它下完。",
                                     "The transcription model is not downloaded yet (a few GB, once). "
                                     "A recording submitted now waits for it first.")})
    return False


def _transcription(choices: Mapping[str, Any], attention: list[dict[str, Any]]) -> dict[str, Any]:
    missing = _missing_components()
    names = {check.name for check in missing}
    for check in missing:
        if check.name == "ffprobe" and "ffmpeg" in names:
            continue  # installed with ffmpeg; one line says both
        attention.append({"id": f"missing-{check.name}", "target": "transcription", "action": "none",
                          "blocks_submit": True, "blocks_download": check.name in _DOWNLOAD_NEEDS,
                          "text": _t(f"还处理不了录像：{check.detail}",
                                     f"Recordings cannot be processed yet: {check.name} is missing or broken. {check.detail}")})
    model_ready = _speech_model(attention)
    wants_speakers = bool(get_preference("speaker_diarization"))
    status = diarization_status()
    ready = bool(status.get("available"))
    broken = wants_speakers and not ready
    if broken:
        attention.append({
            "id": "speakers",
            "target": "transcription",
            "action": "turn_off_speakers",
            "text": _t("开了区分讲话人，但这台电脑上的组件没装好，现在不会标出谁在说话。",
                       "Speaker separation is on, but its component is missing, so speakers are not labelled."),
        })
    speakers = wants_speakers and ready
    voice = _flag(choices, "voice_enhance")
    zh = f"在这台电脑上转录；{'标出谁在说话' if speakers else '不区分讲话人'}{'，先把人声处理清楚' if voice else ''}。"
    en = f"Transcribed on this computer; {'speakers labelled' if speakers else 'no speaker labels'}{', voice cleaned up first' if voice else ''}."
    return {"id": "transcription", "title": _t("转录", "Transcription"), "summary": _t(zh, en),
            "level": "attention" if broken or missing or not model_ready else "ok"}


def _notes(choices: Mapping[str, Any], for_agent: bool, attention: list[dict[str, Any]]) -> dict[str, Any]:
    if for_agent:
        return {"id": "notes", "title": _t("写笔记", "Notes"), "level": "ok", "writer": "agent",
                "claude_channel": "", "summary": _t(
                    "由你正在使用的 agent 结合画面写并自行查漏；无法完成时再明确委托配置的模型。",
                    "Your current agent writes from frames and checks coverage; delegate to configured models only if needed.")}
    level = "ok"
    channel = visual_note_channel.resolve_channel(resolve_secret(None, "anthropic_api_key"))
    if channel.name == visual_note_channel.CHANNEL_SUBSCRIPTION and claude_code_note.cli_available() \
            and claude_code_note.login_state() is False:
        level = "attention"
        attention.append({
            "id": "claude-login",
            "target": "notes",
            "text": _t("本机 Claude 的登录已过期，结合画面的笔记暂时写不了：打开终端运行 claude 重新登录。",
                       "Claude on this machine is logged out, so notes from the frames cannot be written: run claude in a terminal to log in."),
        })
    # No provider named: the saved one, as for any task that names none.
    kwargs = local_ai_kwargs()
    provider = str(kwargs.get("provider") or "")
    # Transcript only wins over everything, as in processing: the job records
    # note_declined and no writer is asked (decision 1.1).
    writer = "none"
    if _flag(choices, "skip_ai_summary"):
        writer = "skipped"
        summary = _t("只转录，不写笔记。", "Transcript only; no note.")
    elif local_intake_flow.auto_note_enabled() and channel.available:
        writer = "claude"
        who_zh, who_en = _claude_who(channel.name)
        summary = _t(f"{who_zh}结合画面写，照你的笔记风格。", f"{who_en} writes from the frames, in your note style.")
        last = _last_note_model(channel.name)
        if last:
            summary = _t(f"{summary['zh']}上一份笔记用的是 {last}。", f"{summary['en']} The last note used {last}.")
    elif kwargs.get("api_key"):
        writer = "text_model"
        label = _provider_label(provider)
        model = str(kwargs.get("model") or "")
        name = f"{label}（{model}）" if model else label
        summary = _t(f"{name}只按转录稿写，不看画面。", f"{label}{f' ({model})' if model else ''} writes from the transcript only, without the frames.")
        saved = str(get_preference("ai_provider") or "").strip().lower()
        if saved and saved != provider:
            # The saved provider has no key, so another one writes (decision 6.31).
            summary = _t(
                f"设置里存的是 {_provider_label(saved)}，它没有 Key，现在由{summary['zh']}",
                f"{_provider_label(saved)} is saved but has no key, so {summary['en'][0].lower()}{summary['en'][1:]}",
            )
    else:
        level = "attention"
        summary = _t("没有能写笔记的模型，只出转录稿。", "Nothing can write a note; only the transcript is produced.")
        if not for_agent:
            attention.append({
                "id": "no-writer",
                "target": "accounts",
                "text": _t("现在只出转录稿：把笔记交给你的 agent 写，或在「账号和 Key」里填一个 Key。",
                           "Only transcripts for now: let your agent write notes, or add a key under Accounts and keys."),
            })
    # `writer` and `claude_channel` let Settings show only the options that
    # change something: the frame-note style when Claude writes, the
    # Anthropic key as unused while the subscription is the channel.
    return {"id": "notes", "title": _t("写笔记", "Notes"), "summary": summary, "level": level,
            "writer": writer,
            "claude_channel": ("" if not channel.available
                               else "subscription" if channel.name == visual_note_channel.CHANNEL_SUBSCRIPTION
                               else "anthropic_api_key")}


# `lark-cli auth status` is a subprocess; Settings reads this list every few
# seconds, so its answer is reused for a minute.
_LARK_CLI_TTL = 60.0
_lark_cli_cache: tuple[float, bool] | None = None


def _lark_cli_ready() -> bool:
    global _lark_cli_cache
    now = time.monotonic()
    if _lark_cli_cache is None or now - _lark_cli_cache[0] > _LARK_CLI_TTL:
        _lark_cli_cache = (now, bool(lark_cli_ready()))
    return _lark_cli_cache[1]


def _outputs(choices: Mapping[str, Any], attention: list[dict[str, Any]]) -> dict[str, Any]:
    route_name = str(get_preference("lark_export_route") or "auto").strip().lower()
    route = _LARK_ROUTES.get(route_name, _LARK_ROUTES["auto"])
    auto = bool(get_preference("export_to_lark"))
    zh = f"产出放在原片旁边的同名文件夹；{'处理完自动导出到飞书' if auto else '要导出到飞书时交给你的 agent'}，{route[0]}。"
    en = f"Outputs go in a folder beside the recording; {'exported to Feishu automatically' if auto else 'your agent exports to Feishu when asked'}, {route[1]}."
    level = "ok"
    # What the chosen route needs, as the export resolves it
    # (routers/local_feishu_export._local_lark_export_target).
    app_ready = bool(resolve_secret(None, "lark_app_id") and resolve_secret(None, "lark_app_secret"))
    if route_name == "openapi" and not app_ready:
        level = "attention"
        attention.append({"id": "lark-app", "target": "accounts", "text": _t(
            "选了用飞书应用导出，但还没填飞书应用 ID 和密钥，导出会失败。",
            "Feishu export uses your app, but its ID and secret are missing, so exports fail.")})
    elif route_name not in ("openapi", "local_cli") and not app_ready and not _lark_cli_ready():
        level = "attention"
        attention.append({"id": "lark-app", "target": "accounts", "text": _t(
            "导出到飞书还用不了：这台电脑的 lark-cli 没登录，也没填飞书应用 ID 和密钥。",
            "Feishu export cannot work yet: lark-cli is not signed in here and no Feishu app is set up.")})
    return {"id": "outputs", "title": _t("产出和同步", "Outputs"), "summary": _t(zh, en), "level": level}


def _agent() -> dict[str, Any]:
    status = agent_access_status()
    if not status["token_configured"]:
        summary = _t("还连不上：这台电脑没有设访问令牌，重新运行一次安装脚本会写好。",
                     "Cannot connect yet: no access token is set on this computer; running the installer again writes one.")
    elif not status["last_agent_request_at"]:
        summary = _t("这次启动 FluentFlow 后还没有 agent 调用过；已经接入过的不用重新接。",
                     "No agent has called FluentFlow since it started; one already set up needs nothing more.")
    else:
        summary = _t("这次启动后有 agent 调用过。", "An agent has called FluentFlow since it started.")
    return {"id": "agent", "title": _t("你的 agent", "Your agent"), "summary": summary, "level": "ok",
            "last_agent_request_at": status["last_agent_request_at"]}


def _test_run() -> list[dict[str, Any]]:
    """A service started for testing says so first, so it is not used for real
    work by mistake (decision 8.11). Nothing on the page turns it off: the
    service is started again without it."""
    run = model_usage.test_run()
    found = []
    if run["fake_model"]:
        found.append({"id": "fake-model", "action": "none", "text": _t(
            "这次启动开着假模型：剪辑判断和笔记都是固定内容，没有调用真模型。正式使用前，不带假模型重新启动服务。",
            "This run uses the fake model: cut decisions and notes are fixed text, no real model is called. "
            "Start the service again without it before real use.")})
    if run["budget"]:
        found.append({"id": "test-budget", "action": "none", "text": _t(
            "这次启动设了测试用的模型调用上限，用完后再调用模型会被拒绝。正式使用前，不带上限重新启动服务。",
            "This run has a test limit on model calls; once used up, model calls are refused. "
            "Start the service again without it before real use.")})
    if run["test_copy"]:
        found.append({"id": "test-copy", "action": "none", "text": _t(
            "这次启动用的是任务记录的测试副本：原来的任务只能看，不会写进原片旁边的文件夹，也不会同步飞书。"
            "正式使用前，用平时的方式重新启动服务。",
            "This run works on a test copy of the task records: earlier tasks are read-only, nothing is written "
            "beside the recordings or synced to Feishu. Start the service the usual way before real use.")})
    return found


def workflow_status(choices: Mapping[str, Any] | None = None, *, for_agent: bool = False) -> dict[str, Any]:
    # The service loads .env at startup; a caller that has not (a script, a
    # test) would otherwise see the cut and the note pick different channels.
    load_project_env()
    choices = choices or {}
    attention: list[dict[str, Any]] = _test_run()
    steps = [
        _intake(choices, for_agent),
        _cutting(for_agent),
        _transcription(choices, attention),
        _notes(choices, for_agent, attention),
        _outputs(choices, attention),
        _agent(),
    ]
    return {"attention": attention, "steps": steps}


__all__ = ["workflow_status"]
