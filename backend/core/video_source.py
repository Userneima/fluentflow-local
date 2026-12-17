"""Resolve and download shared video links for FluentFlow."""

# yt-dlp is started with an empty stdin (``_run_process``): a child that
# inherits the terminal can sit waiting on it (an ffmpeg did, 2026-11-25; the
# same rule as ``ffmpeg_cmd``).

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import http.client
import logging
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.core import process_tree
from backend.core.title_display import display_title_for_user

logger = logging.getLogger(__name__)

SOURCE_INFO_FILE = "视频链接相关信息.md"
# A URL is printable ASCII. Share text glues Chinese straight onto the link
# ("https://v.douyin.com/XRII7O_AcDI/复制此链接"), and a pattern that only stopped
# at Chinese punctuation swallowed those words into the link.
_URL_CHARS = r"[\x21\x23-\x26\x28-\x3b\x3d\x3f-\x7e]"
URL_RE = re.compile(rf"https?://{_URL_CHARS}+", re.I)
# Share text from the apps sometimes carries the short link without a scheme.
_BARE_SHORT_LINK_RE = re.compile(
    rf"(?<![\w./@:-])((?:v\.douyin\.com|b23\.tv|bili2233\.cn|youtu\.be)/{_URL_CHARS}+)", re.I
)
MIUISTORE_ORIGIN = "https://sph.miuistore.com"
MIUISTORE_HOST_SUFFIXES = ("miuistore.com",)
# The resolver's result page has, since about 2026-10, been an empty shell that
# loads the real result from this API host with a script call. Only that call's
# URL is ever fetched from it; it carries the resolver's own encrypted video id.
MIUISTORE_API_HOST_SUFFIXES = ("convry.com",)
_MIUISTORE_INNER_RESULT = re.compile(r"""\$\.get\(\s*["'](https://[^"']+/dy-r\?[^"']+)["']""")
DOUYIN_PAGE_HOST_SUFFIXES = ("douyin.com", "iesdouyin.com")
BILIBILI_PAGE_HOST_SUFFIXES = ("bilibili.com", "b23.tv", "bili2233.cn")
DOUYIN_MEDIA_HOST_SUFFIXES = ("douyinvod.com", "amemv.com", "snssdk.com")
BILIBILI_MEDIA_HOST_SUFFIXES = ("bilivideo.com", "hdslb.com", "akamaized.net")
BILIBILI_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
PROXY_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")


@dataclass
class VideoSourceProgress:
    stage: str
    message: str
    percent: int | None = None
    loaded_bytes: int | None = None
    total_bytes: int | None = None
    # How fast and how long: without them a slow download and a stalled one
    # read the same (2026-11-21). None when the downloader did not say.
    speed_bps: int | None = None
    eta_seconds: int | None = None


@dataclass
class ResolvedVideo:
    provider: str
    source_url: str
    download_url: str
    video_id: str | None = None
    title: str | None = None
    thumbnail_url: str | None = None
    audio_url: str | None = None
    referer: str | None = None
    duration_seconds: float | None = None
    estimated_size_bytes: int | None = None
    resolution_trace: list[dict[str, str]] | None = None
    # The browser's cookie store could not be read during resolution; later
    # yt-dlp steps for this link go without cookies instead of failing again.
    cookies_unreadable: bool = False
    # Set on a video the fallback found after the main path failed: what the
    # user is told if the fallback's file will not download either.
    main_failure: str | None = None


@dataclass
class CookieUse:
    """What happened to the browser login across one link's yt-dlp steps."""

    sent: bool = False
    unreadable: bool = False
    # Connected without the system proxy, after the site refused the proxied
    # request; later steps of the same link connect the same way.
    direct: bool = False
    notes: list[dict[str, str]] = field(default_factory=list)


@dataclass
class SavedVideoSource:
    ok: bool
    provider: str
    source_url: str
    download_url: str
    video_id: str
    raw_title: str
    display_title: str
    title: str
    filename: str
    file_path: str
    metadata_path: str
    size_bytes: int
    downloaded_at: str
    media_type: str = "video"
    asset_strategy: dict[str, Any] | None = None
    duration_seconds: float | None = None
    estimated_size_bytes: int | None = None
    audio_url: str | None = None
    referer: str | None = None
    resolution_trace: list[dict[str, str]] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


ProgressCallback = Callable[[VideoSourceProgress], None]


class VideoSourceResolutionError(RuntimeError):
    """A resolver failure with a safe, provider-level diagnostic trail."""

    def __init__(self, message: str, resolution_trace: list[dict[str, str]]) -> None:
        super().__init__(message)
        self.resolution_trace = resolution_trace


class VideoSourceCancelled(RuntimeError):
    """Raised when a local caller cancels blocking source work."""


def _raise_if_cancelled(cancellation_event: threading.Event | None) -> None:
    if cancellation_event is not None and cancellation_event.is_set():
        raise VideoSourceCancelled("Video source operation cancelled")


def _cancellation_kwargs(
    cancellation_event: threading.Event | None,
) -> dict[str, threading.Event]:
    return {"cancellation_event": cancellation_event} if cancellation_event is not None else {}


