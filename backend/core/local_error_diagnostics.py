"""User-facing diagnostics shared by the Local page and agents."""

from __future__ import annotations

import re
import sys
from typing import Any


def _diagnosis(
    code: str,
    title_zh: str,
    detail_zh: str,
    next_zh: str,
    title_en: str,
    detail_en: str,
    next_en: str,
    *,
    retryable: bool = True,
    picture_note: bool = False,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": "error",
        "title": title_zh,
        "detail": detail_zh,
        "next_action": next_zh,
        "retryable": retryable,
        "settings_target": "",
        "en": {"title": title_en, "detail": detail_en, "next_action": next_en},
        **({"picture_note": True} if picture_note else {}),
    }


# The recording heard no one: the transcript is empty, so the task ends at
# transcription instead of cutting, writing a note and making a compressed copy
# of nothing (owner, 2026-11-14).  The words start the message stored on the
# task, which is diagnosed again when it is shown.
INCOMPLETE_TRANSCRIPT = "录音中有大段声音没能可靠转成文字"
NO_SPEECH = "这段录音里没检测到人声"
# A video with no speech gets its on-screen text read instead
# (`screen_text_transcript`, owner 2026-11-19); these are the ways that does not
# happen.  Each starts with NO_SPEECH, so the steps after it are skipped.
NO_SPEECH_QUIET = NO_SPEECH + "，声音也几乎没有"
NO_SPEECH_LONG = NO_SPEECH + "，视频超过 10 分钟，没有自动照画面写笔记"
NO_SPEECH_NO_TEXT = NO_SPEECH + "，画面上也没读到文字"


def is_no_speech(error: Any) -> bool:
    return NO_SPEECH in str(error or "")


PROVIDER_NAMES = {
    "deepseek": {"zh": "DeepSeek", "en": "DeepSeek"},
    "openai": {"zh": "OpenAI", "en": "OpenAI"},
    "qwen": {"zh": "通义千问（阿里云百炼）", "en": "Qwen (Alibaba Cloud Bailian)"},
    "dashscope": {"zh": "通义千问（阿里云百炼）", "en": "Qwen (Alibaba Cloud Bailian)"},
    "kimi": {"zh": "Kimi（月之暗面）", "en": "Kimi (Moonshot AI)"},
    "moonshot": {"zh": "Kimi（月之暗面）", "en": "Kimi (Moonshot AI)"},
    "mimo": {"zh": "小米 MiMo", "en": "Xiaomi MiMo"},
    "anthropic": {"zh": "Anthropic", "en": "Anthropic"},
    "claude": {"zh": "Anthropic", "en": "Anthropic"},
}


def _normalize_provider(value: Any) -> str:
    key = str(value or "").strip().lower()
    return key if key in PROVIDER_NAMES else ""


def _provider_from_error(raw: str, explicit: Any) -> str:
    key = _normalize_provider(explicit)
    if key:
        return key
    lower = raw.lower()
    for name in ("deepseek", "openai", "dashscope", "qwen", "kimi", "moonshot", "mimo", "anthropic", "claude"):
        if name in lower:
            return name
    if "百炼" in lower or "通义" in lower:
        return "qwen"
    return ""


def _provider_name(provider: str, lang: str) -> str:
    key = _normalize_provider(provider)
    if not key:
        return "AI 服务" if lang == "zh" else "the AI service"
    return PROVIDER_NAMES[key][lang]


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LINK_WORDS_RE = re.compile(r"视频|链接|作品|抖音|B ?站|bilibili|youtube|douyin|video|link|url", re.IGNORECASE)


def _zh_or(raw: str, fallback: str) -> str:
    return raw if _CJK_RE.search(raw) else fallback


def _is_video_link(source_type: str) -> bool:
    return str(source_type or "").strip().lower() == "video_link"


def _link_cookie_store_unreadable(raw: str, lower: str) -> bool:
    return (
        ("could not find" in lower and "cookies database" in lower)
        or ("failed to decrypt" in lower and "cookie" in lower)
        or ("could not copy" in lower and "cookie" in lower)
        or (
            "cookie store" in lower
            and ("unreadable" in lower or "cannot be read" in lower or "could not be read" in lower)
        )
        or (
            re.search(r"cookie|浏览器|chrome|safari|edge|firefox|brave", raw, re.IGNORECASE) is not None
            and any(word in raw for word in ("读不到", "无法读取", "读取失败", "打不开", "解不开", "解密"))
        )
    )


def _link_size_limit(raw: str, lower: str, video_link: bool) -> bool:
    return (
        ("上限" in raw and "时长" not in raw and any(w in raw for w in ("MB", "GB", "大小", "下载")))
        or ("exceeds" in lower and any(w in lower for w in ("size limit", "download limit", "max")))
        or "max-filesize" in lower
        or "larger than max" in lower
        or (
            video_link
            and (
                "downloaded video is too large" in lower
                or "file is too large" in lower
                or "视频文件过大" in raw
            )
        )
    )


_FEISHU_TEXT_RE = re.compile(r"lark-cli|feishu|飞书|\blark\b", re.IGNORECASE)
_CLI_MESSAGE = re.compile(r"lark-cli 失败 \[[^\]]*\]：(.*?)(?:（hint:|$)", re.DOTALL)
_PATH_IN_TEXT = re.compile(r"['\"](/[^'\"]+|[A-Za-z]:\\[^'\"]+)['\"]")


def _feishu_scopes(raw: str) -> list[str]:
    tagged = re.search(r"missing_scopes=([^\s\]]+)", raw)
    if tagged:
        return [scope for scope in tagged.group(1).split(",") if scope]
    listed = re.search(r"scopes?\s+(?:is\s+|are\s+)?required[^[]*\[([^\]]+)\]", raw, re.IGNORECASE)
    if listed:
        return [
            part.strip().strip("'\"")
            for part in listed.group(1).split(",")
            if part.strip().strip("'\"")
        ]
    return [scope for scope in re.findall(r"\b[a-z_]+(?::[a-z_.]+)+\b", raw)
            if scope.split(":")[0] in {"wiki", "docx", "docs", "drive", "space"}]


def _youtube_sign_in_words(raw: str = "") -> dict[str, Any]:
    return _diagnosis(
        "youtube_login_required", "YouTube 需要登录",
        raw or "YouTube 要求登录后才能下载：可能是年龄限制／会员／私享视频，或触发了「请确认你不是机器人」验证。请到设置 →「视频链接下载登录态」选择你已登录 YouTube 的浏览器后重试。",
        "到设置开启「视频链接下载登录态」（选已登录 YouTube 的浏览器）后重试。",
        "YouTube requires sign-in",
        ('YouTube requires sign-in for this video (age check, bot check, or restricted access).' if raw else
         'YouTube requires sign-in for this video: it may be age-restricted / members-only / private, or it triggered the "confirm you\'re not a bot" check.')
        + ' In Settings → "Video link login", pick a browser where you are signed into YouTube, then retry.',
        'Enable "Video link login" in Settings (pick a browser signed into YouTube) and retry.',
    )


def _about_ai_note(raw: str, provider_key: str) -> bool:
    """A rate limit on a link task that came from the AI service writing the
    note, not from the video platform."""
    return ("AI" in raw or "笔记" in raw or "模型" in raw
            or bool(provider_key and _provider_name(provider_key, "en") in raw))


