"""Tools for the cut's reminders and handing its judgement back, the video
links' sources, the update check and stopping the service.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from . import core
from .core import tool

_BROWSERS = ["chrome", "edge", "firefox", "safari", "brave", "chromium", "opera", "vivaldi"]


@tool(
    description=("The places of a task's cut report still asking the user to decide (剪辑里需要你判断的地方), "
        "and where that AI's reminders stand. Read with no choice: places (each with key, action (removed "
        "or kept), text, start/end in the original, and doubt — why the AI was unsure), waiting (how many), "
        "released (the user closed this AI's reminders: it is not asked, and these places are not shown), "
        "offer (closing them is offered: the user has agreed with this AI many times), agreed and tasks "
        "(how many of its decisions the user agreed with, in how many recordings), sentence (what the page "
        "says). Then act only on the user's word, with choice: close (停掉这个 AI 的存疑提醒 — refused unless "
        "offer is true), keep (继续问我), reopen (重新打开提醒). The answer is the same view after the "
        "choice, with waiting/places updated. This records the user's answer; it does not re-render "
        "anything. Use get_cut_report to read the decisions themselves and flip_cut_decision to change "
        "one."),
    input_schema={
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "choice": {
                "type": "string",
                "enum": ["close", "keep", "reopen"],
                "description": "The user's answer about this AI's reminders; leave it out to read.",
            },
            "api_base": {"type": "string"},
        },
        "required": ["task_id"],
    },
)
def cut_reminders(
    task_id: str, choice: str | None = None, api_base: str | None = None, client_id: str | None = None,
) -> dict[str, Any]:
    if choice:
        return core._agent_request(
            "POST", f"/agent/v1/tasks/{task_id}/cut-reminders",
            api_base=api_base, client_id=client_id, payload={"choice": choice},
        )
    return core._agent_request(
        "GET", f"/agent/v1/tasks/{task_id}/cut-reminders", api_base=api_base, client_id=client_id,
    )


@tool(
    description=("Give up waiting for this conversation to judge the cut: FluentFlow judges it itself "
        "(让 FluentFlow 自己判断). Use it when the task is waiting for you (get_task's activity has "
        "waiting_for_agent, 等 agent 判断剪辑) and the user says they do not want to judge it, or the "
        "conversation is ending and they agree: otherwise the task waits until the time limit. "
        "FluentFlow cuts the recording as soon as it may, and the note follows; follow with wait_task. "
        "Refused with 409 (not_waiting) when the task is no longer waiting — already judged, or handed "
        "back before. Only on the user's word."),
    input_schema={
        "type": "object",
        "properties": {"task_id": {"type": "string"}, "api_base": {"type": "string"}},
        "required": ["task_id"],
    },
)
def hand_cut_to_fluentflow(
    task_id: str, api_base: str | None = None, client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "POST", f"/agent/v1/tasks/{task_id}/agent-cut/give-up", api_base=api_base, client_id=client_id,
    )


@tool(
    description=("Whether a browser's saved login can be used to download video links (检测登录态). "
        "Reads that browser's cookie store on this machine only; nothing is sent anywhere, and a live "
        "download can still fail later (an expired cookie, anti-crawl), so it is a best-effort check. "
        "browser is one of chrome, edge, firefox, safari, brave, chromium, opera, vivaldi. On Windows and "
        "Linux a browser that is not installed comes back as read_failed with what failed — that message's "
        "「完全退出…钥匙串」 hint is macOS only, so there it usually means the browser is not installed or "
        "never opened the site. Returns "
        "usable (whether the login was read) and sentence (one line to pass on: whether it can be used, "
        "and that Bilibili is ~480p without its login), plus cookie_count and bilibili_logged_in when "
        "it could be read, or code and message when it could not (permission_denied, browser_not_found, "
        "read_failed, no_cookies). This does not verify YouTube sign-in. Use it when a link download failed on a login or Bilibili limit, or the user asks "
        "whether downloads use their browser login. Which browser downloads use is the setting "
        "video_cookies_browser (get_settings/update_settings)."),
    input_schema={
        "type": "object",
        "properties": {
            "browser": {"type": "string", "enum": _BROWSERS},
            "api_base": {"type": "string"},
        },
        "required": ["browser"],
    },
)
def check_video_cookies(
    browser: str, api_base: str | None = None, client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "POST", "/agent/v1/video-sources/cookie-check", api_base=api_base, client_id=client_id,
        payload={"browser": browser},
    )


@tool(
    description=("The tasks submitted as video links, newest first: task_id, title, status, stage, "
        "progress (percentage), link, error (why it stopped, null when it has not) and created_at. "
        "Downloads only, without waiting: a link's task is the same record that then transcribes and "
        "writes the note, so read get_task for one of them. It lists the links submitted on the "
        "page's link form; a link you submitted yourself through submit_video_link is read with "
        "get_task or list_tasks (its metadata carries the link). Use it when the user asks which "
        "links are downloading, which link failed, or whether a link they sent earlier got in. "
        "limit defaults to 50, at most 100; has_more=true means older ones are left."),
    input_schema={
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 100},
            "api_base": {"type": "string"},
        },
    },
)
def list_link_jobs(
    limit: int = 50, api_base: str | None = None, client_id: str | None = None,
) -> dict[str, Any]:
    return core._agent_request(
        "GET", "/agent/v1/video-sources/jobs?" + urlencode({"limit": int(limit or 50)}),
        api_base=api_base, client_id=client_id,
    )


@tool(
    description=("Whether a newer FluentFlow is out, and how to update this copy: current (the version "
        "running now), latest (the newest release known; null when it is not known), update_available, "
        "update_command (run it to update; the folder is quoted), checkout (release = the install "
        "command run again, git = a developer's checkout, updated with git pull), enabled (whether "
        "FluentFlow checks on its own) and reason, which says why latest is null: off (the check is "
        "turned off), test_run (a test run with the fake model fetches nothing), checking (the first read "
        "has not come back yet — say it is not known yet, do not promise a version) or unreachable (the "
        "last attempt reached neither host; FluentFlow tries again on its own). Asking never waits on "
        "the network: the release is read in the background at most once a day. Updating is the user's "
        "to do — show them the command, do not run it. Use it when the user asks whether there is a new "
        "version."),
    input_schema={"type": "object", "properties": {"api_base": {"type": "string"}}},
)
def check_release(api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    return core._agent_request("GET", "/agent/v1/release-check", api_base=api_base, client_id=client_id)


@tool(
    description=("Stop FluentFlow's local service (停止服务), gracefully, after this answer is sent. "
        "Refused with 409 (tasks_running) while any task is being worked on — the answer names what is "
        "running and the message says to wait; a task waiting for you to judge its cut does not count, "
        "and a restart resumes it. Only on the user's word. It never starts the service to stop it: when "
        "nothing is running the answer says already_stopped and nothing happens. A task submitted in the "
        "moment between the check and the stop is interrupted; it resumes after the next start, so tell "
        "the user not to submit anything just after asking to stop. After it stops, do not "
        "call any FluentFlow tool in this conversation — a tool call starts the service again and the "
        "tasks carry on. To use FluentFlow again the user opens it, or asks you to do something that "
        "needs it and your next tool call starts it. The pages go down with the service; say that before "
        "calling."),
    input_schema={"type": "object", "properties": {"api_base": {"type": "string"}}},
)
def stop_service(api_base: str | None = None, client_id: str | None = None) -> dict[str, Any]:
    answer = core._agent_request(
        "POST", "/agent/v1/service/stop", api_base=api_base, client_id=client_id, autostart=False,
    )
    if answer.get("code") == "result_unknown":
        # The request went out and the connection died without an answer, which
        # is what a service going down looks like. The generic advice (read the
        # state again) would start it back up: say not to.
        return {
            "ok": True,
            "stopping": True,
            "unknown": True,
            "sentence": "停止的请求已经发出去了，之后连接断了：服务多半已经停了。别调 FluentFlow 的工具去确认，一调就会把它重新启动。",
        }
    if answer.get("ok") is False and answer.get("status") is None:
        # Nothing answered: there is no service to stop, and starting one to
        # stop it would be the opposite of what the user asked.
        return {
            "ok": True,
            "stopping": False,
            "already_stopped": True,
            "sentence": "FluentFlow 现在没有在运行（这个地址上没有应答），不用停。",
        }
    return answer