def _run_process(
    args: list[str],
    *,
    timeout: float,
    cancellation_event: threading.Event | None = None,
    on_output_line: Callable[[str], None] | None = None,
    pid_file: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a child process, stopping it and its children on cancel or timeout.

    The child is started in its own session so that stopping it stops the whole
    process group: yt-dlp runs ffmpeg as a child of its own to merge or remux,
    and terminating yt-dlp alone left that ffmpeg writing into the download
    after the user had cancelled the task.

    ``pid_file`` records the child's pid while it runs, so a service that was
    killed mid-download can find and stop it on the next start (see
    ``clean_interrupted_downloads``).
    """
    _raise_if_cancelled(cancellation_event)
    if on_output_line is not None:
        return _run_process_streaming(
            args, timeout=timeout, cancellation_event=cancellation_event, on_output_line=on_output_line,
            pid_file=pid_file,
        )
    process = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    _record_pid(pid_file, process.pid)
    deadline = time.monotonic() + timeout
    while True:
        if cancellation_event is not None and cancellation_event.is_set():
            _stop_process_group(process)
            raise VideoSourceCancelled("Video source operation cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            stdout, stderr = _stop_process_group(process)
            raise subprocess.TimeoutExpired(args, timeout, output=stdout, stderr=stderr)
        try:
            stdout, stderr = process.communicate(timeout=min(0.2, remaining))
        except subprocess.TimeoutExpired:
            continue
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def _run_process_streaming(
    args: list[str],
    *,
    timeout: float,
    cancellation_event: threading.Event | None,
    on_output_line: Callable[[str], None],
    pid_file: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """``_run_process`` that hands each stdout line to ``on_output_line`` as it
    is written, so a download can report its progress while it runs."""
    process = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        start_new_session=True,
    )
    _record_pid(pid_file, process.pid)
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []

    def pump(stream, sink: list[str], callback: Callable[[str], None] | None) -> None:
        for line in iter(stream.readline, ""):
            sink.append(line)
            if callback is not None:
                try:
                    callback(line.rstrip("\r\n"))
                except Exception:  # noqa: BLE001 - a progress report must not stop the download
                    logger.debug("progress callback failed", exc_info=True)
        stream.close()

    readers = [
        threading.Thread(target=pump, args=(process.stdout, stdout_lines, on_output_line), daemon=True),
        threading.Thread(target=pump, args=(process.stderr, stderr_lines, None), daemon=True),
    ]
    for reader in readers:
        reader.start()

    def finish(wait: float) -> None:
        for reader in readers:
            reader.join(timeout=wait)

    deadline = time.monotonic() + timeout
    while True:
        if cancellation_event is not None and cancellation_event.is_set():
            _signal_process_group(process, signal.SIGTERM)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                _signal_process_group(process, _SIGKILL)
                process.wait()
            finish(1)
            raise VideoSourceCancelled("Video source operation cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _signal_process_group(process, signal.SIGTERM)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                _signal_process_group(process, _SIGKILL)
                process.wait()
            finish(1)
            raise subprocess.TimeoutExpired(
                args, timeout, output="".join(stdout_lines), stderr="".join(stderr_lines)
            )
        try:
            process.wait(timeout=min(0.2, remaining))
        except subprocess.TimeoutExpired:
            continue
        finish(5)
        return subprocess.CompletedProcess(args, process.returncode, "".join(stdout_lines), "".join(stderr_lines))


# Windows has no SIGKILL; there the signal is never sent (see
# ``_signal_process_group``), it only has to exist for the callers to name.
_SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def _record_pid(pid_file: Path | None, pid: int) -> None:
    if pid_file is None:
        return
    try:
        pid_file.write_text(str(pid), encoding="utf-8")
    except OSError:  # the download itself does not depend on the record
        logger.debug("could not record pid in %s", pid_file, exc_info=True)


def _signal_process_group(process: subprocess.Popen, sig: int) -> None:
    """Send ``sig`` to the child's whole group, or to the child alone if the
    group is already gone or this platform has no process groups."""
    if os.name == "nt":
        # No process groups and no signals to send them; stop the tree the
        # way Windows offers. There is no gentler first step to take.
        process_tree.kill_tree(process)
        return
    try:
        os.killpg(process.pid, sig)
    except (ProcessLookupError, PermissionError, AttributeError, OSError):
        try:
            if sig == _SIGKILL:
                process.kill()
            else:
                process.terminate()
        except OSError:
            pass


def _stop_process_group(process: subprocess.Popen) -> tuple[str, str]:
    """Terminate, then kill, the child and everything it started. Returns what
    the child had written so a timeout can still report it."""
    _signal_process_group(process, signal.SIGTERM)
    try:
        return process.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        _signal_process_group(process, _SIGKILL)
        return process.communicate()


# The scratch name a yt-dlp download is written under until it has finished.
PARTIAL_DOWNLOAD_SUFFIX = ".download"
# Inside a yt-dlp scratch folder: the pid of the yt-dlp process writing into it.
DOWNLOAD_PID_FILE = "yt-dlp.pid"
# A scratch entry younger than this may belong to a download still in progress
# in a service that is running beside this one; startup leaves it alone.
INTERRUPTED_DOWNLOAD_MIN_AGE_SECONDS = 300


def max_video_bytes() -> int | None:
    """The largest file a link may download, or ``None`` for no limit (the default).

    The link limit used to be the upload limit, 2GB, a hosted-era guard for a
    shared server. On the user's own machine it refused a three-hour lecture at
    720p and nothing else: what actually bounds a download here is free disk
    space, checked before downloading (``_check_limits_before_download``).
    ``VIDEO_SOURCE_MAX_BYTES`` still sets a limit for anyone who wants one.
    """
    try:
        parsed = int(os.environ.get("VIDEO_SOURCE_MAX_BYTES", ""))
        if parsed > 0:
            return parsed
    except ValueError:
        pass
    return None


# Room left on the disk after a link's video lands: the cut, the audio and the
# transcription all write beside it.
DISK_HEADROOM_BYTES = 2 * 1024 * 1024 * 1024


def _free_disk_bytes(where: Path) -> int | None:
    """Free space on the disk ``where`` is on (the nearest existing folder up)."""
    try:
        probe = Path(where)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def _refuse_if_disk_short(size_bytes: float, where: Path) -> None:
    """Refuse a download of ``size_bytes`` that would leave less than the
    headroom free on the disk it lands on."""
    free = _free_disk_bytes(where)
    if free is not None and size_bytes + DISK_HEADROOM_BYTES > free:
        raise RuntimeError(link_needs_more_disk_message(size_bytes, free))


def link_needs_more_disk_message(size_bytes: float, free_bytes: float) -> str:
    return (
        f"磁盘空间不够：这个视频约 {_megabytes(size_bytes)} MB，处理时还要留出剪辑和转录的空间，"
        f"这台电脑现在只剩 {_megabytes(free_bytes)} MB。清理出空间后再提交。"
    )


def _megabytes(size_bytes: float) -> str:
    return f"{size_bytes / 1024 / 1024:.0f}"


def link_too_large_message(size_bytes: float | None, limit_bytes: int, *, estimated: bool = False) -> str:
    """What the user reads when a link's video is over the size limit."""
    size_text = f"{'约 ' if estimated else ''}{_megabytes(size_bytes)} MB" if size_bytes else "超过上限"
    return (
        f"链接视频过大：这个视频{size_text}，链接下载的上限是 {_megabytes(limit_bytes)} MB。"
        "请先下载到本机，用「本机文件」处理。"
    )


def link_too_long_message(duration_seconds: float, limit_seconds: float) -> str:
    return (
        f"视频时长过长：约 {duration_seconds / 60:.1f} 分钟，当前限制为 {limit_seconds / 60:.1f} 分钟。"
        "请先下载到本机，用「本机文件」处理。"
    )


_TRAILING_URL_PUNCTUATION = ".,;:!?)]}>\"'"


def trim_url(value: str) -> str:
    return _short_link_id_only(value.strip().rstrip(_TRAILING_URL_PUNCTUATION + ")）]】“”‘’。，"))


# A short link's path is one id. Share text can glue the app's share code onto
# it with no space ("https://v.douyin.com/j0V--oroiqw/11/08:0pmD@h.bNZMw:/",
# 2026-10-18), and the resolver answered that whole string with HTTP 500.
_SINGLE_ID_SHORT_HOSTS = ("v.douyin.com", "b23.tv", "bili2233.cn", "youtu.be")


def _short_link_id_only(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if (parsed.hostname or "").lower() not in _SINGLE_ID_SHORT_HOSTS:
        return url
    segments = [segment for segment in parsed.path.split("/") if segment]
    if len(segments) <= 1:
        return url
    # The id keeps the slash it was shared with (Douyin's links end in one).
    return f"{parsed.scheme}://{parsed.netloc}/{segments[0]}/"


def extract_urls(input_text: str) -> list[str]:
    """Every link in the text, in the order it appears.

    Bare short links (``v.douyin.com/…``, ``b23.tv/…``) get ``https://``.
    """
    text = input_text or ""
    found: list[tuple[int, str]] = []
    for match in URL_RE.finditer(text):
        found.append((match.start(), trim_url(match.group(0))))
    for match in _BARE_SHORT_LINK_RE.finditer(text):
        found.append((match.start(1), "https://" + trim_url(match.group(1))))
    urls: list[str] = []
    for _, url in sorted(found):
        if url and url not in urls and urllib.parse.urlparse(url).hostname:
            urls.append(url)
    return urls


def is_supported_source_url(url: str) -> bool:
    return any(check(url) for check in (is_douyin_url, is_bilibili_url, is_youtube_url, is_probably_direct_video_url))


def link_of_task(job: dict[str, Any]) -> str | None:
    """The link a link task fetches its video from, or None for any other
    task: the full link kept as ``video_source_url``, else the first link in
    the share text older tasks kept. A retry fetches it again."""
    metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
    if job.get("source_type") != "video_link" and not metadata.get("video_source_url"):
        return None
    return str(metadata.get("video_source_url") or "").strip() or extract_first_url(
        str(metadata.get("video_source_input_preview") or "")
    )


def extract_first_url(input_text: str) -> str | None:
    """The link to fetch: the first one FluentFlow supports, else the first one.

    Share text can carry more than one link (a shop link before the video, two
    videos pasted together); only one is fetched, and ``extra_urls_ignored``
    says whether others were dropped.
    """
    urls = extract_urls(input_text)
    if not urls:
        return None
    return next((url for url in urls if is_supported_source_url(url)), urls[0])


# Query parameters that say how a link was shared, not which video it is. Two
# copies of one video shared twice differ only in these, so they are dropped
# before two submissions are compared.
_TRACKING_QUERY_PARAMS = frozenset({
    "spm_id_from", "vd_source", "from_spmid", "si", "feature", "bbid", "unique_k",
    "is_story_h5", "timestamp", "ts",
})
_TRACKING_QUERY_PREFIXES = ("utm_", "share_")
# On Bilibili only the part number and the video id name a different video;
# ``player.bilibili.com/player.html`` and the list pages carry the id in the
# query, so those are kept too. On Douyin the video is in the path, or in
# ``modal_id`` on a feed page.
_BILIBILI_KEPT_PARAMS = frozenset({"p", "bvid", "aid"})
_DOUYIN_KEPT_PARAMS = frozenset({"modal_id"})


def normalize_source_link(input_text: str) -> str | None:
    """The link a submission fetches, spelled so two shares of one video match.

    Takes the same link the download takes (``extract_first_url``), lower-cases
    the scheme and host, drops the fragment, a trailing slash and the sharing
    parameters (``utm_*``, ``share_*``, ``spm_id_from``, ``vd_source`` …). On
    Bilibili only ``?p=`` survives, because part 2 of a video is a different
    recording; on Douyin only ``modal_id``. Short links (``b23.tv``, ``v.douyin.com``) are compared as they
    are: resolving them costs a network request per submission.
    """
    url = extract_first_url(input_text or "")
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return None
    netloc = host if parsed.port is None else f"{host}:{parsed.port}"
    only_kept = (
        _BILIBILI_KEPT_PARAMS if is_bilibili_url(url)
        else _DOUYIN_KEPT_PARAMS if is_douyin_url(url)
        else None
    )
    kept: list[tuple[str, str]] = []
    for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower()
        if only_kept is not None:
            if lowered in only_kept:
                kept.append((lowered, value))
            continue
        if lowered in _TRACKING_QUERY_PARAMS or lowered.startswith(_TRACKING_QUERY_PREFIXES):
            continue
        kept.append((key, value))
    kept.sort()
    path = parsed.path.rstrip("/") or ""
    return urllib.parse.urlunparse(
        ((parsed.scheme or "https").lower(), netloc, path, "", urllib.parse.urlencode(kept), "")
    )


def extra_urls_ignored(input_text: str) -> bool:
    return len(extract_urls(input_text)) > 1


def parse_http_url(value: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("只支持 http/https 视频链接")
    return parsed


def _host_matches_suffixes(host: str, suffixes: tuple[str, ...]) -> bool:
    normalized = host.lower().rstrip(".")
    return any(normalized == suffix or normalized.endswith(f".{suffix}") for suffix in suffixes)


def trusted_media_host_suffixes(value: str) -> tuple[str, ...]:
    host = (urllib.parse.urlparse(value).hostname or "").lower().rstrip(".")
    if _host_matches_suffixes(host, DOUYIN_MEDIA_HOST_SUFFIXES):
        return DOUYIN_MEDIA_HOST_SUFFIXES
    if _host_matches_suffixes(host, BILIBILI_MEDIA_HOST_SUFFIXES):
        return BILIBILI_MEDIA_HOST_SUFFIXES
    return ()


def validate_public_http_url(
    value: str,
    *,
    allowed_host_suffixes: tuple[str, ...] = (),
    allow_proxy_fake_ip: bool = False,
    allow_any_port: bool = False,
) -> urllib.parse.ParseResult:
    parsed = parse_http_url(value)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or parsed.username or parsed.password:
        raise ValueError("视频链接必须是无账号信息的公网地址")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("视频链接端口无效") from exc
    if port not in {None, 80, 443} and not allow_any_port:
        raise ValueError(f"视频链接只允许使用公网 HTTP/HTTPS 端口（{host}:{port}）")
    if allowed_host_suffixes and not _host_matches_suffixes(host, allowed_host_suffixes):
        raise ValueError(f"视频下载地址不属于允许的公网媒体域名（{host}）")

    try:
        addresses = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addresses = {
                ipaddress.ip_address(item[4][0])
                for item in socket.getaddrinfo(host, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
            }
        except (OSError, ValueError) as exc:
            raise ValueError("视频链接无法解析为可访问的公网地址") from exc
    proxy_fake_ip_allowed = bool(allowed_host_suffixes) or allow_proxy_fake_ip
    if not addresses or any(
        (not address.is_global or address.is_multicast)
        and not (proxy_fake_ip_allowed and address in PROXY_FAKE_IP_NETWORK)
        for address in addresses
    ):
        raise ValueError("视频链接必须解析到公网地址，不能访问本机、内网或云元数据服务")
    return parsed


class PublicHTTPRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects that leave the public network or an optional host allowlist.

    ``any_public_host`` lets a redirect go to any public host while still
    refusing private addresses, other ports and other schemes. It is for a
    download that started on a trusted media host: Douyin's CDN hands some
    files to a partner CDN (seen 2026-10-08: a 302 from a douyinvod.com host to
    ``*.v1d.pkoplink.com``), and refusing that host failed about a third of
    Douyin downloads. Such a download may also be on another port: seven
    Douyin links failed on 2026-12-08 and 12-09 with "只允许使用公网 HTTP/HTTPS
    端口". The address check still refuses this machine, the local network and
    cloud metadata whatever the port.
    """

    def __init__(self, allowed_host_suffixes: tuple[str, ...] = (), *, any_public_host: bool = False) -> None:
        super().__init__()
        self.allowed_host_suffixes = allowed_host_suffixes
        self.any_public_host = any_public_host

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.any_public_host:
            validate_public_http_url(newurl, allow_proxy_fake_ip=True, allow_any_port=True)
        else:
            validate_public_http_url(newurl, allowed_host_suffixes=self.allowed_host_suffixes)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_public_http_url(
    request_or_url: urllib.request.Request | str,
    *,
    timeout: float,
    allowed_host_suffixes: tuple[str, ...] = (),
    redirect_to_any_public_host: bool = False,
):
    url = request_or_url.full_url if isinstance(request_or_url, urllib.request.Request) else request_or_url
    # A Douyin media host (the only caller with redirect_to_any_public_host)
    # may answer on another port too; see PublicHTTPRedirectHandler.
    validate_public_http_url(url, allowed_host_suffixes=allowed_host_suffixes, allow_any_port=redirect_to_any_public_host)
    opener = urllib.request.build_opener(
        PublicHTTPRedirectHandler(allowed_host_suffixes, any_public_host=redirect_to_any_public_host)
    )
    for attempt in range(1, _CONNECTION_ATTEMPTS + 1):
        try:
            return opener.open(request_or_url, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - re-raised unless it is a dropped connection
            if attempt == _CONNECTION_ATTEMPTS or not _connection_dropped(exc):
                raise
            logger.info("connection to %s dropped (%s); trying again", _url_host(url), exc)
            time.sleep(_CONNECTION_RETRY_SECONDS * attempt)
    raise AssertionError("unreachable")


# A connection the network dropped halfway (seen 2026-10-18 on a Windows machine
# behind a proxy: "[SSL: UNEXPECTED_EOF_WHILE_READING]" on a Douyin link that
# resolved three times out of three right after) is tried again. An answer from
# the server, even an error, is not: asking again gets the same answer.
_CONNECTION_ATTEMPTS = 3
_CONNECTION_RETRY_SECONDS = 1.0


def _connection_dropped(error: BaseException) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return False
    reason = getattr(error, "reason", error)
    return isinstance(reason, (ssl.SSLError, ConnectionError, http.client.RemoteDisconnected,
                               http.client.IncompleteRead))


# Douyin's video file itself could not be reached, after the parsing steps had
# all succeeded. Measured 2026-10-31: a VPN in global mode routed the
# *.douyinvod.com download abroad, where the TLS handshake timed out or the
# connection was dropped every time, while the same machine on smart routing
# downloaded it in seconds. The diagnosis (``local_error_diagnostics`` and the
# page's ``format.js``) recognises this phrase and suggests direct routing.
DOUYIN_MEDIA_UNREACHABLE = "抖音视频文件下载连不上"


def _media_host_unreachable(error: BaseException) -> bool:
    """A failure to reach or keep the media host: TLS, a dropped connection, a
    timeout, a name or route that did not resolve. Not an answer from the server,
    not a cancellation, not a size or disk refusal of our own."""
    if isinstance(error, urllib.error.HTTPError):
        return False
    if isinstance(error, urllib.error.URLError):
        return True
    return isinstance(error, (ssl.SSLError, ConnectionError, TimeoutError, socket.timeout,
                              http.client.RemoteDisconnected, http.client.IncompleteRead))


def sanitize_filename_part(value: str) -> str:
    normalized = re.sub(r"[\\/:*?\"<>|#%&{}$!'@+`=]", " ", value or "")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized[:72]


def stable_id(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]


def video_id_from_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        video_id = (query.get("video_id") or [None])[0]
        if video_id:
            return video_id
        tokens = [token for token in parsed.path.split("/") if token]
        if tokens and re.match(r"^[a-zA-Z0-9_-]{6,}$", tokens[-1]):
            return tokens[-1][:40]
    except Exception:
        pass
    return stable_id(url)


def display_title_for_source_input(input_text: str, fallback: str = "") -> str:
    source_url = extract_first_url(input_text or "")
    if not source_url:
        return display_title_for_user(fallback or input_text, fallback or input_text)
    try:
        parsed = urllib.parse.urlparse(source_url)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        video_id = video_id_from_url(source_url)
        if is_bilibili_url(source_url):
            return f"Bilibili 视频 {video_id}" if video_id else "Bilibili 视频"
        if is_douyin_url(source_url):
            return "抖音视频链接"
        if "youtube.com" in host or host == "youtu.be":
            return "YouTube 视频"
        if host:
            return f"{host} 视频链接"
    except Exception:
        pass
    return display_title_for_user(fallback or input_text, fallback or input_text) or "视频链接"


_HASHTAG_TAIL_RE = re.compile(r"(?:\s*#[^\s#]+)+\s*$")
_HASHTAG_RE = re.compile(r"#([^\s#]+)")


def strip_hashtags(title: str | None) -> str | None:
    """Drop the trailing ``#话题`` run Douyin appends to a caption.

    Hashtags inside the sentence keep their word and lose the ``#``. A caption
    made only of hashtags keeps the words, which is better than no title.
    """
    if not title:
        return title
    stripped = _HASHTAG_TAIL_RE.sub("", title).strip()
    if not stripped:
        stripped = title
    return re.sub(r"\s+", " ", _HASHTAG_RE.sub(r"\1", stripped)).strip()


def resolve_filename(video: ResolvedVideo, requested_title: str | None = None, extension: str = ".mp4") -> tuple[str, str, str, str]:
    video_id = sanitize_filename_part(video.video_id or video_id_from_url(video.source_url)) or stable_id(video.source_url)
    source_title = video.title
    if source_title and (video.provider == "miuistore" or is_douyin_url(video.source_url)):
        source_title = strip_hashtags(source_title)
    raw_title = sanitize_filename_part(requested_title or source_title or f"视频-{video_id}") or f"视频-{video_id}"
    display_title = display_title_for_user(raw_title, raw_title) or raw_title
    filename_title = sanitize_filename_part(display_title) or raw_title
    safe_extension = extension if extension.startswith(".") else f".{extension}"
    return video_id, raw_title, display_title, f"{video_id}-{filename_title}{safe_extension}"


def decode_html(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value or "")).strip()


def strip_tags(value: str) -> str:
    return decode_html(re.sub(r"<[^>]*>", " ", value or ""))


def parse_miuistore_field(page_html: str, label: str) -> str | None:
    pattern = re.compile(
        rf"{re.escape(label)}：\s*</div>\s*<div[^>]*class=['\"][^'\"]*\bcol-value\b[^'\"]*['\"][^>]*>([\s\S]*?)</div>",
        re.I,
    )
    match = pattern.search(page_html or "")
    return strip_tags(match.group(1)) if match else None


def parse_miuistore_links(page_html: str) -> list[str]:
    links = []
    for match in re.finditer(r'href="([^"]+)"', page_html or "", re.I):
        href = decode_html(match.group(1))
        if href.startswith(("http://", "https://")):
            links.append(href)
    return links


def choose_miuistore_video_url(links: list[str]) -> str | None:
    for href in links:
        try:
            parsed = parse_http_url(href)
            host = (parsed.hostname or "").lower().rstrip(".")
        except ValueError:
            continue
        if _host_matches_suffixes(host, DOUYIN_MEDIA_HOST_SUFFIXES) and (
            "mime_type=video_mp4" in href or "douyinvod.com" in host or "/aweme/v1/play/" in parsed.path
        ):
            return href
    return None


def _url_host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower().rstrip(".")
    except Exception:
        return ""


def is_bilibili_url(url: str) -> bool:
    return _host_matches_suffixes(_url_host(url), BILIBILI_PAGE_HOST_SUFFIXES)


def is_douyin_url(url: str) -> bool:
    return _host_matches_suffixes(_url_host(url), DOUYIN_PAGE_HOST_SUFFIXES)


_DOUYIN_SHARE_PATH = re.compile(r"^/share/(video|note|slides)/(\d+)")


def normalize_douyin_url(url: str) -> str:
    """``iesdouyin.com/share/video/<id>`` is the same video as
    ``douyin.com/video/<id>``; only the latter is understood by yt-dlp."""
    parsed = urllib.parse.urlparse(url)
    if _host_matches_suffixes(_url_host(url), ("iesdouyin.com",)):
        match = _DOUYIN_SHARE_PATH.match(parsed.path or "")
        if match:
            return f"https://www.douyin.com/{match.group(1)}/{match.group(2)}"
    return url


def is_douyin_image_post_url(url: str) -> bool:
    """A Douyin image post (图文): pictures and music, nothing to transcribe."""
    if not is_douyin_url(url):
        return False
    path = urllib.parse.urlparse(url).path or ""
    return bool(re.search(r"/(note|slides)/", path))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - stop at the first answer
        return None


def douyin_short_link_target(url: str, *, timeout: float = 5.0) -> str | None:
    """Where a ``v.douyin.com`` short link points, read from its redirect
    without following it; None for any other link or when it cannot tell."""
    if _url_host(url) != "v.douyin.com":
        return None
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": BILIBILI_USER_AGENT})
    try:
        # Inside the try: a name that does not resolve now (the network is
        # down) is "cannot tell", and the link is submitted as usual.
        validate_public_http_url(url, allowed_host_suffixes=("douyin.com",))
        urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout).close()
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") if exc.headers else None
        return urllib.parse.urljoin(url, location) if location else None
    except Exception:  # noqa: BLE001 - unknown: the download step finds out
        return None
    return None


def is_douyin_image_post(input_text: str) -> bool:
    """Whether the link in ``input_text`` is a Douyin image post (图文),
    asked at submission so the user hears it at once rather than after a
    queue and a resolver call (owner, 2026-11-06). A short link is looked up
    once (a few seconds at most); when that fails, the download step still
    refuses an image post as before."""
    url = extract_first_url(input_text or "")
    if not url or not is_douyin_url(url):
        return False
    if is_douyin_image_post_url(normalize_douyin_url(url)):
        return True
    target = douyin_short_link_target(url)
    return bool(target) and is_douyin_image_post_url(target)


def is_youtube_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        return host == "youtu.be" or host.endswith("youtube.com")
    except Exception:
        return False


def fetch_text(
    url: str,
    timeout: float = 45,
    *,
    allowed_host_suffixes: tuple[str, ...] = (),
) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "user-agent": "Mozilla/5.0 FluentFlow/1.0",
            "accept": "text/html,application/json,*/*",
        },
    )
    with open_public_http_url(
        request,
        timeout=timeout,
        allowed_host_suffixes=allowed_host_suffixes,
    ) as response:
        return response.read().decode("utf-8", errors="replace")


def is_probably_direct_video_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        return (
            parsed.path.lower().endswith(".mp4")
            or (query.get("mime_type") or [None])[0] == "video_mp4"
            or "douyinvod.com" in (parsed.hostname or "")
        )
    except Exception:
        return False


def _direct_link_title(url: str) -> str | None:
    """A direct link's own file name is the best title it has."""
    try:
        name = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path or "")).stem
    except Exception:
        return None
    return name.strip() or None


def resolve_direct_video(url: str) -> ResolvedVideo | None:
    if not is_probably_direct_video_url(url):
        return None
    return ResolvedVideo(
        provider="direct",
        source_url=url,
        download_url=url,
        video_id=video_id_from_url(url),
        title=_direct_link_title(url) if urllib.parse.urlparse(url).path.lower().endswith(".mp4") else None,
    )


# A browser name alone makes yt-dlp read that browser's most recently used
# profile, which is often not the one logged in to the site: measured 2026-09-23
# on a Chrome with four profiles, the default pick held no Douyin cookies and
# every Douyin link failed "fresh cookies are needed", while naming either of
# the two profiles that had visited Douyin resolved the same link at once.
_SITE_COOKIE_DOMAINS = (
    (("douyin.com", "iesdouyin.com"), "douyin.com"),
    (("bilibili.com", "b23.tv", "bili2233.cn"), "bilibili.com"),
    (("youtube.com", "youtu.be"), "youtube.com"),
)
_PROFILE_CHOICE_TTL_SECONDS = 600.0
_profile_choice_cache: dict[tuple[str, str], tuple[float, str]] = {}


def _cookie_domain_for_url(url: str) -> str | None:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    for hosts, domain in _SITE_COOKIE_DOMAINS:
        if any(host == h or host.endswith("." + h) for h in hosts):
            return domain
    return None


def browser_cookie_spec(browser: str | None, url: str) -> str | None:
    """The ``--cookies-from-browser`` value to use for ``url``.

    For a browser with profiles, named without one, picks the profile holding
    the most cookies for the link's site. Anything already naming a profile, a
    browser without profiles, or a lookup that fails is passed through as given.
    """
    value = (browser or "").strip()
    if not value or ":" in value:
        return value or None
    domain = _cookie_domain_for_url(url)
    if not domain:
        return value
    key = (value.lower(), domain)
    cached = _profile_choice_cache.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _PROFILE_CHOICE_TTL_SECONDS:
        return cached[1]
    choice = value
    try:
        from yt_dlp.cookies import (
            CHROMIUM_BASED_BROWSERS,
            _get_chromium_based_browser_settings,
            extract_cookies_from_browser,
        )

        if value.lower() in CHROMIUM_BASED_BROWSERS:
            settings = _get_chromium_based_browser_settings(value.lower())
            root = Path(settings["browser_dir"])
            profiles = sorted(
                p.name for p in root.iterdir()
                if p.is_dir() and (p.name == "Default" or p.name.startswith("Profile "))
            ) if root.is_dir() else []
            best, best_count = None, 0
            for profile in profiles:
                try:
                    jar = extract_cookies_from_browser(value.lower(), profile)
                except Exception:  # noqa: BLE001 - one unreadable profile must not stop the rest
                    continue
                count = sum(1 for c in jar if domain in (getattr(c, "domain", "") or ""))
                if count > best_count:
                    best, best_count = profile, count
            if best:
                choice = f"{value}:{best}"
    except Exception:  # noqa: BLE001 - fall back to yt-dlp's own pick
        logger.debug("browser profile lookup failed for %s", value, exc_info=True)
    _profile_choice_cache[key] = (now, choice)
    return choice


# Bilibili and YouTube list every quality up to 4K; transcription needs the
# sound and a picture good enough for keyframes. 720p is that, and keeps a long
# talk's download small and quick (measured 2026-10-08: a YouTube link that was
# 600MB at its best quality came down as 720p with audio in 4s).
CAPPED_FORMAT = "bv*[height<=720]+ba/b[height<=720]/b"
DOUYIN_FORMAT = "best[ext=mp4]/best"


def yt_dlp_format_for(url: str) -> str:
    return CAPPED_FORMAT if (is_bilibili_url(url) or is_youtube_url(url)) else DOUYIN_FORMAT


def _site_args(url: str, *, with_login: bool = False) -> list[str]:
    """Per-site arguments every yt-dlp call for ``url`` needs."""
    if is_youtube_url(url):
        # yt-dlp skips Android entirely for authenticated requests. Let it pick a compatible client.
        return [] if with_login else ["--extractor-args", "youtube:player_client=android"]
    if is_bilibili_url(url):
        # Without these Bilibili answers HTTP 412.
        return [
            "--add-header",
            "Referer:https://www.bilibili.com/",
            "--add-header",
            "Origin:https://www.bilibili.com",
            "--add-header",
            f"User-Agent:{BILIBILI_USER_AGENT}",
        ]
    return []


# How long a yt-dlp step waits for the daily upgrade to finish replacing it.
YT_DLP_UPGRADE_WAIT_SECONDS = 20


def _yt_dlp_mid_upgrade(output: str) -> bool:
    return "No module named yt_dlp" in output or "No module named 'yt_dlp'" in output


def _wait_for_upgrade(cancellation_event: threading.Event | None) -> None:
    deadline = time.monotonic() + YT_DLP_UPGRADE_WAIT_SECONDS
    while time.monotonic() < deadline:
        _raise_if_cancelled(cancellation_event)
        time.sleep(0.5)


def _run_yt_dlp_step(
    build_args: Callable[[list[str]], list[str]],
    *,
    url: str,
    cookies_from_browser: str | None,
    cookie_use: CookieUse | None,
    timeout: float,
    cancellation_event: threading.Event | None = None,
    on_output_line: Callable[[str], None] | None = None,
    before_retry: Callable[[], None] | None = None,
    pid_file: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one yt-dlp step with the browser login, and again without it when
    the browser's cookie store cannot be read.

    An unreadable store makes yt-dlp exit before it touches the site (macOS 27
    stopped letting other programs read Chrome's data), so every link on every
    platform failed while the same link worked without a login. The retry is
    noted in ``cookie_use`` and later steps skip the login altogether.

    Likewise a site in China that refuses a request sent through the system
    proxy is asked once more directly, and later steps connect directly too.
    """
    use = cookie_use if cookie_use is not None else CookieUse()
    cookie_args = [] if use.unreadable else _yt_dlp_cookies_args(cookies_from_browser, url)
    use.sent = bool(cookie_args)
    extra: dict[str, Any] = {"on_output_line": on_output_line} if on_output_line is not None else {}
    if pid_file is not None:
        extra["pid_file"] = pid_file

    def build(cookies: list[str]) -> list[str]:
        return _without_proxy(build_args(cookies)) if use.direct else build_args(cookies)

    result = _run_process(build(cookie_args), timeout=timeout, cancellation_event=cancellation_event, **extra)
    if result.returncode != 0 and _yt_dlp_mid_upgrade(f"{result.stderr or ''} {result.stdout or ''}"):
        # The daily upgrade replaces yt-dlp's files while it runs; a step that
        # starts in those seconds finds no module. Wait for it once rather than
        # telling the user yt-dlp is not installed.
        _wait_for_upgrade(cancellation_event)
        if before_retry is not None:
            before_retry()
        result = _run_process(build(cookie_args), timeout=timeout, cancellation_event=cancellation_event, **extra)
    if (
        cookie_args
        and result.returncode != 0
        and _cookie_store_unreadable(f"{result.stderr or ''} {result.stdout or ''}")
    ):
        logger.warning(
            "browser cookies for %s could not be read; retrying without them: %s",
            url, _failure_detail(result.stderr or result.stdout or ""),
        )
        if not use.unreadable:
            use.notes.append({
                "provider": "browser-cookies",
                "status": "unreadable",
                "reason": "cookie_store_unreadable",
                "detail": "读不到浏览器登录态，已改为不带登录重试",
            })
        use.unreadable = True
        use.sent = False
        if before_retry is not None:
            before_retry()
        cookie_args = []
        result = _run_process(build([]), timeout=timeout, cancellation_event=cancellation_event, **extra)
    if (
        not use.direct
        and result.returncode != 0
        and _refused_through_proxy(f"{result.stderr or ''} {result.stdout or ''}", url)
    ):
        # Found on a Windows machine whose VPN client is the system proxy:
        # Bilibili answered HTTP 412 to every proxied request and worked at once
        # without the proxy. A site in China refusing a request that went out
        # through a proxy is asked again directly, once.
        logger.warning("%s refused the proxied request; retrying without the proxy", url)
        use.direct = True
        use.notes.append({
            "provider": "system-proxy",
            "status": "bypassed",
            "reason": "refused_through_proxy",
            "detail": "经代理访问被网站拒绝（HTTP 412），已改为不走代理直连",
        })
        if before_retry is not None:
            before_retry()
        result = _run_process(build(cookie_args), timeout=timeout, cancellation_event=cancellation_event, **extra)
    return result


def _system_proxy_configured() -> bool:
    """Whether requests go out through a proxy: the environment, or on Windows
    the system setting (urllib reads the registry there)."""
    import urllib.request

    proxies = urllib.request.getproxies()
    return bool(proxies.get("https") or proxies.get("http") or proxies.get("all"))


def _refused_through_proxy(output: str, url: str) -> bool:
    return (
        (is_bilibili_url(url) or is_douyin_url(url))
        and "HTTP Error 412" in output
        and _system_proxy_configured()
    )


def _without_proxy(argv: list[str]) -> list[str]:
    """``argv`` with yt-dlp told to connect directly (``--proxy ""``)."""
    if len(argv) >= 3 and argv[1:3] == ["-m", "yt_dlp"]:
        return [*argv[:3], "--proxy", "", *argv[3:]]
    return [argv[0], "--proxy", "", *argv[1:]]


def run_yt_dlp(
    url: str,
    cookies_from_browser: str | None = None,
    *,
    cancellation_event: threading.Event | None = None,
    cookie_use: CookieUse | None = None,
) -> dict[str, Any]:
    def build(cookie_args: list[str]) -> list[str]:
        args = [sys.executable, "-m", "yt_dlp", "--dump-single-json", "--skip-download", "--no-playlist"]
        if is_bilibili_url(url) or is_youtube_url(url):
            # The same format the download will pick, so the size estimate
            # is the size of the file we are about to fetch.
            args.extend(["-f", CAPPED_FORMAT])
        return [*args, *cookie_args, *_site_args(url, with_login=bool(cookie_args)), url]

    result = _run_yt_dlp_step(
        build,
        url=url,
        cookies_from_browser=cookies_from_browser,
        cookie_use=cookie_use,
        timeout=90,
        cancellation_event=cancellation_event,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "").strip() or f"yt-dlp 退出码 {result.returncode}")
    return json.loads(result.stdout)


def choose_yt_dlp_media(info: dict[str, Any]) -> tuple[str | None, str | None]:
    direct_url = info.get("url")
    if direct_url and (info.get("ext") == "mp4" or "mime_type=video_mp4" in direct_url or ".mp4" in direct_url):
        return str(direct_url), None

    combined: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    audios: list[dict[str, Any]] = []
    for item in info.get("formats") or []:
        if not item.get("url"):
            continue
        has_video = item.get("vcodec") not in {None, "none"}
        has_audio = item.get("acodec") not in {None, "none"}
        if has_video and has_audio:
            combined.append(item)
        elif has_video:
            videos.append(item)
        elif has_audio:
            audios.append(item)

    def video_score(item: dict[str, Any]) -> tuple[int, int, int]:
        return (
            1 if item.get("ext") == "mp4" else 0,
            int(item.get("height") or 0),
            int(item.get("filesize") or item.get("filesize_approx") or 0),
        )

    def audio_score(item: dict[str, Any]) -> tuple[int, int]:
        return (
            int(item.get("abr") or item.get("tbr") or 0),
            int(item.get("filesize") or item.get("filesize_approx") or 0),
        )

    if combined:
        combined.sort(key=video_score, reverse=True)
        return str(combined[0]["url"]), None
    if videos and audios:
        videos.sort(key=video_score, reverse=True)
        audios.sort(key=audio_score, reverse=True)
        return str(videos[0]["url"]), str(audios[0]["url"])
    if audios:
        audios.sort(key=audio_score, reverse=True)
        return str(audios[0]["url"]), None
    if videos:
        videos.sort(key=video_score, reverse=True)
        return str(videos[0]["url"]), None
    return None, None


def _number_or_none(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def estimate_yt_dlp_size_bytes(info: dict[str, Any]) -> int | None:
    """The size of the format yt-dlp selected, when it says.

    Only the selected format counts: the largest of all listed formats is a 4K
    stream nobody downloads, and refusing a link on that number would refuse
    links that fit.
    """
    direct = _number_or_none(info.get("filesize") or info.get("filesize_approx"))
    if direct:
        return int(direct)
    requested = info.get("requested_formats") or []
    sizes = [
        _number_or_none(item.get("filesize") or item.get("filesize_approx"))
        for item in requested
        if isinstance(item, dict)
    ]
    if requested and all(sizes):
        return int(sum(size for size in sizes if size))
    return None


def _resolver_failure_reason(error: Exception) -> str:
    reason = video_source_failure_reason(error)
    return reason if reason != "unknown" else "unavailable"


# Douyin answers "fresh cookies are needed" to a share link intermittently, with
# no pattern and no change on our side: measured 2026-09-03 on one link, the same
# call alternated between a full JSON answer and that refusal within seconds.
# Retried only for that reason, and only when a browser login was actually
# sent: without one the refusal is what Douyin always says (measured
# 2026-10-08, four of four attempts), so retrying only delayed the third-party
# fallback by a fixed dozen seconds.
_TRANSIENT_RESOLVER_REASONS = frozenset({"fresh_cookies_required"})
_RESOLVER_RETRIES = 3
# Escalating, because the refusal looks like throttling: measured on one link,
# two attempts 2s apart still lost one run in three, while backing off further
# recovered it.
_RESOLVER_RETRY_SLEEP_SECONDS = 2.0


def _failure_detail(error: Exception | str, limit: int = 400) -> str:
    """The tail of what the tool said, for the trace and the log. The reason code
    says which category a failure fell into; this says what actually happened."""
    text = " ".join(str(error or "").split())
    return text[-limit:] if len(text) > limit else text


def _pause_before_retry(attempt: int, cancellation_event: threading.Event | None) -> None:
    _raise_if_cancelled(cancellation_event)
    pause = _RESOLVER_RETRY_SLEEP_SECONDS * attempt
    if cancellation_event is not None:
        if cancellation_event.wait(pause):
            _raise_if_cancelled(cancellation_event)
    else:
        time.sleep(pause)


def _should_retry(reason: str | None, cookie_use: CookieUse) -> bool:
    return reason in _TRANSIENT_RESOLVER_REASONS and cookie_use.sent


def _resolve_with_yt_dlp_attempt(
    url: str,
    cookies_from_browser: str | None = None,
    *,
    cancellation_event: threading.Event | None = None,
    cookie_use: CookieUse | None = None,
) -> tuple[ResolvedVideo | None, str | None, str | None]:
    """Resolve through yt-dlp, retrying only the one transient refusal.

    Returns the video, or the failure's reason code and the tail of yt-dlp's
    own message. The reason is what the product branches on; the detail is
    what makes a failed link diagnosable afterwards.
    """
    use = cookie_use if cookie_use is not None else CookieUse()
    resolved, reason, detail = _resolve_with_yt_dlp_once(
        url, cookies_from_browser, cancellation_event=cancellation_event, cookie_use=use
    )
    attempts = 0
    while resolved is None and _should_retry(reason, use) and attempts < _RESOLVER_RETRIES:
        attempts += 1
        _pause_before_retry(attempts, cancellation_event)
        resolved, reason, detail = _resolve_with_yt_dlp_once(
            url, cookies_from_browser, cancellation_event=cancellation_event, cookie_use=use
        )
    return resolved, reason, detail


def _resolve_with_yt_dlp_once(
    url: str,
    cookies_from_browser: str | None = None,
    *,
    cancellation_event: threading.Event | None = None,
    cookie_use: CookieUse | None = None,
) -> tuple[ResolvedVideo | None, str | None, str | None]:
    try:
        kwargs: dict[str, Any] = dict(_cancellation_kwargs(cancellation_event))
        if cookie_use is not None:
            kwargs["cookie_use"] = cookie_use
        info = run_yt_dlp(url, cookies_from_browser, **kwargs)
        download_url, audio_url = choose_yt_dlp_media(info)
        if not download_url:
            return None, "no_downloadable_media", None
        return ResolvedVideo(
            provider="yt-dlp",
            source_url=info.get("webpage_url") or info.get("original_url") or url,
            download_url=download_url,
            video_id=info.get("id"),
            title=info.get("title"),
            thumbnail_url=info.get("thumbnail"),
            audio_url=audio_url,
            referer="https://www.bilibili.com/" if is_bilibili_url(info.get("webpage_url") or url) else None,
            duration_seconds=_number_or_none(info.get("duration")),
            estimated_size_bytes=estimate_yt_dlp_size_bytes(info),
            cookies_unreadable=bool(cookie_use and cookie_use.unreadable),
        ), None, None
    except VideoSourceCancelled:
        raise
    except Exception as exc:
        reason = _resolver_failure_reason(exc)
        detail = _failure_detail(exc)
        logger.warning("yt-dlp could not resolve %s (%s): %s", url, reason, detail or "no output")
        return None, reason, detail or None


def _miuistore_no_video_reason(page_html: str) -> str:
    """Why a resolver page gave no video, read from the page (measured
    2026-12-11 on the 18 records that failed with "可能是图文"):

    - the page names the post (视频ID) and every link on it is a Douyin
      picture, more than a cover: an image post, also when the link was
      written as ``/video/<id>`` (one of one; a video's page links
      douyinvod/amemv addresses and states a 分辨率);
    - the page says ``no data`` (请重新刷新页面获取): the resolver came back
      empty this time; the same links resolved on the next call (17 of 17);
    - anything else: no video for a reason the page does not say.
    """
    text = page_html or ""
    hosts = [_url_host(link) for link in parse_miuistore_links(text)]
    if (
        parse_miuistore_field(text, "视频ID")
        and len(hosts) > 1
        and all(_host_matches_suffixes(host, ("douyinpic.com",)) for host in hosts)
    ):
        return "image_post"
    if "no data" in text.lower():
        return "resolver_no_data"
    return "no_downloadable_media"


def _resolve_with_miuistore_attempt(
    input_text: str,
    *,
    cancellation_event: threading.Event | None = None,
) -> tuple[ResolvedVideo | None, str | None]:
    try:
        _raise_if_cancelled(cancellation_event)
        source_url = extract_first_url(input_text)
        if not source_url or not is_douyin_url(source_url):
            return None, "unsupported_source"
        check_url = f"{MIUISTORE_ORIGIN}/sph/public/dy-check?{urllib.parse.urlencode({'data': source_url})}"
        checked = json.loads(fetch_text(check_url, allowed_host_suffixes=MIUISTORE_HOST_SUFFIXES))
        _raise_if_cancelled(cancellation_event)
        if checked.get("error") != 0 or not checked.get("url"):
            return None, "unavailable"
        # Follow the path the service handed back instead of rebuilding one.
        # It used to answer with a `dy-r` page and now answers `dy-d`; the
        # hardcoded name turned that rename into HTTP 400, reported as a plain
        # "cannot resolve" (2026-09-03). Whatever it names the next one, this
        # follows it.
        result_url = urllib.parse.urljoin(MIUISTORE_ORIGIN, str(checked["url"]))
        if not urllib.parse.urlparse(result_url).query:
            return None, "invalid_response"
        page_html = fetch_text(result_url, allowed_host_suffixes=MIUISTORE_HOST_SUFFIXES)
        _raise_if_cancelled(cancellation_event)
        links = parse_miuistore_links(page_html)
        if not choose_miuistore_video_url(links):
            # The page can be a shell that fetches its result with a script
            # call; the fallback answered "no downloadable media" for every
            # link once the resolver moved to that (seen 2026-10-08).
            inner = _MIUISTORE_INNER_RESULT.search(page_html or "")
            if inner:
                page_html = fetch_text(
                    html.unescape(inner.group(1)),
                    allowed_host_suffixes=MIUISTORE_HOST_SUFFIXES + MIUISTORE_API_HOST_SUFFIXES,
                )
                _raise_if_cancelled(cancellation_event)
                links = parse_miuistore_links(page_html)
        download_url = choose_miuistore_video_url(links)
        if not download_url:
            return None, _miuistore_no_video_reason(page_html)
        return ResolvedVideo(
            provider="miuistore",
            source_url=source_url,
            download_url=download_url,
            video_id=parse_miuistore_field(page_html, "视频ID"),
            title=parse_miuistore_field(page_html, "视频标题"),
            thumbnail_url=next((href for href in links if "douyinpic.com" in href), None),
        ), None
    except VideoSourceCancelled:
        raise
    except Exception as exc:
        reason = _resolver_failure_reason(exc)
        logger.warning("miuistore could not resolve the link (%s): %s", reason, _failure_detail(exc))
        return None, reason


def _cookie_store_unreadable(detail: str | None) -> bool:
    """yt-dlp could not open the browser's cookie store at all, as opposed to
    reading it and being refused by the site."""
    text = (detail or "").lower()
    if "find-generic-password failed" in text or "cannot decrypt v10 cookies: no key found" in text:
        return True
    if "cookie" not in text:
        return False
    return any(marker in text for marker in (
        "could not find", "could not copy", "cookies database", "cookie database",
        "operation not permitted", "permission denied", "failed to decrypt", "keyring",
    ))


DOUYIN_IMAGE_POST_MESSAGE = "这是抖音的图文帖，没有视频（图文作品没有可转写的音视频）。请换一个视频链接。"
DOUYIN_NO_MEDIA_MESSAGE = (
    "抖音没有给出可下载的视频：可能是图文作品（图文作品没有可转写的音视频）、视频已删除或设为私密。"
    "请在抖音里打开确认；能播放的话，把视频下载到本机后用「本机文件」处理。"
)
DOUYIN_RESOLVER_EMPTY_MESSAGE = (
    "抖音解析服务这次没有返回结果（连试三次都是空的），和视频本身无关。请稍后点「重试」。"
)
# A paid Douyin video comes down as an encrypted file: the container reads,
# no frame or sound decodes (2026-10-28, 归芯; the resolver's page says
# nothing of it beforehand, checked 2026-11-06).
DOUYIN_PAID_MESSAGE = (
    "这像是抖音的付费视频，下载不了：抖音给的文件是加密的，画面和声音都解不开。"
    "能在抖音里正常播放的话，录屏后用「本机文件」处理；在抖音里看它不是付费视频的话，重新提交一次试试（下载坏了也会这样）。"
)
GENERIC_UNRESOLVED_MESSAGE = "暂时无法自动解析这个视频链接，请改用本机上的视频文件"
_BILIBILI_LOGIN_REASONS = frozenset({"login_required", "forbidden", "premium_only"})


def _browser_label(browser: str) -> str:
    return browser.split(":", 1)[0].capitalize()


def _unreadable_login_message(browser: str, site: str) -> str:
    return (
        f"读不到 {_browser_label(browser)} 里的{site}登录：系统不允许 FluentFlow 读取这个浏览器的数据。"
        "可以在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」里允许启动 FluentFlow 的程序，"
        "或者先把视频下载到本机，用「本机文件」处理。"
    )


def _bilibili_failure_message(reason: str, *, login_browser: str, cookie_use: CookieUse) -> str:
    login_usable = bool(login_browser) and not cookie_use.unreadable
    if reason in _BILIBILI_LOGIN_REASONS and not login_usable:
        if login_browser and cookie_use.unreadable:
            return _unreadable_login_message(login_browser, " B 站")
        return (
            "这个 B 站链接需要登录后才能下载。请在设置里选择已登录 B 站的浏览器（浏览器登录态），"
            "或改用本机上的视频文件。"
        )
    if reason in {"premium_only", "login_required"}:
        return (
            "这个 B 站链接是会员或付费内容，当前登录的账号没有观看权限。"
            "请在浏览器里换有权限的账号登录，或改用本机上的视频文件。"
        )
    if reason == "forbidden":
        return "B 站拒绝了这个链接的下载请求（403）。请稍后重试，或改用本机上的视频文件。"
    if reason in {"removed", "geo_blocked"}:
        return "这个 B 站链接的视频已删除、不存在或有地区限制。请在 B 站里打开确认，或改用本机上的视频文件。"
    if reason == "rate_limited":
        return "B 站暂时限制了请求（请求过于频繁）。请过几分钟再试，或改用本机上的视频文件。"
    return "暂时无法解析这个 B 站链接，B 站没有返回可下载的视频。请在 B 站里打开确认，或改用本机上的视频文件。"


_YOUTUBE_MESSAGES = {
    "bot_check": (
        "YouTube 需要验证「不是机器人」。请在浏览器里打开原视频并完成验证。重试前，确认设置里的「视频链接下载登录态」已选中这个浏览器。"
    ),
    "age_restricted": (
        "这个 YouTube 链接有年龄限制，需要已登录、满 18 岁的账号才能获取。"
        "请在设置里选择已登录 YouTube 的浏览器，或改用本机上的视频文件。"
    ),
    "private": "这个 YouTube 链接是私享视频，只有获得授权的账号能看。请改用本机上的视频文件。",
    "members_only": "这个 YouTube 链接是频道会员专享视频。请用有会员的账号在浏览器登录，或改用本机上的视频文件。",
    "geo_blocked": "这个 YouTube 链接在当前地区不可观看。请改用本机上的视频文件。",
    "removed": "这个 YouTube 链接的视频已删除或不可用。请确认链接，或改用本机上的视频文件。",
    "login_required": (
        "这个 YouTube 链接需要登录后才能获取。请在设置里选择已登录 YouTube 的浏览器，或改用本机上的视频文件。"
    ),
    "forbidden": (
        "视频下载失败：403，平台拒绝了这个链接的下载请求。"
        "请稍后重试、在设置里开启浏览器登录态（cookies），或改用本机上的视频文件"
    ),
}


def resolve_video(
    input_text: str,
    cookies_from_browser: str | None = None,
    *,
    cancellation_event: threading.Event | None = None,
) -> ResolvedVideo:
    _raise_if_cancelled(cancellation_event)
    source_url = extract_first_url(input_text)
    if not source_url:
        raise ValueError("没有识别到视频链接")
    parse_http_url(source_url)
    source_url = normalize_douyin_url(source_url)
    resolved = resolve_direct_video(source_url)
    if resolved:
        resolved.resolution_trace = [{"provider": "direct", "status": "selected"}]
        return resolved
    if not any(check(source_url) for check in (is_douyin_url, is_bilibili_url, is_youtube_url)):
        raise VideoSourceResolutionError(
            "目前只支持抖音、Bilibili、YouTube 或视频直链",
            [{"provider": "source-policy", "status": "failed", "reason": "unsupported_source"}],
        )
    if is_douyin_image_post_url(source_url):
        raise VideoSourceResolutionError(
            DOUYIN_IMAGE_POST_MESSAGE,
            [{"provider": "source-policy", "status": "failed", "reason": "image_post"}],
        )
    if is_douyin_url(source_url):
        return _resolve_douyin(source_url, cancellation_event=cancellation_event)
    login_browser = (cookies_from_browser or os.environ.get("YT_DLP_COOKIES_FROM_BROWSER", "")).strip()
    cookie_use = CookieUse(sent=bool(_yt_dlp_cookies_args(cookies_from_browser)))
    resolved, failure_reason, failure_detail = _resolve_with_yt_dlp_attempt(
        source_url,
        cookies_from_browser,
        cookie_use=cookie_use,
        **_cancellation_kwargs(cancellation_event),
    )
    if resolved:
        resolved.resolution_trace = [*cookie_use.notes, {"provider": "yt-dlp", "status": "selected", "path": "main"}]
        resolved.cookies_unreadable = resolved.cookies_unreadable or cookie_use.unreadable
        return resolved
    if _cookie_store_unreadable(failure_detail):
        cookie_use.unreadable = True
        cookie_use.sent = False
    trace: list[dict[str, str]] = list(cookie_use.notes)
    failed: dict[str, str] = {"provider": "yt-dlp", "status": "failed", "reason": failure_reason or "unavailable"}
    if failure_detail:
        failed["detail"] = failure_detail
    trace.append(failed)
    reason = failure_reason or "unavailable"
    if is_bilibili_url(source_url):
        message = _bilibili_failure_message(reason, login_browser=login_browser, cookie_use=cookie_use)
        rescued = _try_fallback(
            "bilibili", source_url, trace, cancellation_event=cancellation_event, main_failure=message
        )
        if rescued:
            return rescued
        raise VideoSourceResolutionError(message, trace)
    raise VideoSourceResolutionError(_youtube_failure(reason, cookie_use), trace)


def _try_fallback(
    site: str,
    source_url: str,
    trace: list[dict[str, str]],
    *,
    cancellation_event: threading.Event | None,
    main_failure: str | None = None,
) -> ResolvedVideo | None:
    """Ask the site's second way (``video_source_fallbacks``) after the main
    path failed. The outcome is added to ``trace``, which the task keeps as
    ``video_source.resolution_trace``: ``"path": "fallback"`` marks which way
    the video came. None leaves the main path's error to the caller."""
    from backend.core import video_source_fallbacks as fallbacks

    if site == "bilibili":
        provider, resolve = fallbacks.BILIBILI_PROVIDER, fallbacks.resolve_bilibili_api
    else:
        provider, resolve = fallbacks.DOUYIN_PROVIDER, fallbacks.resolve_douyin_share_page
    resolved, reason = resolve(source_url, **_cancellation_kwargs(cancellation_event))
    if resolved:
        resolved.resolution_trace = [
            *trace,
            {"provider": provider, "status": "selected", "path": "fallback", "detail": fallbacks.FALLBACK_NOTE},
        ]
        resolved.main_failure = main_failure
        return resolved
    trace.append({"provider": provider, "status": "failed", "path": "fallback", "reason": reason or "unavailable"})
    return None


def _youtube_failure(reason: str, use: CookieUse | None) -> str:
    if reason == "cookie_store_unreadable" or (
        use and use.unreadable and reason in {"bot_check", "age_restricted", "login_required"}
    ):
        return "读不到浏览器登录态，无法用它下载 YouTube 视频。请在设置里检测登录态，或换用已登录 YouTube 的浏览器再重试。"
    return _YOUTUBE_MESSAGES.get(reason, GENERIC_UNRESOLVED_MESSAGE)


def _resolve_douyin(
    source_url: str,
    *,
    cancellation_event: threading.Event | None,
) -> ResolvedVideo:
    """A Douyin link goes straight to the third-party resolver (only the link
    is sent), with no switch and no question. yt-dlp is not tried: Douyin
    refuses it without a fresh browser login, and every Douyin task on record
    (checked 2026-10-12) was fetched by the resolver after yt-dlp had failed.
    When the resolver fails, Douyin's own share page is read instead
    (``video_source_fallbacks``)."""
    trace: list[dict[str, str]] = []
    for attempt in range(1, _RESOLVER_RETRIES + 1):
        resolved, fallback_reason = _resolve_with_miuistore_attempt(
            source_url, **_cancellation_kwargs(cancellation_event)
        )
        if resolved:
            resolved.resolution_trace = [*trace, {"provider": "miuistore", "status": "selected", "path": "main"}]
            return resolved
        trace.append({"provider": "miuistore", "status": "failed", "reason": fallback_reason or "unavailable"})
        if fallback_reason != "resolver_no_data" or attempt == _RESOLVER_RETRIES:
            break
        _pause_before_retry(attempt, cancellation_event)
    if fallback_reason != "image_post":
        rescued = _try_fallback(
            "douyin", source_url, trace, cancellation_event=cancellation_event,
            main_failure=_douyin_failure_message(fallback_reason),
        )
        if rescued:
            return rescued
        if trace[-1].get("reason") == "image_post":
            fallback_reason = "image_post"
    raise VideoSourceResolutionError(_douyin_failure_message(fallback_reason), trace)


def _douyin_failure_message(reason: str | None) -> str:
    if reason == "image_post":
        return DOUYIN_IMAGE_POST_MESSAGE
    if reason == "resolver_no_data":
        return DOUYIN_RESOLVER_EMPTY_MESSAGE
    if reason == "no_downloadable_media":
        # The resolver reads the video without any login; when it finds no
        # video, the post has none: an image post, deleted, or private.
        return DOUYIN_NO_MEDIA_MESSAGE
    return GENERIC_UNRESOLVED_MESSAGE


def download_referer_for_url(url: str, fallback: str | None = None) -> str | None:
    """The Referer a media host expects, or None for hosts that expect none.

    A Douyin Referer used to go to every host that was not Bilibili's, so a
    YouTube or plain direct link carried a Douyin page as its origin.
    """
    if fallback:
        return fallback
    host = _url_host(url)
    if _host_matches_suffixes(host, BILIBILI_MEDIA_HOST_SUFFIXES) or is_bilibili_url(url):
        return "https://www.bilibili.com/"
    if _host_matches_suffixes(host, DOUYIN_MEDIA_HOST_SUFFIXES) or is_douyin_url(url):
        return "https://www.douyin.com/"
    return None


def _scratch_path(file_path: Path) -> Path:
    """A name of its own for one download attempt, next to the final file.

    Unique per attempt so two downloads of the same link can never write into
    each other's scratch file.
    """
    return file_path.with_name(f".{file_path.name}.{uuid.uuid4().hex[:12]}{PARTIAL_DOWNLOAD_SUFFIX}")


_target_locks: dict[str, threading.Lock] = {}
_target_locks_guard = threading.Lock()


@contextmanager
def _exclusive_target(key: Path, cancellation_event: threading.Event | None = None):
    """Hold the one download of ``key`` at a time.

    Two submissions of the same link resolve to the same file; without this
    they downloaded into it side by side. The second waits, then finds the
    first one's finished file and reuses it.
    """
    with _target_locks_guard:
        lock = _target_locks.setdefault(str(key), threading.Lock())
    while not lock.acquire(timeout=0.5):
        _raise_if_cancelled(cancellation_event)
    try:
        yield
    finally:
        lock.release()


# A media host that answers starts within seconds; one that never finishes the
# TLS handshake (measured 2026-12-17: a Douyin address behind a global-mode VPN)
# used to hold each of the three tries for the whole read wait, about five
# minutes before the fallback path got its turn. So reaching the host and its
# first answer get a short wait, and only the reads after that the long one.
_MEDIA_CONNECT_SECONDS = 20
_MEDIA_READ_SECONDS = 120


def _wait_longer_between_reads(response) -> None:
    sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
    if sock is not None:
        sock.settimeout(_MEDIA_READ_SECONDS)


def download_file(
    url: str,
    file_path: Path,
    on_progress: ProgressCallback | None = None,
    *,
    referer: str | None = None,
    allowed_host_suffixes: tuple[str, ...] = (),
    cancellation_event: threading.Event | None = None,
) -> int:
    """Download ``url`` to ``file_path``: the whole file or nothing.

    Written under a scratch name and renamed only once complete; every failure
    removes the scratch file, so nothing half-written ever sits at a name the
    next attempt would trust as "already downloaded".
    """
    _raise_if_cancelled(cancellation_event)
    effective_host_suffixes = allowed_host_suffixes or trusted_media_host_suffixes(url)
    headers = {"user-agent": "Mozilla/5.0 FluentFlow/1.0"}
    effective_referer = download_referer_for_url(url, referer)
    if effective_referer:
        headers["referer"] = effective_referer
    request = urllib.request.Request(url, headers=headers)
    max_bytes = max_video_bytes()
    downloaded = 0
    scratch = _scratch_path(file_path)
    try:
        with open_public_http_url(
            request,
            timeout=_MEDIA_CONNECT_SECONDS,
            allowed_host_suffixes=effective_host_suffixes,
            redirect_to_any_public_host=effective_host_suffixes == DOUYIN_MEDIA_HOST_SUFFIXES,
        ) as response:
            _wait_longer_between_reads(response)
            content_length = int(response.headers.get("content-length") or 0)
            if max_bytes and content_length > max_bytes:
                raise RuntimeError(link_too_large_message(content_length, max_bytes))
            # A direct link reports its size here rather than to the resolver, so
            # the disk check that guards yt-dlp downloads happens here for these.
            if content_length:
                _refuse_if_disk_short(content_length, file_path.parent)
            on_progress and on_progress(VideoSourceProgress(
                stage="downloading",
                message="正在下载视频" if content_length else "正在下载视频，文件大小未知",
                percent=0 if content_length else None,
                loaded_bytes=0,
                total_bytes=content_length or None,
            ))
            pace = _DownloadPace()
            with scratch.open("wb") as output:
                while True:
                    _raise_if_cancelled(cancellation_event)
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if max_bytes and downloaded > max_bytes:
                        raise RuntimeError(link_too_large_message(None, max_bytes))
                    # Without a size up front, stop before the disk fills rather
                    # than when a write fails with the machine already out of room.
                    if not content_length and downloaded % (256 * 1024 * 1024) < len(chunk):
                        free = _free_disk_bytes(file_path.parent)
                        if free is not None and free < DISK_HEADROOM_BYTES // 4:
                            raise RuntimeError(link_needs_more_disk_message(downloaded, free))
                    output.write(chunk)
                    percent = min(99, round(downloaded / content_length * 100)) if content_length else None
                    speed, eta = pace.update(downloaded, content_length or None)
                    on_progress and on_progress(VideoSourceProgress(
                        stage="downloading",
                        message="正在下载视频",
                        percent=percent,
                        loaded_bytes=downloaded,
                        total_bytes=content_length or None,
                        speed_bps=speed,
                        eta_seconds=eta,
                    ))
            if content_length and downloaded < content_length:
                raise RuntimeError(f"视频下载中断：只收到 {downloaded} / {content_length} 字节")
            if downloaded == 0:
                raise RuntimeError("视频下载失败：服务器返回了空文件")
        scratch.replace(file_path)
    except urllib.error.HTTPError as exc:
        scratch.unlink(missing_ok=True)
        raise RuntimeError(f"视频下载失败：{exc.code}") from exc
    except BaseException as exc:
        scratch.unlink(missing_ok=True)
        if _host_matches_suffixes(_url_host(url), DOUYIN_MEDIA_HOST_SUFFIXES) and _media_host_unreachable(exc):
            raise RuntimeError(f"{DOUYIN_MEDIA_UNREACHABLE}（{exc}）") from exc
        raise
    size_bytes = downloaded
    on_progress and on_progress(VideoSourceProgress(
        stage="downloading",
        message="视频下载完成",
        percent=100,
        loaded_bytes=size_bytes,
        total_bytes=size_bytes,
    ))
    return size_bytes


def _yt_dlp_cookies_args(
    cookies_from_browser: str | None = None,
    url: str = "",
    *,
    enabled: bool = True,
) -> list[str]:
    if not enabled:
        return []
    value = (cookies_from_browser or os.environ.get("YT_DLP_COOKIES_FROM_BROWSER", "")).strip()
    if value:
        return ["--cookies-from-browser", browser_cookie_spec(value, url) if url else value]
    # A headless server has no browser profile to read, so a Netscape cookie
    # file is the only way to give it a login (Bilibili hides subtitles from
    # anonymous requests). Ignored unless the file actually exists, so a stale
    # setting degrades to anonymous instead of failing every download.
    cookie_file = (os.environ.get("YT_DLP_COOKIES_FILE") or "").strip()
    if cookie_file and Path(cookie_file).is_file():
        return ["--cookies", cookie_file]
    return []


def yt_dlp_login_configured(cookies_from_browser: str | None = None) -> bool:
    """Whether any cookie source is available for yt-dlp."""

    return bool(_yt_dlp_cookies_args(cookies_from_browser))


# Where each browser keeps its cookies on macOS, under the home folder. Used
# only to tell "macOS refused" apart from "not installed" before yt-dlp tries:
# yt-dlp reports a folder it was not allowed to read as a database it could not
# find, and the old message then sent the user to reinstall a browser they had.
_MAC_BROWSER_DATA = {
    "chrome": ("Google Chrome", "Library/Application Support/Google/Chrome"),
    "edge": ("Microsoft Edge", "Library/Application Support/Microsoft Edge"),
    "brave": ("Brave", "Library/Application Support/BraveSoftware/Brave-Browser"),
    "chromium": ("Chromium", "Library/Application Support/Chromium"),
    "opera": ("Opera", "Library/Application Support/com.operasoftware.Opera"),
    "vivaldi": ("Vivaldi", "Library/Application Support/Vivaldi"),
    "firefox": ("Firefox", "Library/Application Support/Firefox"),
    "safari": ("Safari", "Library/Containers/com.apple.Safari/Data/Library/Cookies"),
}


def _permission_denied_message(name: str) -> str:
    return (
        f"macOS 不允许 FluentFlow 读取 {name} 的数据，所以读不到登录态。"
        "到「系统设置 → 隐私与安全性 → 完全磁盘访问权限」，打开启动 FluentFlow 的那个程序（通常是「终端」），"
        "然后退出 FluentFlow 再打开，权限才会生效。"
    )


def _mac_browser_data_state(browser: str, home: Path | None = None) -> str | None:
    """"denied", "missing" or "readable" for the browser's data folder on macOS;
    None elsewhere or for a browser not listed."""
    if sys.platform != "darwin" or browser not in _MAC_BROWSER_DATA:
        return None
    folder = (home or Path.home()) / _MAC_BROWSER_DATA[browser][1]
    try:
        os.listdir(folder)
    except PermissionError:
        return "denied"
    except FileNotFoundError:
        return "missing"
    except OSError:
        return None
    return "readable"


def check_browser_cookies(browser: str, *, home: Path | None = None) -> dict[str, Any]:
    """Read cookies from the given local browser and report whether the login
    state is usable. No network request — it only opens the browser's cookie DB.
    A live download can still fail later (expired cookie, anti-crawl), so this is
    a best-effort check, not a guarantee."""
    browser = (browser or "").strip().lower()
    name = _MAC_BROWSER_DATA.get(browser, (browser, ""))[0]
    state = _mac_browser_data_state(browser, home)
    if state == "denied":
        return {"ok": False, "code": "permission_denied", "message": _permission_denied_message(name)}
    if state == "missing":
        return {
            "ok": False,
            "code": "browser_not_found",
            "message": f"这台电脑上没找到 {name} 的数据。请确认装的是这个浏览器、并且用它登录过网站，或者换选另一个浏览器。",
        }
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
    except Exception as exc:  # pragma: no cover - yt-dlp always installed in prod
        return {"ok": False, "code": "yt_dlp_missing", "message": f"无法加载 yt-dlp 的 cookie 读取模块：{exc}"}
    try:
        jar = extract_cookies_from_browser(browser)
    except PermissionError:
        return {"ok": False, "code": "permission_denied", "message": _permission_denied_message(name)}
    except Exception as exc:
        return {
            "ok": False,
            "code": "read_failed",
            "message": f"读不到 {name} 的登录态：{exc}。完全退出 {name} 后再检测一次；如果弹出钥匙串窗口，点「始终允许」。",
        }
    cookies = list(jar)
    if not cookies:
        return {"ok": False, "code": "no_cookies", "message": f"没读到 {name} 的登录信息。请检查浏览器登录和系统授权，或换一个浏览器。"}
    bilibili_login = any(
        getattr(c, "name", "") == "SESSDATA" and "bilibili" in (getattr(c, "domain", "") or "")
        for c in cookies
    )
    return {"ok": True, "cookie_count": len(cookies), "bilibili_logged_in": bilibili_login}


def cookie_check_answer(result: dict[str, Any]) -> str:
    """What a cookie check means for the next download, in one sentence for an
    agent to pass on, in the page's 已登录 B 站 words."""
    if not result.get("ok"):
        return str(result.get("message") or "读不到这个浏览器的登录状态。")
    if result.get("bilibili_logged_in"):
        return "能用：读到了这个浏览器的登录状态，也登录了 B 站，B 站能下高清。"
    return (
        "能用：读到了这个浏览器的 cookie，但没检测到 B 站登录，B 站最高约 480p；"
        "B 站高清请先在这个浏览器里登录。此检测不能确认 YouTube 是否接受登录。"
    )


def youtube_caption_languages() -> str:
    return (os.environ.get("FLUENTFLOW_YOUTUBE_SUB_LANGS") or "en,zh-Hans,zh-Hant,zh").strip()


def bilibili_caption_languages() -> str:
    """Bilibili exposes creator subtitles as zh-* and its machine ones as ai-zh."""

    return (os.environ.get("FLUENTFLOW_BILIBILI_SUB_LANGS") or "zh-Hans,zh-CN,zh,ai-zh").strip()


def caption_language_candidates(provider: str = "youtube") -> list[str]:
    raw = bilibili_caption_languages() if provider == "bilibili" else youtube_caption_languages()
    return [item.strip() for item in raw.split(",") if item.strip()] or ["en"]


def caption_provider(url: str) -> str | None:
    """Which caption source, if any, can serve this URL without downloading media."""

    try:
        if is_youtube_url(url):
            return "youtube"
        if is_bilibili_url(url):
            return "bilibili"
    except Exception:
        return None
    return None


CAPTIONS_FIRST_ENV = "FLUENTFLOW_CAPTIONS_FIRST"


def captions_first_provider(url: str, cookies_from_browser: str | None = None) -> str | None:
    """The caption source to try before falling back to downloading media.

    Off by default (owner, 2026-10-15): taking the captions instead of the
    video left a YouTube link with no video at all, so no picture for the note,
    nothing to cut and no original to keep beside the note. The video is
    downloaded and transcribed here like any other recording. On with
    ``FLUENTFLOW_CAPTIONS_FIRST=1`` for whoever only wants the text fast.

    Bilibili is gated on having a login: it refuses subtitles to anonymous
    requests ("Subtitles are only available when logged in"), so attempting it
    without cookies is a guaranteed-failed round trip that only adds latency
    before the media download we were going to do anyway.
    """

    if (os.environ.get(CAPTIONS_FIRST_ENV) or "").strip().lower() not in {"1", "true", "yes", "on"}:
        return None
    provider = caption_provider(url)
    if provider == "bilibili" and not yt_dlp_login_configured(cookies_from_browser):
        return None
    return provider


def download_timeout_seconds(
    *,
    duration_seconds: float | None = None,
    estimated_size_bytes: int | None = None,
) -> int:
    override = os.environ.get("FLUENTFLOW_YT_DLP_DOWNLOAD_TIMEOUT_SECONDS")
    if override:
        try:
            return max(int(float(override)), 60)
        except ValueError:
            pass
    # The budget already grows with the video; the cap only stops a download that
    # hangs. At one hour it also stopped any link longer than about four hours,
    # which there is no reason to refuse now that length is not limited.
    try:
        max_timeout = max(int(float(os.environ.get("FLUENTFLOW_YT_DLP_MAX_TIMEOUT_SECONDS", "21600"))), 300)
    except ValueError:
        max_timeout = 21600
    budgets = [900]
    if duration_seconds:
        budgets.append(180 + int(float(duration_seconds) * 0.22))
    if estimated_size_bytes:
        budgets.append(180 + int(int(estimated_size_bytes) / (256 * 1024)))
    return min(max(budgets), max_timeout)


def video_source_failure_reason(error: Any) -> str:
    text = str(error or "").lower()
    if "no module named yt_dlp" in text or "no module named 'yt_dlp'" in text:
        return "dependency_missing"
    if "fresh cookies" in text or "cookies are needed" in text:
        return "fresh_cookies_required"
    if "目前只支持抖音、bilibili、youtube 或视频直链" in text:
        return "unsupported_source"
    if "必须解析到公网地址" in text or "不能访问本机、内网或云元数据服务" in text:
        return "unsafe_url"
    if "po token" in text or "sabr streaming" in text or "the page needs to be reloaded" in text:
        return "youtube_media_restricted"
    if _cookie_store_unreadable(text):
        return "cookie_store_unreadable"
    if "private video" in text:
        return "private"
    if "not a bot" in text:
        return "bot_check"
    if "confirm your age" in text or "age-restricted" in text or "age restricted" in text or "inappropriate for some users" in text:
        return "age_restricted"
    if "members-only" in text or "members only" in text or "join this channel" in text:
        return "members_only"
    if "premium member" in text or "大会员" in text or "only preview format" in text or "试看" in text:
        return "premium_only"
    if "available in your country" in text or "geo-restrict" in text or "geo restrict" in text or "地区限制" in text:
        return "geo_blocked"
    if "http error 403" in text or "forbidden" in text or "视频下载失败：403" in text:
        return "forbidden"
    if "http error 429" in text or "too many requests" in text:
        return "rate_limited"
    if "timed out" in text or "timeout" in text or "视频下载超时" in text:
        return "timeout"
    if "too large" in text or "文件过大" in text or "视频过大" in text or "larger than max-filesize" in text:
        return "too_large"
    if "没有可用字幕" in text or "no subtitles" in text or "no captions" in text:
        return "no_captions"
    if (
        "video unavailable" in text
        or "has been removed" in text
        or "may be deleted" in text
        or "does not exist" in text
        or "啥都木有" in text
    ):
        return "removed"
    if (
        "logged in" in text
        or "login required" in text
        or "sign in" in text
        or "--cookies-from-browser or --cookies" in text
        or "需要登录" in text
    ):
        return "login_required"
    return "unknown"


CAPTION_PROVIDER_LABELS = {"youtube": "YouTube", "bilibili": "B 站"}
# Spelled out per provider so Chinese spacing reads correctly in both.
CAPTION_UNAVAILABLE_LABELS = {"youtube": "YouTube 字幕", "bilibili": "B 站字幕"}


def download_source_captions(
    url: str,
    file_path: Path,
    on_progress: ProgressCallback | None = None,
    *,
    provider: str | None = None,
    cookies_from_browser: str | None = None,
    cancellation_event: threading.Event | None = None,
    cookie_use: CookieUse | None = None,
) -> int:
    """Fetch existing subtitles instead of the media, skipping STT entirely."""

    _raise_if_cancelled(cancellation_event)
    use = cookie_use if cookie_use is not None else CookieUse()
    parse_http_url(url)
    resolved_provider = provider or caption_provider(url)
    if resolved_provider not in CAPTION_PROVIDER_LABELS:
        raise RuntimeError("这个来源不支持直接获取字幕")
    label = CAPTION_PROVIDER_LABELS[resolved_provider]
    on_progress and on_progress(VideoSourceProgress(
        stage="downloading",
        message=f"正在获取 {label} 字幕",
        percent=None,
        loaded_bytes=None,
        total_bytes=None,
    ))
    file_path.parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    for language in caption_language_candidates(resolved_provider):
        _raise_if_cancelled(cancellation_event)
        with tempfile.TemporaryDirectory(prefix="fluentflow-captions-") as temp_dir:
            output_template = str(Path(temp_dir) / "captions.%(ext)s")

            def build(cookie_args: list[str], language: str = language, output_template: str = output_template) -> list[str]:
                return [
                    sys.executable,
                    "-m",
                    "yt_dlp",
                    "--skip-download",
                    "--no-playlist",
                    "--write-subs",
                    "--write-auto-subs",
                    "--sub-langs",
                    language,
                    "--sub-format",
                    "srt",
                    "-o",
                    output_template,
                    *_site_args(url, with_login=bool(cookie_args)),
                    *cookie_args,
                    url,
                ]

            result = _run_yt_dlp_step(
                build,
                url=url,
                cookies_from_browser=cookies_from_browser,
                cookie_use=use,
                timeout=120,
                cancellation_event=cancellation_event,
            )
            candidates = sorted(Path(temp_dir).glob("captions*.srt"))
            if result.returncode == 0 and candidates:
                shutil.move(str(candidates[0]), file_path)
                break
            errors.append((result.stderr or result.stdout or f"{language}: yt-dlp 字幕下载失败，退出码 {result.returncode}").strip())
    if not file_path.is_file():
        detail = errors[-1] if errors else f"这个{label}视频没有可用字幕"
        raise RuntimeError(detail or f"这个{label}视频没有可用字幕")
    size_bytes = file_path.stat().st_size
    on_progress and on_progress(VideoSourceProgress(
        stage="downloading",
        message=f"{label} 字幕获取完成",
        percent=100,
        loaded_bytes=size_bytes,
        total_bytes=size_bytes,
    ))
    return size_bytes


_PROGRESS_PREFIX = "[fluentflow-progress]"
_PROGRESS_TEMPLATE = (
    "download:" + _PROGRESS_PREFIX
    + " %(progress.downloaded_bytes)s %(progress.total_bytes)s %(progress.total_bytes_estimate)s"
    + " %(progress.speed)s %(progress.eta)s"
)
_MAX_FILESIZE_RE = re.compile(r"larger than max-filesize \((\d+) bytes > (\d+) bytes\)", re.I)


def _int_or_none(value: str) -> int | None:
    try:
        parsed = int(float(value))
    except (TypeError, ValueError, OverflowError):
        # OverflowError: yt-dlp may print "inf" for a rate or time it cannot tell.
        return None
    return parsed if parsed > 0 else None


def _yt_dlp_progress_reporter(on_progress: ProgressCallback) -> Callable[[str], None]:
    """Turn yt-dlp's progress lines into progress reports.

    A video-plus-audio download fetches two files one after the other; the
    count restarting near zero marks the second, and the message says which
    one the percent belongs to.
    """
    state = {"part": 0, "last_percent": None}

    def handle(line: str) -> None:
        if not line.startswith(_PROGRESS_PREFIX):
            return
        fields = line[len(_PROGRESS_PREFIX):].split()
        if len(fields) < 3:
            return
        loaded = _int_or_none(fields[0])
        total = _int_or_none(fields[1]) or _int_or_none(fields[2])
        if loaded is None or not total:
            return
        part_percent = max(0.0, min(100.0, loaded / total * 100))
        last = state["last_percent"]
        if last is not None and part_percent + 50 < last:
            state["part"] += 1
        state["last_percent"] = part_percent
        # Speed and time left come after the sizes; yt-dlp writes NA for
        # either until it has measured them.
        on_progress(VideoSourceProgress(
            stage="downloading",
            message="正在下载视频" if state["part"] == 0 else "正在下载音频",
            percent=min(99, round(part_percent)),
            loaded_bytes=loaded,
            total_bytes=total,
            speed_bps=_int_or_none(fields[3]) if len(fields) > 3 else None,
            eta_seconds=_int_or_none(fields[4]) if len(fields) > 4 else None,
        ))

    return handle


class _DownloadPace:
    """Bytes per second over the last few seconds, and the time left at that
    pace, for a download that does not measure its own (a direct link)."""

    WINDOW_SECONDS = 3.0

    def __init__(self) -> None:
        self._mark: tuple[float, int] | None = None
        self.speed_bps: int | None = None

    def update(self, loaded: int, total: int | None) -> tuple[int | None, int | None]:
        now = time.monotonic()
        if self._mark is None:
            self._mark = (now, loaded)
        elif now - self._mark[0] >= self.WINDOW_SECONDS:
            self.speed_bps = int((loaded - self._mark[1]) / (now - self._mark[0])) or None
            self._mark = (now, loaded)
        eta = int((total - loaded) / self.speed_bps) if self.speed_bps and total and total > loaded else None
        return self.speed_bps, eta


def _probe_duration_seconds(path: Path) -> float | None:
    """The media's duration by ffprobe, or None when it cannot be measured."""
    try:
        from backend.core.media_preflight import _duration_seconds, _probe_media

        return _duration_seconds(_probe_media(path))
    except Exception:  # noqa: BLE001 - an unmeasurable file is judged elsewhere
        return None


def bilibili_preview_message(downloaded_seconds: float | None, full_seconds: float | None) -> str:
    lengths = ""
    if downloaded_seconds and full_seconds:
        lengths = f"（拿到约 {downloaded_seconds / 60:.0f} 分钟，完整约 {full_seconds / 60:.0f} 分钟）"
    return (
        f"这个 B 站视频是会员/付费内容，只能拿到试看片段{lengths}，没有继续处理。"
        "请在设置里选择已登录有权限账号的浏览器后重试，或把完整视频下载到本机后用「本机文件」处理。"
    )


def _is_preview_only(url: str, output: str, downloaded_seconds: float | None, full_seconds: float | None) -> bool:
    """Bilibili hands a paid or members-only video to anyone as a few-minute
    preview, and the download succeeds (measured 2026-10-08: 3 of 10 minutes)."""
    if not is_bilibili_url(url):
        return False
    if "only preview format" in output.lower():
        return True
    if downloaded_seconds and full_seconds and full_seconds - downloaded_seconds > 30:
        return downloaded_seconds < full_seconds * 0.8
    return False


def download_yt_dlp_media(
    url: str,
    file_path: Path,
    on_progress: ProgressCallback | None = None,
    *,
    duration_seconds: float | None = None,
    estimated_size_bytes: int | None = None,
    cookies_from_browser: str | None = None,
    cancellation_event: threading.Event | None = None,
    cookie_use: CookieUse | None = None,
) -> int:
    """Let yt-dlp download and merge the media itself.

    Bilibili's DASH streams sit on PCDN hosts with non-standard ports that our
    own downloader refuses, and YouTube serves picture and sound separately;
    yt-dlp handles both, merging with ffmpeg. The format is capped at 720p.
    """
    _raise_if_cancelled(cancellation_event)
    parse_http_url(url)
    on_progress and on_progress(VideoSourceProgress(
        stage="downloading",
        message="正在下载视频",
        percent=None,
        loaded_bytes=None,
        total_bytes=None,
    ))
    max_bytes = max_video_bytes()
    # Written in a scratch folder of its own and moved to the final name only
    # once yt-dlp has finished. A timeout, a non-zero exit or a cancel used to
    # leave a truncated file at the final name, which the next attempt then
    # read as "already downloaded" and transcribed as the video.
    scratch_dir = _scratch_path(file_path)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(scratch_dir / "media.%(ext)s")

    def build(cookie_args: list[str]) -> list[str]:
        args = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--no-playlist",
            "--no-part",
            "--force-overwrites",
            *(["--max-filesize", str(max_bytes)] if max_bytes else []),
            "-f",
            yt_dlp_format_for(url),
            "--merge-output-format",
            "mp4",
            "-o",
            output_template,
            *cookie_args,
            *_site_args(url, with_login=bool(cookie_args)),
        ]
        if on_progress is not None:
            args.extend(["--newline", "--progress", "--progress-template", _PROGRESS_TEMPLATE])
        else:
            args.append("--no-progress")
        args.append(url)
        return args

    def clear_scratch() -> None:
        for leftover in scratch_dir.iterdir():
            leftover.unlink(missing_ok=True)

    timeout = download_timeout_seconds(
        duration_seconds=duration_seconds,
        estimated_size_bytes=estimated_size_bytes,
    )
    try:
        try:
            result = _run_yt_dlp_step(
                build,
                url=url,
                cookies_from_browser=cookies_from_browser,
                cookie_use=cookie_use,
                timeout=timeout,
                cancellation_event=cancellation_event,
                on_output_line=_yt_dlp_progress_reporter(on_progress) if on_progress else None,
                before_retry=clear_scratch,
                pid_file=scratch_dir / DOWNLOAD_PID_FILE,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"视频下载超时：视频可能较大或当前网络较慢，已等待 {timeout} 秒。") from exc
        output = f"{result.stdout or ''}\n{result.stderr or ''}"
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            logger.warning("yt-dlp download of %s failed (exit %s): %s", url, result.returncode, detail[-400:])
            if is_youtube_url(url):
                reason = video_source_failure_reason(output)
                if reason in {"bot_check", "cookie_store_unreadable", "login_required"}:
                    raise RuntimeError(_youtube_failure(reason, cookie_use))
            raise RuntimeError(detail or f"yt-dlp 下载失败，退出码 {result.returncode}")
        too_large = _MAX_FILESIZE_RE.search(output)
        candidates = sorted(
            (
                item for item in scratch_dir.iterdir()
                if item.is_file() and item.name != DOWNLOAD_PID_FILE and item.stat().st_size > 0
            ),
            key=lambda item: (item.suffix.lower() != ".mp4", -item.stat().st_size),
        )
        if not candidates:
            if too_large and max_bytes:
                raise RuntimeError(link_too_large_message(int(too_large.group(1)), max_bytes))
            raise RuntimeError("yt-dlp 没有写出视频文件")
        produced = candidates[0]
        size_bytes = produced.stat().st_size
        if max_bytes and size_bytes > max_bytes:
            raise RuntimeError(link_too_large_message(size_bytes, max_bytes))
        if is_bilibili_url(url):
            downloaded_seconds = _probe_duration_seconds(produced)
            if _is_preview_only(url, output, downloaded_seconds, duration_seconds):
                raise RuntimeError(bilibili_preview_message(downloaded_seconds, duration_seconds))
        produced.replace(file_path)
    finally:
        # Every path, cancellation included: nothing may be left at a name
        # the next attempt would trust.
        shutil.rmtree(scratch_dir, ignore_errors=True)
    on_progress and on_progress(VideoSourceProgress(
        stage="downloading",
        message="视频下载完成",
        percent=100,
        loaded_bytes=size_bytes,
        total_bytes=size_bytes,
    ))
    return size_bytes


def write_source_info(video_dir: Path, title: str, source_url: str) -> None:
    metadata_path = video_dir / SOURCE_INFO_FILE
    try:
        current = metadata_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = ""
    if source_url in current:
        return
    prefix = "\n" if current.strip() else ""
    metadata_path.write_text(f"{current}{prefix}{title} {source_url}\n", encoding="utf-8")


def write_json_metadata(file_path: Path, metadata: dict[str, Any]) -> Path:
    metadata_path = file_path.with_suffix(".source.json")
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return metadata_path


def build_asset_strategy(
    *,
    media_type: str,
    source_url: str,
    file_path: Path,
    filename: str,
    caption_failure_reason: str | None = None,
    caption_source: str | None = None,
) -> dict[str, Any]:
    if media_type == "transcript":
        return {
            "transcript_asset": {
                "status": "completed",
                "kind": "subtitle",
                "source": f"{caption_source or caption_provider(source_url) or 'youtube'}_captions",
                "filename": filename,
                "file_path": str(file_path),
            },
            "playback_asset": {
                "status": "available",
                "playback_mode": "external_url",
                "source_url": source_url,
            },
            "visual_asset": {
                "status": "unavailable",
                "reason": "local_video_not_downloaded",
            },
            "download_status": "skipped",
            "failure_reason": None,
        }
    return {
        "transcript_asset": {
            "status": "pending",
            "kind": "stt_from_media",
        },
        "playback_asset": {
            "status": "completed",
            "playback_mode": "local_file",
            "filename": filename,
            "file_path": str(file_path),
        },
        "visual_asset": {
            "status": "pending",
            "source": "local_video",
        },
        "download_status": "completed",
        "failure_reason": caption_failure_reason,
    }


def _hand_over_download(file_path: Path, deliver: Callable[[Path], Path]) -> Path:
    """Give the finished download to its task and drop the copy left here.

    Every link task used to keep its video twice, once here and once in the
    task, and the copy here was never cleaned up. The copy here goes only once
    the task's copy is on disk at the same size; otherwise the task fails and
    the download stays for the next attempt to reuse.
    """
    expected = file_path.stat().st_size
    delivered = Path(deliver(file_path))
    try:
        actual = delivered.stat().st_size
    except OSError:
        actual = -1
    if actual != expected:
        delivered.unlink(missing_ok=True)
        raise RuntimeError(f"把下载的视频放进任务目录时出错：应为 {expected} 字节，实际 {max(actual, 0)} 字节")
    file_path.unlink(missing_ok=True)
    # The details file an earlier version wrote beside the download.
    file_path.with_suffix(".source.json").unlink(missing_ok=True)
    return delivered


def _read_process(pid: int) -> tuple[int, int, str] | None:
    """``(parent pid, process group, command line)`` of a running process,
    or ``None`` when it is gone or cannot be read on this platform."""
    if os.name != "posix":
        return None
    try:
        result = subprocess.run(
            ["ps", "-ww", "-o", "ppid=", "-o", "pgid=", "-o", "command=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    line = (result.stdout or "").strip()
    if result.returncode != 0 or not line:
        return None
    parts = line.split(None, 2)
    if len(parts) < 3:
        return None
    try:
        return int(parts[0]), int(parts[1]), parts[2]
    except ValueError:
        return None


def _orphan_download_process(scratch: Path) -> tuple[int, int, int] | None:
    """The yt-dlp still writing into ``scratch``: ``(pid, ppid, pgid)``.

    Only a process whose command line is yt-dlp *and* names this scratch
    folder counts. A pid in the file that has since been reused by anything
    else is never returned, so it is never signalled.
    """
    try:
        pid = int((scratch / DOWNLOAD_PID_FILE).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if pid <= 1 or pid == os.getpid():
        return None
    info = _read_process(pid)
    if info is None:
        return None
    ppid, pgid, command = info
    if "yt_dlp" not in command or str(scratch) not in command:
        return None
    return pid, ppid, pgid


def _stop_orphan(scratch: Path, pid: int, pgid: int) -> bool:
    """SIGTERM, then SIGKILL, the yt-dlp writing into ``scratch`` and the
    ffmpeg it started. True once it no longer runs."""
    def send(sig: int) -> None:
        try:
            if pgid == pid:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    for sig, wait_seconds in ((signal.SIGTERM, 3.0), (getattr(signal, "SIGKILL", signal.SIGTERM), 2.0)):
        send(sig)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if _orphan_download_process(scratch) is None:
                return True
            time.sleep(0.1)
    return _orphan_download_process(scratch) is None


def clean_interrupted_downloads(
    video_dir: Path, *, min_age_seconds: float = INTERRUPTED_DOWNLOAD_MIN_AGE_SECONDS,
) -> dict[str, int]:
    """Remove what a killed service left of its link downloads.

    Run at startup. A crash or a forced quit left the hidden scratch folders
    (``.<name>.<id>.download``) and files in the video folder for good, and the
    yt-dlp that was writing into one kept running in its own session.

    A yt-dlp still writing into a scratch folder is stopped first when its
    parent is gone (it was this service's child) or the folder is older than
    ``min_age_seconds``; a younger folder whose writer still has a live parent
    may belong to another running copy of the service and is left alone, and
    so is any scratch entry younger than that with no writer.
    """
    stopped = removed = 0
    try:
        entries = [
            entry for entry in video_dir.iterdir()
            if entry.name.startswith(".") and entry.name.endswith(PARTIAL_DOWNLOAD_SUFFIX)
        ]
    except OSError:
        return {"stopped": 0, "removed": 0}
    now = time.time()
    for entry in entries:
        try:
            old = now - entry.stat().st_mtime >= min_age_seconds
        except OSError:
            continue
        orphan = _orphan_download_process(entry) if entry.is_dir() else None
        if orphan is not None:
            pid, ppid, pgid = orphan
            if ppid != 1 and not old:
                continue
            if not _stop_orphan(entry, pid, pgid):
                logger.warning("could not stop the interrupted download %s (pid %s)", entry.name, pid)
                continue
            stopped += 1
        elif not old:
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
        removed += 1
    return {"stopped": stopped, "removed": removed}


def _reusable_download(file_path: Path) -> bool:
    """Whether a file already at ``file_path`` is a whole download to reuse.

    A download that was cut off, or a file damaged since, is removed so it is
    fetched again instead of being transcribed as the video.
    """
    try:
        size = file_path.stat().st_size
    except FileNotFoundError:
        return False
    if size <= 0:
        file_path.unlink(missing_ok=True)
        return False
    if file_path.suffix.lower() == ".srt":
        return True
    from backend.core.media_preflight import MediaPreflightError, preflight_media_file

    try:
        preflight_media_file(file_path)
    except MediaPreflightError as exc:
        if exc.code == "media_preflight_unavailable":
            # No ffprobe on this machine: nothing to check with. The download
            # itself only ever renames a finished file to this name.
            return True
        logger.warning("discarding unusable earlier download %s (%s)", file_path, exc.code)
        file_path.unlink(missing_ok=True)
        return False
    except Exception:  # noqa: BLE001 - an unreadable file is not reused
        logger.warning("discarding unreadable earlier download %s", file_path, exc_info=True)
        file_path.unlink(missing_ok=True)
        return False
    return True


def _check_limits_before_download(
    resolved: ResolvedVideo,
    *,
    duration_limit_seconds: float | None,
    video_dir: Path | None = None,
) -> None:
    """Refuse a link whose video is known to be over a limit before fetching it.

    The size and length come from the platform; finding out after a long
    download, or after waiting in the transcription queue, wasted both. With no
    size limit set, the disk is the limit: a download that would leave less than
    ``DISK_HEADROOM_BYTES`` free is refused before it starts.
    """
    size = resolved.estimated_size_bytes
    limit_bytes = max_video_bytes()
    if size and limit_bytes and size > limit_bytes:
        raise RuntimeError(link_too_large_message(size, limit_bytes, estimated=True))
    if size and video_dir is not None:
        _refuse_if_disk_short(size, video_dir)
    if (
        duration_limit_seconds
        and resolved.duration_seconds
        and resolved.duration_seconds > duration_limit_seconds
    ):
        raise RuntimeError(link_too_long_message(resolved.duration_seconds, duration_limit_seconds))


def _download_media(
    resolved: ResolvedVideo,
    file_path: Path,
    on_progress: ProgressCallback | None,
    *,
    cookies_from_browser: str | None,
    cookie_use: CookieUse,
    cancellation_event: threading.Event | None,
    duration_limit_seconds: float | None = None,
) -> int:
    """Download what was resolved; when a Bilibili or Douyin download from the
    main path fails, resolve the link the second way and download that.

    Measured 2026-12-17 behind a VPN in global mode: the resolver's Douyin
    address failed after four minutes of dropped TLS connections, while the
    share page's address for the same video came down in nine seconds. A
    refusal of our own (size, disk) or a members-only preview is not retried:
    the other way gives the same file. When the second way fails as well, the
    main path's error is raised, carrying the trace of both."""
    try:
        return _download_resolved(
            resolved, file_path, on_progress,
            cookies_from_browser=cookies_from_browser, cookie_use=cookie_use, cancellation_event=cancellation_event,
        )
    except VideoSourceCancelled:
        raise
    except Exception as exc:
        if resolved.main_failure:
            # The fallback's own file failed after the main path could not
            # resolve the link. A limit of our own speaks for itself; any
            # other failure is told in the main path's message.
            trace = _fallback_download_failed_trace(resolved, exc)
            if not _download_fallback_may_help(exc):
                exc.resolution_trace = trace  # type: ignore[attr-defined]
                raise
            raise VideoSourceResolutionError(resolved.main_failure, trace) from exc
        site = _fallback_site(resolved)
        if site is None or not _download_fallback_may_help(exc):
            raise
        trace = list(resolved.resolution_trace or [])
        trace.append({"provider": resolved.provider, "status": "failed", "stage": "download",
                      "reason": video_source_failure_reason(exc), "detail": _failure_detail(exc)})
        logger.warning("%s download of %s failed; trying the fallback: %s", resolved.provider, resolved.source_url, _failure_detail(exc))
        second = _try_fallback(site, resolved.source_url, trace, cancellation_event=cancellation_event)
        if second is None:
            if not getattr(exc, "resolution_trace", None):
                exc.resolution_trace = trace  # type: ignore[attr-defined]
            raise
        try:
            _check_limits_before_download(
                second, duration_limit_seconds=duration_limit_seconds, video_dir=file_path.parent,
            )
            size_bytes = _download_resolved(
                second, file_path, on_progress,
                cookies_from_browser=cookies_from_browser, cookie_use=cookie_use, cancellation_event=cancellation_event,
            )
        except VideoSourceCancelled:
            raise
        except Exception as second_exc:
            logger.warning("fallback download of %s failed too: %s", resolved.source_url, _failure_detail(second_exc))
            chosen = list(second.resolution_trace or [])
            trace = [*chosen[:-1], {**{k: v for k, v in chosen[-1].items() if k != "detail"}, "status": "failed", "stage": "download",
                                    "reason": video_source_failure_reason(second_exc)}]
            if not _download_fallback_may_help(second_exc):
                # A limit of our own (length, size, disk) said what to do; the
                # main path's network error would hide it.
                second_exc.resolution_trace = trace  # type: ignore[attr-defined]
                raise
            exc.resolution_trace = trace  # type: ignore[attr-defined]
            raise exc from second_exc
        resolved.provider = second.provider
        resolved.download_url = second.download_url
        resolved.audio_url = None
        resolved.duration_seconds = second.duration_seconds or resolved.duration_seconds
        resolved.estimated_size_bytes = second.estimated_size_bytes or resolved.estimated_size_bytes
        resolved.resolution_trace = second.resolution_trace
        return size_bytes


def _fallback_site(resolved: ResolvedVideo) -> str | None:
    if resolved.provider == "yt-dlp" and is_bilibili_url(resolved.source_url):
        return "bilibili"
    if resolved.provider == "miuistore":
        return "douyin"
    return None


def _fallback_download_failed_trace(resolved: ResolvedVideo, exc: BaseException) -> list[dict]:
    """The trace of a video the fallback found, its last step marked failed at download."""
    trace = list(resolved.resolution_trace or [])
    if trace:
        trace[-1] = {**{k: v for k, v in trace[-1].items() if k != "detail"}, "status": "failed",
                     "stage": "download", "reason": video_source_failure_reason(exc)}
    return trace


def _download_fallback_may_help(error: Exception) -> bool:
    text = str(error)
    if text.startswith(("磁盘空间不够", "链接视频过大", "视频时长过长")) or "试看片段" in text:
        return False
    return video_source_failure_reason(error) != "too_large"


def _download_resolved(
    resolved: ResolvedVideo,
    file_path: Path,
    on_progress: ProgressCallback | None,
    *,
    cookies_from_browser: str | None,
    cookie_use: CookieUse,
    cancellation_event: threading.Event | None,
) -> int:
    if resolved.provider == "yt-dlp":
        return download_yt_dlp_media(
            resolved.source_url,
            file_path,
            on_progress,
            duration_seconds=resolved.duration_seconds,
            estimated_size_bytes=resolved.estimated_size_bytes,
            cookies_from_browser=cookies_from_browser,
            cookie_use=cookie_use,
            **_cancellation_kwargs(cancellation_event),
        )
    if resolved.provider == "miuistore":
        return download_file(
            resolved.download_url,
            file_path,
            on_progress,
            allowed_host_suffixes=DOUYIN_MEDIA_HOST_SUFFIXES,
            **_cancellation_kwargs(cancellation_event),
        )
    return download_file(
        resolved.download_url,
        file_path,
        on_progress,
        referer=resolved.referer,
        **_cancellation_kwargs(cancellation_event),
    )


def download_video_source(
    input_text: str,
    *,
    title: str | None = None,
    video_dir: Path,
    on_progress: ProgressCallback | None = None,
    cookies_from_browser: str | None = None,
    duration_limit_seconds: float | None = None,
    cancellation_event: threading.Event | None = None,
    deliver: Callable[[Path], Path] | None = None,
    video_only: bool = False,
) -> SavedVideoSource:
    """Resolve and fetch a link into ``video_dir``.

    ``video_only`` fetches the video even when the source has captions: a
    download-only task wants the file itself, not a transcript of it.

    ``deliver`` takes the finished file and returns the task's own copy of it
    (see ``media_intake.adopt_source_file``). It runs under the same lock the
    download held, and once the copy is the same size the download in
    ``video_dir`` is removed, so a link's video is kept once, in its task.
    The returned ``file_path`` is then the task's copy.
    """
    _raise_if_cancelled(cancellation_event)
    normalized = (input_text or "").strip()
    if not normalized:
        raise ValueError("缺少视频分享文本或视频链接")
    if len(normalized) > 4000:
        raise ValueError("分享文本过长")

    video_dir.mkdir(parents=True, exist_ok=True)
    on_progress and on_progress(VideoSourceProgress(stage="resolving", message="正在解析分享链接", percent=8))
    resolved = resolve_video(
        normalized,
        cookies_from_browser,
        **_cancellation_kwargs(cancellation_event),
    )
    cookie_use = CookieUse(unreadable=resolved.cookies_unreadable)
    caption_source = None
    if resolved.provider == "yt-dlp" and not video_only:
        caption_source = captions_first_provider(
            resolved.source_url, None if cookie_use.unreadable else cookies_from_browser
        )
        if caption_source == "bilibili" and cookie_use.unreadable:
            caption_source = None
    media_type = "transcript" if caption_source else "video"
    extension = ".srt" if media_type == "transcript" else ".mp4"
    video_id, raw_title, display_title, filename = resolve_filename(resolved, title, extension=extension)
    file_path = video_dir / filename
    caption_failure_reason: str | None = None
    downloaded_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    with _exclusive_target(video_dir / video_id, cancellation_event):
        if _reusable_download(file_path):
            size_bytes = file_path.stat().st_size
            on_progress and on_progress(VideoSourceProgress(
                stage="downloading",
                message="本地已有视频文件",
                percent=100,
                loaded_bytes=size_bytes,
                total_bytes=size_bytes,
            ))
        else:
            # Captions come first when the source has them: no media download, no STT,
            # so the transcription cost for that task is zero. Any failure downgrades
            # to the media path below rather than failing the task.
            if media_type == "transcript":
                try:
                    size_bytes = download_source_captions(
                        resolved.source_url,
                        file_path,
                        on_progress,
                        provider=caption_source,
                        cookies_from_browser=cookies_from_browser,
                        cookie_use=cookie_use,
                        **_cancellation_kwargs(cancellation_event),
                    )
                except VideoSourceCancelled:
                    raise
                except Exception as exc:
                    caption_failure_reason = video_source_failure_reason(exc)
                    media_type = "video"
                    video_id, raw_title, display_title, filename = resolve_filename(resolved, title)
                    file_path = video_dir / filename

            if media_type == "video" and _reusable_download(file_path):
                size_bytes = file_path.stat().st_size
            elif media_type == "video":
                caption_label = CAPTION_UNAVAILABLE_LABELS.get(caption_source or "", "字幕")
                try:
                    _check_limits_before_download(
                        resolved, duration_limit_seconds=duration_limit_seconds, video_dir=video_dir,
                    )
                except Exception as limit_exc:
                    if resolved.main_failure:
                        limit_exc.resolution_trace = _fallback_download_failed_trace(resolved, limit_exc)  # type: ignore[attr-defined]
                    raise
                try:
                    size_bytes = _download_media(
                        resolved,
                        file_path,
                        on_progress,
                        cookies_from_browser=cookies_from_browser,
                        cookie_use=cookie_use,
                        cancellation_event=cancellation_event,
                        duration_limit_seconds=duration_limit_seconds,
                    )
                except VideoSourceCancelled:
                    raise
                except VideoSourceResolutionError as media_exc:
                    if caption_failure_reason:
                        raise VideoSourceResolutionError(
                            f"{caption_label}不可用，且原视频下载失败：{media_exc}", media_exc.resolution_trace
                        ) from media_exc
                    raise
                except Exception as media_exc:
                    if caption_failure_reason:
                        raise RuntimeError(
                            f"{caption_label}不可用，且原视频下载失败：{media_exc}"
                        ) from media_exc
                    raise
        if deliver is not None:
            file_path = _hand_over_download(file_path, deliver)

    _raise_if_cancelled(cancellation_event)
    resolution_trace = list(resolved.resolution_trace or [])
    for note in cookie_use.notes:
        if note not in resolution_trace:
            resolution_trace.insert(0, note)
    on_progress and on_progress(VideoSourceProgress(stage="saving", message="正在保存视频信息", percent=96))
    asset_strategy = build_asset_strategy(
        media_type=media_type,
        source_url=resolved.source_url,
        file_path=file_path,
        filename=filename,
        caption_failure_reason=caption_failure_reason,
        caption_source=caption_source,
    )
    metadata = {
        "provider": resolved.provider,
        "source_url": resolved.source_url,
        "download_url": resolved.download_url,
        "audio_url": resolved.audio_url,
        "referer": resolved.referer,
        "duration_seconds": resolved.duration_seconds,
        "estimated_size_bytes": resolved.estimated_size_bytes,
        "video_id": video_id,
        "raw_title": raw_title,
        "display_title": display_title,
        "title": display_title,
        "filename": filename,
        "file_path": str(file_path),
        "size_bytes": size_bytes,
        "downloaded_at": downloaded_at,
        "media_type": media_type,
        "asset_strategy": asset_strategy,
        "resolution_trace": resolution_trace,
    }
    # A delivered file sits in the task's folder, where a second ``source.*``
    # file would be taken for the recording; its details live on the task.
    metadata_path = "" if deliver is not None else str(write_json_metadata(file_path, metadata))
    write_source_info(video_dir, display_title, resolved.source_url)
    return SavedVideoSource(ok=True, metadata_path=metadata_path, **metadata)