def diagnose_error(
    error: Any,
    *,
    provider: str = "",
    source_type: str = "",
) -> dict[str, Any]:
    """What to show for ``error``, in Chinese and English, for the page and for
    an agent.  ``provider`` and ``source_type`` are what the job knows about
    itself and the message cannot carry."""
    raw = str(error or "").strip()
    lower = raw.lower()
    provider_key = _provider_from_error(raw, provider)
    pname_zh = _provider_name(provider_key, "zh")
    pname_en = _provider_name(provider_key, "en")
    video_link = _is_video_link(source_type)
    about_link = video_link or bool(_LINK_WORDS_RE.search(raw))

    if INCOMPLETE_TRANSCRIPT in raw:
        return _diagnosis(
            "incomplete_transcript", "转录可能漏掉大段讲话",
            f"{INCOMPLETE_TRANSCRIPT}。关闭人声过滤重试后，仍有大片空白、文字过少或重复。已停止后续处理。",
            "请回听原录音，换用更清晰的音轨或导入已有字幕。",
            "The transcript may be incomplete",
            "A second pass without voice filtering still left large gaps, little text or repetitive lines. Processing stopped.",
            "Check the original recording and use a clearer audio track or existing subtitles.",
            retryable=False,
        )

    # Keep NO_SPEECH in the stored detail so task_flow still skips later steps.
    if is_no_speech(raw):
        skipped = "所以没有剪辑、没写笔记、也没做压缩副本。"
        if NO_SPEECH_QUIET in raw:
            return _diagnosis(
                "no_speech_quiet", "没检测到人声，声音也几乎没有",
                f"{NO_SPEECH_QUIET}，{skipped}"
                "常见原因是录屏时没采到系统声音，或者麦克风是静音的。",
                "检查录屏软件的音频来源（系统声音、麦克风）后重新录；这段视频本来就没有声音的话，点「照画面写笔记」。",
                'No speech and almost no sound',
                'No one speaks and the sound is almost silent, so nothing was cut or written. Usually the recorder took no system sound or the microphone was muted.',
                "Check the recorder's audio source (system sound, microphone) and record again; if the video really has no sound, click Write from the picture.",
                retryable=False, picture_note=True,
            )
        if NO_SPEECH_LONG in raw:
            return _diagnosis(
                "no_speech_long", "没检测到人声",
                f"{NO_SPEECH_LONG}：只有音乐或环境声，照画面写笔记要让模型看很多张图。",
                "要笔记的话点「照画面写笔记」：读出画面上的文字，结合画面写。",
                'No speech',
                'No one speaks; there is only music or background sound. The video is over 10 minutes, so no note was written from the picture unasked.',
                'Click Write from the picture for a note: read the on-screen text and write from the picture.',
                retryable=False, picture_note=True,
            )
        if NO_SPEECH_NO_TEXT in raw:
            return _diagnosis(
                "no_speech_no_text", "没有人声，画面上也没有文字",
                f"{NO_SPEECH_NO_TEXT}，没有可以写笔记的内容，{skipped}",
                "确定里面有人说话的话，检查录屏的音频来源后重新录。",
                'No speech and no text on screen',
                'No one speaks and no text was found on screen, so there is nothing to write a note from.',
                "If someone does speak in it, check the recorder's audio source and record again.",
                retryable=False,
            )
        return _diagnosis(
            "no_speech", "没检测到人声",
            f"{NO_SPEECH}，转录出来是空的，{skipped}"
            "常见原因是录屏时没采到系统声音，或者麦克风是静音的。",
            "检查录屏软件的音频来源（系统声音、麦克风）后重新录；确定里面有人说话的话，把录像发给维护者。",
            'No speech',
            'No speech was detected, so nothing was cut or written. Usually the recorder took no system sound or the microphone was muted.',
            "Check the recorder's audio source (system sound, microphone) and record again; if someone does speak in it, send the recording to the maintainer.",
            retryable=False,
        )

    if _FEISHU_TEXT_RE.search(raw):
        via_cli = "lark-cli" in lower
        cli_message = _CLI_MESSAGE.search(raw)
        cli_words = cli_message.group(1).strip() if cli_message else ""
        if not _CJK_RE.search(cli_words):
            cli_words = ""
        partial = re.search(r"(?:已建好的半截文档：|只写了一部分：)(\S+?)(?:，|$|\s)", raw)

        def with_export_detail(rule: dict[str, Any]) -> dict[str, Any]:
            if partial and partial.group(1) not in rule["detail"]:
                rule["detail"] += (
                    f" 文档已经建好但只写了一部分：{partial.group(1)}，可以打开看看或删掉。"
                )
                rule["en"]["detail"] += (
                    f" A partly written document was left at {partial.group(1)}; open or delete it."
                )
            if cli_words and rule["code"] != "lark_cli_not_installed" and cli_words not in rule["detail"]:
                rule["detail"] += f" lark-cli 的原话：{cli_words}"
                rule["en"]["detail"] += f" lark-cli said: {cli_words}"
            return rule

        if "lark-cli not found" in lower or "没有找到 lark-cli" in raw or "这台电脑上没有找到它" in raw:
            return with_export_detail(_diagnosis(
                "lark_cli_not_installed",
                "没有找到 lark-cli", "「本机身份导出」要用飞书命令行工具 lark-cli，这台电脑上没有找到它。",
                "在终端运行 npm install -g @larksuite/cli 安装，再运行 lark-cli auth login 登录；或在设置的「飞书导出路线」里改选「飞书应用导出」。",
                "lark-cli not found",
                "Local identity export needs the Feishu command-line tool lark-cli, which is not installed on this computer.",
                "Run npm install -g @larksuite/cli, then lark-cli auth login; or switch Lark export route to Feishu app export in Settings.",
                retryable=False,
            ))
        if (
            "missing_scope" in lower
            or "99991679" in lower
            or "99991672" in lower
            or re.search(r"scopes?\s+(?:is\s+|are\s+)?required", raw, re.IGNORECASE)
            or "createwikinodeinspace" in lower
            or "缺少导出需要的权限" in raw
            or "没有开通导出需要的权限" in raw
        ):
            scopes = _feishu_scopes(raw)
            named = "、".join(scopes)
            return with_export_detail(_diagnosis(
                "feishu_missing_scope",
                "飞书登录缺少权限" if via_cli else "飞书应用缺少权限",
                (f"当前 lark-cli 登录身份缺少导出需要的权限{('（' + named + '）') if named else ''}。"
                 if via_cli
                 else f"你的飞书应用没有开通导出需要的权限{('（' + named + '）') if named else ''}。"),
                (f'在终端运行 lark-cli auth login --scope "{" ".join(scopes)}" 补授权后重试。'
                 if via_cli and scopes
                 else ("在终端运行 lark-cli auth login --domain docs --domain drive 补授权后重试。"
                       if via_cli
                       else f"到飞书开放平台 → 你的应用 → 权限管理，开通{((' ' + named + ' ') if named else '云文档相关权限')}，发布新版本后重试；或在设置的「飞书导出路线」里改选「本机身份导出」。")),
                "Missing Feishu permission",
                (f"The {'lark-cli login' if via_cli else 'Feishu app'} lacks a permission the export needs"
                 f"{(' (' + ', '.join(scopes) + ')') if named else ''}."),
                ("Grant the scope with lark-cli auth login --scope, then retry."
                 if via_cli
                 else "Enable the scope for your app on the Feishu open platform, publish a new version, then retry."),
                retryable=False,
            ))
        if via_cli and (
            any(token in lower for token in (
                "not logged in", "not login", "auth login", "token expired", "token_expired",
                "need_user_authorization", "type=authentication", "unauthorized", "refresh token", "auth failed",
                "99991668", "99991677",
            ))
            or "没有可用的登录身份" in raw
            or "未登录" in raw
            or "登录已过期" in raw
            or "登录过期" in raw
        ):
            return with_export_detail(_diagnosis(
                "lark_cli_login_required",
                "本机飞书登录失效", "这台电脑上的 lark-cli 没有可用的登录身份（没登录或登录已过期）。",
                "在终端运行 lark-cli auth login 重新登录，再回来导出。",
                "Local Lark login expired",
                "lark-cli on this computer has no usable login (never signed in, or the login expired).",
                "Run lark-cli auth login in a terminal, then export again.",
            ))
        if "lark credentials not set" in lower or "需要 App ID 和 App Secret" in raw:
            return with_export_detail(_diagnosis(
                "feishu_app_credentials_missing",
                "没有填飞书应用凭证", "「飞书应用导出」需要 App ID 和 App Secret，现在还没有填。",
                "到设置「账号和 Key」里填写 FEISHU APP ID 和 FEISHU APP SECRET；或在「飞书导出路线」里改选「本机身份导出」。",
                "Feishu app credentials missing",
                "Feishu app export needs an App ID and App Secret, and none are set.",
                "Enter FEISHU APP ID and FEISHU APP SECRET in Settings, or switch the route to Local identity export.",
                retryable=False,
            ))
        if (
            "tenant token error" in lower
            or "app secret invalid" in lower
            or "invalid app_secret" in lower
            or "app_secret invalid" in lower
            or re.search(r"code['\"]?\s*[=:]\s*(10003|10014|99991663|99991664)\b", lower)
            or "不接受当前的 App ID" in raw
        ):
            return with_export_detail(_diagnosis(
                "feishu_app_credentials_invalid",
                "飞书应用凭证不对", "飞书不接受当前的 App ID / App Secret（填错了，或 Secret 已经重置）。",
                "到飞书开放平台 → 你的应用 → 凭证与基础信息，复制最新的 App ID 和 App Secret，填回设置「账号和 Key」后重试。",
                "Feishu app credentials rejected",
                "Feishu rejected the App ID / App Secret (wrong, or the secret was reset).",
                "Copy the current App ID and App Secret from the Feishu open platform into Settings, then retry.",
                retryable=False,
            ))
        if (
            "folder not found" in lower
            or "http 404" in lower
            or "notexist" in lower
            or "文件夹不存在" in raw
            or "没有找到设置里填的目标文件夹" in raw
        ):
            return with_export_detail(_diagnosis(
                "feishu_folder_not_found",
                "飞书目标文件夹不存在", "飞书没有找到设置里填的目标文件夹，可能已被删除或移动。",
                "到设置「导出」里重新填写飞书文件夹链接，或清空它后重试。",
                "Feishu folder not found",
                "Feishu could not find the folder set in Settings; it may have been deleted or moved.",
                "Enter the Feishu folder link again in Settings → Export, or clear it, then retry.",
                retryable=False,
            ))
        if (
            any(token in lower for token in ("99991400", "frequency limit", "too many requests", "http 429", "rate limit", "ratelimit"))
            or "请求过于频繁" in raw
            or "限流" in raw
            or "飞书这段时间收到的请求太多" in raw
        ):
            return with_export_detail(_diagnosis(
                "feishu_rate_limited",
                "飞书暂时限制了请求", "飞书这段时间收到的请求太多，暂时拒绝了这次导出。",
                "过一两分钟再导出一次。",
                "Feishu is rate limiting",
                "Feishu is refusing requests for now.",
                "Export again in a minute or two.",
            ))
        if "图片上传失败" in raw:
            return with_export_detail(_diagnosis(
                "feishu_image_upload_failed",
                "飞书图片上传失败", "飞书导出时图片上传失败，文本笔记可能仍可用。",
                "检查飞书应用的图片上传权限后重试。",
                "Feishu image upload failed",
                "Images failed to upload during the Feishu export; the text may still be there.",
                "Check the app's image upload permission, then retry.",
            ))
        if (
            any(token in lower for token in ("permission denied", "forbidden", "http 403", "no permission"))
            or "飞书拒绝了这次写入" in raw
        ):
            return with_export_detail(_diagnosis(
                "feishu_permission_denied",
                "飞书拒绝了写入", "飞书拒绝了这次写入：当前身份对目标位置没有编辑权限。",
                "如果设置里填了飞书文件夹，先把它共享给你的应用（可编辑）或清空它；也可以在「飞书导出路线」里改选「本机身份导出」。",
                "Feishu refused the write",
                "Feishu refused the write: the current identity cannot edit the target location.",
                "Share the Settings folder with your app (can edit) or clear it; or switch to Local identity export.",
                retryable=False,
            ))
        return with_export_detail(_diagnosis(
            "lark_cli_export_failed" if via_cli else "feishu_export_failed",
            "lark-cli 导出失败" if via_cli else "飞书导出失败",
            raw,
            ("在终端运行 lark-cli auth status 看登录状态，处理后重试。"
             if via_cli
             else "检查设置里的「飞书导出路线」和对应的登录或应用凭证后重试。"),
            "lark-cli export failed" if via_cli else "Feishu export failed",
            raw,
            ("Run lark-cli auth status in a terminal, fix what it shows, then retry."
             if via_cli
             else "Check the Lark export route and its login or app credentials in Settings, then retry."),
        ))

    if raw == "user_cancelled" or "这个任务是你取消的" in raw:
        return _diagnosis("user_cancelled", "已取消", "这个任务是你取消的。", "需要的话点「重新提交」。",
                   "Cancelled", "You cancelled this task.", "Click Submit again if you need it.")
    if raw == "client_disconnect" or "网页在文件传完之前被关掉或刷新了" in raw:
        return _diagnosis(
            "client_disconnect", "上传中断了",
            "网页在文件传完之前被关掉或刷新了，HourNote 没收到完整的文件。",
            "重新提交一次，传完之前别关网页；本机文件可以用「本机文件」直接选，不用上传。",
            "Upload interrupted",
            "The page was closed or reloaded before the file finished uploading.",
            'Submit again and keep the page open; for a file on this machine use "Local file" instead of uploading.',
        )
    permission_denied = "operation not permitted" in lower or "permission denied" in lower or "读写这个位置" in raw
    folder_access_lost = "失去了访问自己程序文件夹的权限" in raw or (
        "operation not permitted" in lower and "/" not in raw
    )
    if folder_access_lost:
        return _diagnosis(
            "backend_folder_access_lost", "后台服务没有文件夹权限",
            "后台服务失去了访问自己程序文件夹的权限（macOS 隐私保护），重试不会好。",
            "退出 HourNote 再重新打开；还不行就到「系统设置 → 隐私与安全性 → 文件与文件夹」，给启动它的终端或应用打开「文稿」权限。",
            "The background service lost folder access",
            ("The background service lost permission to its own program folder (macOS privacy protection); retrying will not help."
             if permission_denied else
             "The background service lost permission to its own folder (macOS privacy protection). Retrying will not help."),
            "Quit and reopen HourNote. If it persists, open System Settings → Privacy & Security → "
            f"Files and Folders and allow Documents for the terminal or app that starts {'it' if permission_denied else 'HourNote'}.",
            retryable=False,
        )
    if permission_denied:
        where = _PATH_IN_TEXT.search(raw)
        path_zh = f"（{where.group(1)}）" if where else ""
        path_en = f" ({where.group(1)})" if where else ""
        windows = sys.platform == "win32"
        return _diagnosis(
            "file_permission", "没有权限读写这个文件",
            (f"Windows 不让 HourNote 读写这个位置{path_zh}：文件可能正被别的程序打开，或者放在受保护的文件夹里（Windows 安全中心的「受控文件夹访问」）。"
             if windows else
             f"macOS 的隐私设置挡住了 HourNote 读写这个位置{path_zh}，常见于「下载」「桌面」、外接硬盘和别的 App 的文件夹。"),
            ("关掉正在用这个文件的程序再重试，或把文件挪到「视频」「文档」里再提交。"
             if windows else
             "在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」里允许启动 HourNote 的程序，或把文件挪到「影片」「文稿」里再提交。"),
            "No permission to read or write this file",
            (f"Windows kept HourNote from this location{path_en}: the file may be open in another program, or sit in a protected folder (Controlled folder access in Windows Security)."
             if windows else
             f"macOS privacy settings kept HourNote from this location{path_en} (often Downloads, Desktop, external drives or another app's folder)."),
            ("Close the program using the file and try again, or move the file to Videos or Documents."
             if windows else
             "Allow the program that starts HourNote under System Settings → Privacy & Security → Full Disk Access, or move the file to Movies or Documents."),
        )
    if (
        "failed to fetch" in lower
        or "networkerror" in lower
        or "network error" in lower
        or "load failed" in lower
        or "err_connection_refused" in lower
        or "econnrefused" in lower
    ):
        return _diagnosis(
            "backend_unreachable", "本机服务没有响应",
            "本机服务没有响应，请重新打开 HourNote；任务和记录都还在。",
            "重新打开 HourNote 后再试一次。",
            "The local service is not responding",
            "The local service is not responding. Reopen HourNote; your tasks and records are still there.",
            "Reopen HourNote and try again.",
        )
    if "抖音的登录信息过期了" in raw:
        return _diagnosis(
            "douyin_login_expired", "抖音登录信息过期", raw,
            "在浏览器里打开 douyin.com 登录一次，再重试这个链接。",
            "Douyin login expired",
            "Douyin needs a fresh login in your browser before this link can be read.",
            "Open douyin.com in your browser, sign in once, then retry this link.",
        )
    if _link_cookie_store_unreadable(raw, lower):
        return _diagnosis(
            "video_cookies_unreadable", "读不到浏览器登录态",
            _zh_or(raw, "读不到所选浏览器的登录信息（cookie 库打不开或解不开），这次没法用它下载。"),
            "到设置的「视频链接下载登录态」换一个浏览器、点「检测登录态」确认，或者选「关闭」，再重试。",
            "Browser login could not be read",
            "The browser login chosen in Settings could not be read (its cookie store could not be opened or decrypted), so it could not be used for this download.",
            'In Settings → "Video link login", pick another browser and press "Check login", or choose Off, then retry.',
        )
    if "YouTube 需要验证「不是机器人」" in raw:
        return _diagnosis(
            "youtube_bot_check", "YouTube 需要验证", raw,
            "完成验证后，在设置的「视频链接下载登录态」里选中同一个浏览器，再重试。",
            "YouTube verification required",
            "Open the original video in your browser and complete verification.",
            "Select that browser under Settings → Video link login before retrying.",
        )
    if "YouTube" in raw and ("登录" in raw or "机器人" in raw or "年龄" in raw):
        return _youtube_sign_in_words(raw)
    if "已拒绝" in raw and ("不是这台电脑" in raw or "不是本机页面" in raw or "仅接受本机请求" in raw):
        return _diagnosis(
            "non_local_request_refused", "不是本机的请求，已拒绝",
            raw,
            "在运行 HourNote 的这台电脑上用 http://127.0.0.1 打开它。",
            "Refused: not a request from this computer",
            "HourNote only answers pages opened on the computer that runs it.",
            "Open HourNote at http://127.0.0.1 on the computer that runs it.",
            retryable=False,
        )
    if "从其他设备访问需要访问令牌" in raw or "从局域网里的其他设备打开 HourNote" in raw:
        return _diagnosis(
            "lan_access_token_missing", "这台设备还没填访问令牌",
            "从局域网里的其他设备打开 HourNote，要先填入运行它的那台电脑上设置的访问令牌。",
            "打开「菜单 → Agent 接入」，填入访问令牌后刷新页面。",
            "This device has no access token yet",
            "Opening HourNote from another device on the network needs the access token set on the computer that runs it.",
            "Open Menu → Agent access, enter the access token, then reload the page.",
            retryable=False,
        )
    if about_link and "没有给出可下载的视频" in raw:
        return _diagnosis(
            "video_link_no_media", "平台没有给出可下载的视频",
            _zh_or(raw, "平台没有给出可以下载的视频，可能是图文、已删除或私密作品。"),
            "在平台里打开确认；能播放的话，下载到本机后用「本机文件」处理。",
            "The platform gave no downloadable video",
            "The platform returned no video to download; it may be an image post, deleted, or private.",
            "Open it on the platform to check; if it plays, download it and upload the file.",
        )
    if about_link and "解析成功，但下载没有成功" in raw:
        return _diagnosis(
            "video_link_download_failed", "视频下载没有成功",
            _zh_or(raw, "链接解析成功了，但下载视频时失败。"),
            "稍后重试；反复失败的话，下载到本机后用「本机文件」处理。",
            "The video did not download",
            "The link resolved, but downloading the video failed.",
            "Retry later; if it keeps failing, download it and upload the file.",
        )
    if about_link and ("需要登录后才能" in raw or "需要已登录" in raw):
        return _diagnosis(
            "video_link_login_required", "这个链接需要登录",
            _zh_or(raw, "平台要求登录后才能下载这个视频。"),
            "到设置里选择已登录这个平台的浏览器，再重试；或下载到本机后用「本机文件」处理。",
            "This link needs a signed-in browser",
            "The platform requires a signed-in account to download this video.",
            "Pick a browser signed into the platform in Settings and retry, or download it and upload the file.",
        )
    if (about_link and "视频或字幕获取" not in raw and not _about_ai_note(raw, provider_key)
            and ("限制了请求" in raw or "请求过于频繁" in raw)):
        return _diagnosis(
            "video_link_rate_limited", "平台暂时限制了请求",
            _zh_or(raw, "平台暂时限制了这台电脑的请求。"),
            "过几分钟再重试。",
            "The platform is rate limiting",
            "The platform is temporarily limiting requests from this computer.",
            "Retry in a few minutes.",
        )
    if "视频时长过长" in raw:
        return _diagnosis(
            "video_link_too_long", "视频太长",
            _zh_or(raw, "视频时长超过了当前限制。"),
            "下载到本机，用「本机文件」处理。",
            "Video is too long",
            "The video is longer than the current limit.",
            "Download it, split it, and upload the parts.",
            retryable=False,
        )
    if about_link and (
        "图文" in raw
        or "image post" in lower
        or "photo post" in lower
        or "slideshow" in lower
    ):
        return _diagnosis(
            "video_link_image_post", "这条是图文，不是视频",
            _zh_or(raw, "这个链接是图文作品，里面没有视频可以下载。"),
            "换一个视频链接。",
            "This is an image post, not a video",
            "This link is an image post; there is no video in it to download.",
            "Use a link to a video instead.",
            retryable=False,
        )
    if about_link and (
        "会员" in raw
        or "试看" in raw
        or "付费" in raw
        or "充电专属" in raw
        or "members-only" in lower
        or "channel's members" in lower
        or "members only" in lower
        or "preview only" in lower
        or "only a preview" in lower
        or "requires payment" in lower
    ):
        return _diagnosis(
            "video_link_member_content", "会员或付费内容",
            _zh_or(raw, "这是会员、付费或试看内容，只能拿到试看片段，没法下载完整视频。"),
            "如果你有这段视频的完整文件，用「本机文件」处理。",
            "Members-only or paid content",
            "This is members-only, paid, or preview content; only a preview can be fetched, not the full video.",
            "If you have the full file, process it with Local files instead.",
            retryable=False,
        )
    if about_link and (
        "私密" in raw
        or "仅自己可见" in raw
        or "仅粉丝可见" in raw
        or "私享" in raw
        or "private video" in lower
        or "this video is private" in lower
    ):
        return _diagnosis(
            "video_link_private", "私密视频",
            _zh_or(raw, "这是私密或仅部分人可见的视频，没有权限的账号看不到。"),
            "如果你的账号能看，到设置的「视频链接下载登录态」选登录了这个账号的浏览器，再重试。",
            "Private video",
            "This video is private or limited to some viewers; an account without access cannot see it.",
            'If your account can see it, pick the browser signed into that account in Settings → "Video link login", then retry.',
        )
    queued_source_missing = "queued source file is missing" in lower or "原始文件已不存在" in raw
    source_cleaned_up = "已按保留策略清理" in raw
    if queued_source_missing or source_cleaned_up or "source file not found" in lower or "找不到原始文件" in raw:
        if queued_source_missing:
            detail = "找不到原始文件，可能被移动或删除了。请重新选择原文件。"
        else:
            detail = raw if source_cleaned_up else "找不到原始文件，可能被移动或删除了。"
        return _diagnosis(
            "source_file_missing", "原始文件已不存在", detail,
            "重新选择原文件后再处理。",
            "Source file missing",
            ("The background task cannot find the source file. It may have been cleaned up." if queued_source_missing else
             "The original file cannot be found; it may have been moved or deleted."),
            "Upload the source file again." if queued_source_missing else "Select the source file again and process it.",
            retryable=False,
        )
    if about_link and (
        re.search(r"已删除|被.{0,6}删除", raw) is not None
        or "已下架" in raw
        or "作品不存在" in raw
        or "视频不存在" in raw
        or "has been removed" in lower
        or "been deleted" in lower
        or "no longer available" in lower
    ):
        return _diagnosis(
            "video_link_deleted", "视频已删除或下架",
            _zh_or(raw, "这个视频已经被删除或下架，链接打不开了。"),
            "确认链接在浏览器里还能打开；打不开就换一个链接。",
            "Video deleted or removed",
            "This video has been deleted or taken down; the link no longer opens.",
            "Check that the link still opens in a browser; if not, use another link.",
            retryable=False,
        )
    if _link_size_limit(raw, lower, video_link):
        return _diagnosis(
            "video_link_too_large", "视频超过链接下载上限",
            _zh_or(raw, "这个视频超过了链接下载的大小上限，重试也一样。"),
            "先在浏览器或平台客户端里把视频下载到本机，再用「本机文件」处理。",
            "Video exceeds the link download limit",
            "This video is larger than the link download limit; retrying gives the same result.",
            "Download the video to this computer first (browser or the platform app), then process it with Local files.",
            retryable=False,
        )
    if about_link and (
        "unsupported url" in lower
        or "不支持这个网站" in raw
        or "不支持该网站" in raw
        or "不支持这个链接" in raw
        or "不支持的链接" in raw
        or "暂不支持这个平台" in raw
        or "目前只支持" in raw
        or "这个网站的链接还不支持" in raw
    ):
        return _diagnosis(
            "video_link_unsupported_site", "不支持这个网站",
            _zh_or(raw, "这个网站的链接还不支持。目前支持抖音、Bilibili、YouTube 和 .mp4 直链。"),
            "把视频下载到本机后用「本机文件」处理。",
            "Site not supported",
            "Links from this site are not supported. Douyin, Bilibili, YouTube, and direct .mp4 links are.",
            "Download the video to this computer and process it with Local files.",
            retryable=False,
        )
    # A refused video download can mention browser login. Those login words
    # alone do not make the failure an AI key problem.
    refused_download = "http error 403" in lower or "视频下载失败：403" in raw or "forbidden" in lower
    refused_link = "平台拒绝了这个链接" in raw or "平台拒绝下载当前视频" in raw
    explicit_key_failure = any(token in lower for token in (
        "incorrect api key", "invalid_api_key", "apikey-error", "api-key-error", "authentication_error",
        "authentication fails",
    ))
    key_rejected = (
        "lark" not in lower
        and "feishu" not in lower
        and "飞书" not in raw
        and (
            explicit_key_failure
            or "invalid api key" in lower
            or "api key 不被接受" in lower
            or "authenticationerror" in lower
            or "http 401" in lower
            or re.search(r"\b401\b", lower) is not None
            or "unauthorized" in lower
            or "invalid_request_error: incorrect" in lower
            or "login is required" in lower
            or ("login" in lower and "summary" in lower)
            or "账号未登录" in raw
            or "登录态" in raw
            or "重新登录" in raw
            or "不接受当前的 API Key" in raw
        )
    )
    download_login_failure = key_rejected and not explicit_key_failure and (refused_download or refused_link)
    if key_rejected and not download_login_failure:
        return _diagnosis(
            "invalid_api_key", f"{pname_zh} API Key 无效",
            f"AI 笔记没有生成：{pname_zh} 不接受当前的 API Key（无效、已失效或没有权限）。转录和字幕已保存。",
            f"到设置页替换 {pname_zh} 的 API Key，再回到编辑器点「写笔记」。",
            f"{pname_en} API key is invalid",
            f"The AI note was not generated: {pname_en} rejected the current API key (invalid, expired, or without permission). Transcript and subtitles are saved.",
            f"Replace the {pname_en} API key in Settings, then return to the editor and click Write the note.",
        )
    if (
        "error code: 429" in lower
        or "rate limit reached" in lower
        or "rate_limit_error" in lower
        or "rate limit exceeded" in lower
        or "限流" in lower
        or ("请求过于频繁" in raw and _about_ai_note(raw, provider_key))
        or "这段时间收到的请求太多" in raw
    ):
        return _diagnosis(
            "ai_rate_limited", f"{pname_zh} 暂时限流",
            f"AI 笔记没有生成：{pname_zh} 这段时间收到的请求太多，暂时拒绝了。转录和字幕已保存。",
            "过几分钟回到编辑器点「写笔记」；反复出现就到服务商后台看额度。",
            f"{pname_en} is rate limiting requests",
            f"The AI note was not generated: {pname_en} is refusing requests for now. Transcript and subtitles are saved.",
            "Return to the editor in a few minutes and click Write the note; if it keeps happening, check your plan at the provider.",
        )
    if "一次最多提交" in lower or "too many files" in lower:
        return _diagnosis(
            "too_many_files", "一次选的文件太多", raw,
            "分成几批提交。",
            "Too many files at once",
            "More files were selected than one batch allows.",
            "Submit them in smaller batches.",
            retryable=False,
        )
    if (
        "quota" in lower
        or "balance" in lower
        or "insufficient_funds" in lower
        or "额度" in lower
        or "余额" in lower
        or "欠费" in lower
    ):
        return _diagnosis(
            "provider_balance_exhausted", f"{pname_zh} 余额用完了",
            f"AI 笔记没有生成：{pname_zh} 账号的余额或额度已用完。转录和字幕已保存。",
            f"到 {pname_zh} 的控制台充值，或在设置页换一个服务商，再回到编辑器点「写笔记」。",
            f"{pname_en} balance is exhausted",
            f"The AI note was not generated: the {pname_en} account has no balance or quota left. Transcript and subtitles are saved.",
            f"Top up at {pname_en}, or switch provider in Settings, then return to the editor and click Write the note.",
        )
    if "no position encodings are defined" in lower or "本机的说话人区分模型无法处理当前音频长度" in raw:
        return _diagnosis(
            "diarization_unsupported", "说话人区分不可用",
            "本机的说话人区分模型无法处理当前音频长度。请关闭说话人区分。",
            "关闭说话人区分后重试。",
            "Diarization unavailable",
            "Local diarization cannot handle this audio length. Disable diarization.",
            "Disable diarization and retry.",
        )
    if (
        "confirm you're not a bot" in lower
        or "confirm your age" in lower
        or "sign in to confirm" in lower
        or "inappropriate for some users" in lower
    ):
        return _youtube_sign_in_words()
    if refused_download or refused_link:
        explain_browser_login = download_login_failure or not refused_download
        return _diagnosis(
            "platform_forbidden", "平台拒绝下载",
            "视频平台拒绝了这个链接的下载请求。" if explain_browser_login else "平台拒绝下载当前视频。",
            ("稍后重试、在设置里开启浏览器登录态（cookies），或改用本机上的视频文件。" if explain_browser_login else
             "稍后重试、到设置开启「视频链接下载登录态」，或改用本机上的视频文件。"),
            "Platform refused download",
            ("The video platform refused this link's download request." if explain_browser_login else
             "The platform refused this video download."),
            ("Retry later, enable browser login (cookies) in Settings, or use a local video file." if explain_browser_login else
             'Retry later, enable "Video link login" in Settings, or upload the local video.'),
        )
    if "http error 429" in lower or "too many requests" in lower or "视频或字幕获取" in raw:
        return _diagnosis(
            "platform_rate_limited", "平台请求过于频繁",
            "平台请求过于频繁，暂时限制了视频或字幕获取。请稍后重试，或改用本机上的视频或字幕文件。",
            "稍后重试，或直接用本机上的视频或字幕文件。",
            "Platform rate limit",
            "The platform is temporarily rate-limiting video or subtitle access. Retry later, or upload the local video/subtitle file.",
            "Retry later, or upload the local video/subtitle file.",
        )
    if "stt processing timed out" in lower or "转写超时" in raw or "转录很长时间没有任何进展" in raw:
        return _diagnosis(
            "stt_timeout", "转录超时",
            "转录很长时间没有任何进展，被当作卡住中止了。",
            "重试一次。同一个文件反复卡住，把本机日志发给维护者。",
            "Transcription timed out",
            "Transcription made no progress for a long time and was stopped as stuck.",
            "Retry once. If the same file gets stuck again, send the local log to the maintainer.",
        )
    if "抖音视频文件下载连不上" in raw or "下载视频文件这一步连不上" in raw:
        return _diagnosis(
            "douyin_media_unreachable", "抖音视频下载连不上",
            "链接已经解析成功，下载视频文件这一步连不上。多半是开着全局模式的 VPN 或加速器，把抖音的下载绕到了境外。",
            "把 VPN 切成智能或规则模式，或把抖音（douyinvod.com）设成直连，再重新提交。",
            "Douyin video unreachable",
            "The link was parsed, but the video file itself could not be reached. Usually a VPN in global mode is routing Douyin abroad.",
            "Switch the VPN to smart or rule mode, or set Douyin (douyinvod.com) to direct, then submit again.",
        )
    if "视频下载超时" in raw or "视频下载时间过长" in raw or (video_link and ("timed out" in lower or "timeout" in lower)):
        return _diagnosis(
            "video_download_timeout", "视频下载超时",
            "视频下载时间过长，可能是视频较大或当前网络较慢。",
            "稍后重试，或改用本机上的视频文件。",
            "Video download timed out",
            "The video download took too long, likely due to a large video or slow network.",
            "Retry later, or upload the local video.",
        )
    if "timed out" in lower or "timeout" in lower or "超时" in raw or "超过时间上限被中止" in raw:
        return _diagnosis(
            "processing_timeout", "处理超时",
            "这一步超过时间上限被中止。通常是素材太长，或这台机器当时很忙。",
            "重试一次；素材很长的话先拆成几段再处理。",
            "Processing timed out",
            "This step was stopped at its time limit, usually because the material is long or the machine was busy.",
            "Retry once; split long material into parts first.",
        )
    if "抖音解析服务这次没有返回结果" in raw:
        return _diagnosis(
            "video_link_resolver_empty", "抖音解析服务这次没返回结果",
            raw,
            "稍后重试；视频本身没有问题。",
            "The Douyin resolver came back empty",
            "The third-party Douyin resolver returned nothing three times in a row; the video itself is fine.",
            "Retry later.",
        )
    if "暂时无法自动解析这个视频链接" in raw:
        return _diagnosis(
            "video_link_parse_failed", "链接暂时无法解析",
            "暂时无法自动解析这个视频链接。请换一个分享链接，或直接选本机上的视频文件。",
            "换一个分享链接，或直接选本机上的视频文件。",
            "Link cannot be parsed",
            "HourNote cannot parse this video link yet. Try another share link, or upload the video file directly.",
            "Try another share link, or upload the video file directly.",
        )
    if "downloaded video is too large" in lower or "file is too large" in lower or "视频文件过大" in raw or "文件超过当前上传限制" in raw:
        return _diagnosis(
            "file_too_large", "文件超过限制",
            "文件超过当前上传限制。请压缩视频、拆分文件，或调高后端上传大小限制。",
            "压缩或拆分文件后重试。",
            "File too large",
            "The file exceeds the current upload limit.",
            "Compress or split the file, then retry.",
        )
    if "unsupported transcript file type" in lower or "不支持这个字幕/转录文件格式" in raw:
        return _diagnosis(
            "unsupported_transcript_type", "字幕格式不支持",
            "不支持这个字幕/转录文件格式。请选择 SRT、VTT、TXT 或 Markdown 文件。",
            "换成 SRT、VTT、TXT 或 Markdown 后重试。",
            "Subtitle format unsupported",
            "This transcript format is unsupported. Upload SRT, VTT, TXT, or Markdown.",
            "Use SRT, VTT, TXT, or Markdown and retry.",
            retryable=False,
        )
    if "unsupported file type" in lower or "不支持这个文件格式" in raw:
        return _diagnosis(
            "unsupported_file_type", "文件格式不支持",
            "不支持这个文件格式。请选择视频或音频文件。",
            "换成支持的视频或音频文件后重试。",
            "File format unsupported",
            "This file format is unsupported. Upload a video or audio file.",
            "Use a supported video or audio file and retry.",
            retryable=False,
        )
    if (
        "queued processing request failed" in lower
        or "queued transcript summary request failed" in lower
        or "处理流程调用转录接口失败" in raw
        or "后台任务调用笔记生成接口失败" in raw
    ):
        if "summary" in lower or "笔记生成接口失败" in raw:
            return _diagnosis(
                "queue_summary_failed", "后台笔记生成调用失败",
                "后台任务调用笔记生成接口失败。请重试；如果连续出现，请重启后端服务。",
                "重试；如果转录已保存，打开结果后点「写笔记」。",
                "Background note request failed",
                "The background task could not call the note endpoint. Retry or restart the backend.",
                "Retry; if the transcript is saved, reopen the result and regenerate the note.",
            )
        return _diagnosis(
            "queue_processing_failed", "后台队列调用失败",
            "处理流程调用转录接口失败。请重试；如果连续出现，请重启后端服务。",
            "重试；如果连续出现，重启后端服务后再提交。",
            "Background queue request failed",
            "The processing flow could not call the transcription endpoint. Retry or restart the backend.",
            "Retry; if it keeps failing, restart the backend and submit again.",
        )
    if "unsupported note generation mode" in lower or "chapter_coverage" in lower or "不支持这类笔记生成模式" in raw:
        return _diagnosis(
            "unsupported_note_mode", "笔记模式不受当前版本支持",
            "当前版本不支持这类笔记生成模式。",
            "打开结果点「写笔记」再写一次；用 agent 提交的，让它提交时不指定笔记模式。",
            "Note mode unsupported",
            "This note generation mode is not supported by this version.",
            "Open the result and click Write the note; if your agent submitted it, have it submit without a note mode.",
            retryable=False,
        )
    if "empty result" in lower or "returned empty" in lower or "空笔记" in raw:
        return _diagnosis(
            "empty_ai_note", "AI 返回了空笔记",
            "AI 返回了空笔记，没有生成可用内容。",
            "点「写笔记」再试；如果重复出现，换一个写笔记的模型，或交给你的 agent 写。",
            "AI returned an empty note",
            "The AI returned an empty note and produced no usable content.",
            "Regenerate the note; if it repeats, use direct mode or adjust the prompt.",
        )

    # Local failure messages that are more specific than the final fallback.
    if "render batch failed" in lower or ("error while" in lower and "ffmpeg" in lower) or "导出这一步出错了" in raw:
        return _diagnosis(
            "render_failed", "导出剪后视频时出错了",
            "导出这一步出错了，原片没有动，剪辑判断和转录稿都还在。"
            + ("出错的是这台 Mac 的硬件编码器。" if "videotoolbox" in lower else ""),
            "让 HourNote 再导出一次：处理记录里有「重做这一步」就点它（agent 用 resume_task），没有就在处理说明里点任意一处改判（agent 用 flip_cut_decision）。连续失败的话把这条任务的报错发给维护者。",
            'Exporting the cut video failed',
            'Exporting failed; the original was not changed, and the cut decisions and transcript are still there.',
            "Have HourNote export again: use Redo this step in the task record (or resume_task for an agent), or change any cut decision to redo it (flip_cut_decision for an agent). If it keeps failing, send this task's error to the maintainer.",
        )
    if "no module named yt_dlp" in lower or "no module named 'yt_dlp'" in lower or "本机缺少视频链接解析组件" in raw:
        return _diagnosis(
            "video_parser_config_missing", "视频解析组件缺失",
            "本机缺少视频链接解析组件。",
            "安装项目依赖后重启 HourNote，或暂时改用本机上的视频文件。",
            'Video parser component missing',
            'This computer is missing the video-link parser component.',
            'Install the project dependencies and restart HourNote, or use a local video file for now.',
            retryable=False,
        )
    bilibili_link_failed = "这个 B 站链接" in raw
    if bilibili_link_failed or "B 站拒绝了" in raw:
        return _diagnosis(
            "bilibili_link_failed",
            "B 站链接无法下载" if bilibili_link_failed else "B 站拒绝下载",
            raw,
            ("按提示处理，或改用本机上的视频文件。" if bilibili_link_failed else
             "稍后重试，或改用本机上的视频文件。"),
            "Bilibili link could not be downloaded",
            ("This Bilibili link cannot be downloaded." if bilibili_link_failed else
             "Bilibili refused the download."),
            ("Follow the message, or use a local video file." if bilibili_link_failed else
             "Retry later, or use a local video file."),
            retryable=False,
        )
    if "这个 YouTube 链接" in raw:
        return _diagnosis(
            "youtube_link_failed", "YouTube 视频无法获取", raw,
            "按提示处理，或改用本机上的视频文件。",
            "YouTube video could not be fetched",
            "This YouTube link cannot be opened.",
            "Follow the message, or use a local video file.",
            retryable=False,
        )
    if "fresh cookies" in lower or "cookies are needed" in lower or "抖音要求先在浏览器里访问过抖音" in raw:
        return _diagnosis(
            "douyin_fresh_cookies", "抖音拒绝了不带登录的请求",
            "抖音要求先在浏览器里访问过抖音（需要新的 cookies），这次请求被拒绝了。",
            "在浏览器里打开 douyin.com（登录更好），在设置里选这个浏览器的登录态后再提交；"
            "或把视频下载到本机后用「本机文件」处理。",
            'Douyin refused the request without a login',
            'Douyin needs the browser to have visited Douyin first (fresh cookies), so this request was refused.',
            "Open douyin.com in your browser (signing in is better), pick that browser's login in Settings, and submit again; or download the video and process it with Local files.",
            retryable=False,
        )
    if any(
        token in raw
        for token in ("视频链接只允许使用公网", "视频下载地址不属于允许的公网媒体域名", "视频链接端口无效", "无账号信息的公网地址", "HourNote 不访问的端口或域名")
    ):
        return _diagnosis(
            "video_source_address_refused", "视频地址不在允许范围",
            "这个视频的下载地址用了 HourNote 不访问的端口或域名，重试也是同样结果。",
            "把视频下载到本机后用「本机文件」处理。",
            'Video address is not allowed',
            "This video's download address uses a port or domain HourNote does not access; retrying gives the same result.",
            'Download the video to this computer and process it with Local files.',
            retryable=False,
        )
    if "必须解析到公网地址" in raw or "不能访问本机、内网或云元数据服务" in raw or "这个地址指向不可安全请求的位置" in raw:
        return _diagnosis(
            "unsafe_video_source_url", "视频链接无法安全访问",
            "这个地址指向不可安全请求的位置。",
            "改用可公开访问的视频链接，或直接用本机上的文件。",
            'Video link cannot be accessed safely',
            'This address points somewhere that cannot be requested safely.',
            'Use a publicly accessible video link, or use a local file instead.',
            retryable=False,
        )
    if any(
        token in lower
        for token in ("po token", "gvs po token", "sabr streaming", "the page needs to be reloaded")
    ) or "youtube 原视频下载受限" in raw or "原视频下载被客户端校验拦住" in raw:
        return _diagnosis(
            "youtube_media_restricted", "YouTube 原视频下载受限",
            "YouTube 字幕不可用，同时原视频下载被客户端校验拦住。",
            "改用本机上的视频或字幕文件，或配置高级本地下载环境后重试。",
            'YouTube original video download is restricted',
            'YouTube captions are unavailable, and the original video download is blocked by a client check.',
            'Use a local video or subtitle file, or configure an advanced local download setup and retry.',
        )
    if any(token in lower for token in ("no captions", "no subtitles")) or "没有可用字幕" in raw or "没有获取到可用字幕" in raw:
        return _diagnosis(
            "youtube_no_captions", "YouTube 没有可用字幕",
            "这个视频没有获取到可用字幕。",
            "改用本机上的视频、音频或字幕文件。",
            'YouTube has no available captions',
            'No usable captions were fetched for this video.',
            'Use a local video, audio, or subtitle file.',
        )
    if any(token in lower for token in (
        "unexpected_eof", "eof occurred in violation of protocol", "connection reset",
        "connection aborted", "remote end closed connection", "remotedisconnected",
        "connectionreseterror", "winerror 10054", "ssl:", "incompleteread",
    )) or "连接在传输中途被断开了" in raw:
        return _diagnosis(
            "network_connection_dropped", "网络连接中断",
            "连接在传输中途被断开了，连着试了三次都没成功。多半是网络不稳，或代理、加速器在中途断开了连接。",
            "过一会儿再提交一次；开着代理或加速器的话，可以先关掉再试。",
            'Network connection dropped',
            'The connection dropped halfway and three retries all failed. Usually the network is unstable, or a proxy or accelerator broke the connection.',
            'Submit again later; if a proxy or accelerator is on, turn it off and try again.',
        )
    if "没有识别到视频链接" in raw or "没有识别到完整的视频 URL" in raw:
        return _diagnosis(
            "video_link_missing", "没有识别到视频链接",
            "没有识别到完整的视频 URL。",
            "粘贴完整分享文本或视频 URL 后重试。",
            'No video link found',
            'No complete video URL was found.',
            'Paste the full share text or video URL and retry.',
        )
    if "no file uploaded" in lower or "没有收到上传文件" in raw:
        return _diagnosis(
            "file_missing", "没有收到文件",
            "没有收到上传文件。",
            "重新选择文件后提交。",
            'No file received',
            'No uploaded file was received.',
            'Select the file again and submit.',
        )
    if "媒体文件为空" in raw:
        return _diagnosis(
            "media_file_empty", "媒体文件为空", raw,
            "重新选择原始媒体文件后提交。",
            "Media file is empty",
            "The media file is empty.",
            "Select the original media file again and submit.",
            retryable=False,
        )
    if "媒体内容与文件扩展名不一致" in raw:
        return _diagnosis(
            "media_extension_mismatch", "媒体格式与扩展名不一致", raw,
            "使用原始文件或正确的扩展名后重新提交。",
            "Media format does not match the extension",
            "The media content does not match the file extension.",
            "Use the original file or the correct extension and submit again.",
            retryable=False,
        )
    if "没有可转录的音轨" in raw:
        return _diagnosis(
            "media_audio_stream_missing", "没有可转录的音轨", raw,
            "换一个包含系统声音或麦克风声音的音视频文件。",
            "No transcribable audio track",
            "The media has no transcribable audio track.",
            "Use an audio or video file that includes system sound or microphone sound.",
            retryable=False,
        )
    if "媒体文件无法读取" in raw or "媒体中的音频无法读取" in raw or "文件可能已损坏" in raw:
        return _diagnosis(
            "media_unreadable", "媒体文件无法读取",
            "文件可能已损坏，或内容与扩展名不匹配。",
            "重新导出或更换媒体文件后提交。",
            'Media file cannot be read',
            'The file may be corrupt, or its content does not match the extension.',
            'Re-export or replace the media file and submit.',
            retryable=False,
        )
    if "媒体预检暂不可用" in raw or "本机暂时无法安全检查媒体文件" in raw:
        return _diagnosis(
            "media_preflight_unavailable", "媒体预检暂不可用",
            "本机暂时无法安全检查媒体文件。",
            "检查 FFmpeg 环境后重试。",
            'Media preflight unavailable',
            'This computer cannot safely check the media file right now.',
            'Check the FFmpeg setup and retry.',
        )
    if "job not found" in lower or "任务不存在" in raw or "归属" in raw or "任务记录没有在当前本机任务库中找到" in raw:
        return _diagnosis(
            "job_not_found", "没有找到任务",
            "任务记录没有在当前本机任务库中找到。",
            "刷新处理记录；如果仍找不到，请重新提交任务。",
            'Task not found',
            "The task record was not found in this computer's task store.",
            'Refresh the processing records; if it is still missing, submit the task again.',
        )
    if "视频下载失败" in raw:
        return _diagnosis(
            "video_download_failed", "视频下载失败",
            raw,
            "稍后重试、配置浏览器 cookies，或改用本机上的视频文件。",
            'Video download failed',
            'The video download failed.',
            'Retry later, configure browser cookies, or use a local video file.',
        )
    return _diagnosis(
        "unknown_error", "任务处理失败",
        raw or "处理失败，但没有返回具体原因。请重试一次。",
        ("重试一次；如果连续失败，请把任务详情发给维护者排查。" if raw else
         "重新提交任务；如果连续失败，请把任务详情发给维护者排查。"),
        "Task failed", raw or "The task failed without a specific reason. Try again.",
        ("Retry once; if it keeps failing, send the task detail to the maintainer." if raw else
         "Submit again; if it keeps failing, send the task detail to the maintainer."),
    )


# ---- Playback audio ---------------------------------------------------------
#
# The MP3 the editor plays when the recording is not kept is encoded beside the
# transcription; when that fails after the transcription started, the task
# still finishes and the reason is stored as ``playback_audio_error``, ffmpeg's
# own last lines (decision 4.23).  These are the words the page and agents give.
_DISK_FULL = ("no space left on device", "disk full", "磁盘已满", "磁盘满")


def playback_audio_diagnosis(result: Any) -> dict[str, Any] | None:
    """Why this task has no playback audio, or None when it has one (made
    later, by a retry) or nothing went wrong making it. ``error`` keeps
    ffmpeg's text for an agent; the editor shows ``detail`` under its player
    when nothing can play, and never quotes it."""
    if not isinstance(result, dict):
        return None
    artifacts = result.get("artifacts") if isinstance(result.get("artifacts"), dict) else {}
    if artifacts.get("playback_audio") or result.get("playback_audio_available"):
        return None
    raw = str(result.get("playback_audio_error") or "").strip()
    if not raw:
        return None
    if any(token in raw.lower() for token in _DISK_FULL):
        detail = "播放用的音频没做成：当时这台电脑的磁盘满了。转录稿和笔记不受影响。"
        action = "腾出磁盘空间后重新提交这条（agent 用 retry_task）；只想边听边校对的话，选择原始音视频就行。"
    else:
        detail = "播放用的音频没做成：把录音转成播放用的音频时出错了。转录稿和笔记不受影响。"
        action = "选择原始音视频就能边听边校对；要 HourNote 自己存一份，重新提交这条（agent 用 retry_task）。"
    return {
        "code": "playback_audio_failed",
        "title": "播放用的音频没做成",
        "detail": detail,
        "next_action": action,
        "retryable": True,
        "severity": "warning",
        "error": raw,
    }
