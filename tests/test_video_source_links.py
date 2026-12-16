"""Getting a video from a pasted link, as the user expects it to work.

Each test states the requirement it checks (found in live tests on
2026-10-08). Only the edges are faked: the yt-dlp child process, HTTP
responses, DNS, ffprobe and the third-party resolver.
"""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest

import backend.core.video_source as vs
import backend.core.link_submission as lvs
from backend.core.local_error_diagnostics import diagnose_error

BILIBILI = "https://www.bilibili.com/video/BV1N2pc6gErK"
YOUTUBE = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
DOUYIN = "https://www.douyin.com/video/7693194858911108367"
COOKIE_DB_ERROR = 'ERROR: could not find chrome cookies database in "/Users/x/Library/Application Support/Google/Chrome"'


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv("YT_DLP_COOKIES_FROM_BROWSER", raising=False)
    monkeypatch.delenv("YT_DLP_COOKIES_FILE", raising=False)
    monkeypatch.delenv("VIDEO_SOURCE_MAX_BYTES", raising=False)
    monkeypatch.setattr(vs, "browser_cookie_spec", lambda browser, _url: browser or None)
    monkeypatch.setattr(vs, "_pause_before_retry", lambda *_a, **_k: None)


def _info(url: str, **extra) -> str:
    info = {
        "id": "abc", "title": "演讲", "webpage_url": url, "duration": 120,
        "formats": [{"url": "https://media.example.com/v.mp4", "vcodec": "h264", "acodec": "aac", "ext": "mp4"}],
    }
    info.update(extra)
    return json.dumps(info)


class FakeYtDlp:
    """A yt-dlp stand-in: refuses any call carrying browser cookies when the
    store is unreadable, writes a file for downloads, prints JSON for dumps."""

    def __init__(self, *, cookies_unreadable=False, download_bytes=b"video", stdout_lines=(), fail_with=None):
        self.calls: list[list[str]] = []
        self.cookies_unreadable = cookies_unreadable
        self.download_bytes = download_bytes
        self.stdout_lines = stdout_lines
        self.fail_with = fail_with

    def __call__(self, args, *, timeout, cancellation_event=None, on_output_line=None, **_k):
        self.calls.append(list(args))
        if self.cookies_unreadable and "--cookies-from-browser" in args:
            return subprocess.CompletedProcess(args, 1, "", COOKIE_DB_ERROR)
        if self.fail_with:
            return subprocess.CompletedProcess(args, 1, "", self.fail_with)
        url = args[-1]
        if "--dump-single-json" in args:
            return subprocess.CompletedProcess(args, 0, _info(url), "")
        if "--write-subs" in args:
            template = Path(args[args.index("-o") + 1])
            (template.parent / "captions.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
            return subprocess.CompletedProcess(args, 0, "", "")
        for line in self.stdout_lines:
            if on_output_line:
                on_output_line(line)
        if self.download_bytes:
            template = Path(args[args.index("-o") + 1])
            (template.parent / "media.mp4").write_bytes(self.download_bytes)
        return subprocess.CompletedProcess(args, 0, "\n".join(self.stdout_lines), "")


# ── 1. an unreadable browser login never breaks a platform ──────────────────

@pytest.mark.parametrize("url", [BILIBILI, YOUTUBE])
def test_an_unreadable_browser_login_is_skipped_and_the_link_still_resolves(monkeypatch, url):
    """Requirement: with a browser login configured that macOS will not let us
    read, Bilibili and YouTube links still work, and the trace says the login
    was unreadable and the step ran without it."""
    fake = FakeYtDlp(cookies_unreadable=True)
    monkeypatch.setattr(vs, "_run_process", fake)

    resolved = vs.resolve_video(url, cookies_from_browser="chrome")

    assert resolved.provider == "yt-dlp"
    assert resolved.cookies_unreadable is True
    assert resolved.resolution_trace[0]["status"] == "unreadable"
    assert "--cookies-from-browser" in fake.calls[0] and "--cookies-from-browser" not in fake.calls[1]


def test_an_unreadable_browser_login_does_not_stop_the_media_download(monkeypatch, tmp_path):
    """Requirement: the download step also falls back to no login."""
    fake = FakeYtDlp(cookies_unreadable=True)
    monkeypatch.setattr(vs, "_run_process", fake)
    use = vs.CookieUse()

    size = vs.download_yt_dlp_media(BILIBILI, tmp_path / "v.mp4", cookies_from_browser="chrome", cookie_use=use)

    assert size == len(b"video") and (tmp_path / "v.mp4").is_file()
    assert use.unreadable and use.notes


def test_an_unreadable_browser_login_does_not_stop_captions(monkeypatch, tmp_path):
    fake = FakeYtDlp(cookies_unreadable=True)
    monkeypatch.setattr(vs, "_run_process", fake)

    vs.download_source_captions(YOUTUBE, tmp_path / "c.srt", cookies_from_browser="chrome")

    assert (tmp_path / "c.srt").read_text().startswith("1")


# ── 2. Bilibili and YouTube media come through yt-dlp, capped at 720p ──────

@pytest.mark.parametrize("url", [BILIBILI, YOUTUBE])
def test_bilibili_and_youtube_media_are_downloaded_by_yt_dlp_at_720p(monkeypatch, tmp_path, url):
    """Requirement: the media is fetched by yt-dlp with a transcription-sized
    format and merged by it, never by our own downloader on PCDN addresses."""
    fake = FakeYtDlp()
    monkeypatch.setattr(vs, "_run_process", fake)
    monkeypatch.setattr(vs, "captions_first_provider", lambda *_a, **_k: None)
    monkeypatch.setattr(vs, "_reusable_download", lambda path: False)
    monkeypatch.setattr(vs, "download_file", lambda *_a, **_k: pytest.fail("own downloader used"))

    saved = vs.download_video_source(url, video_dir=tmp_path)

    download_call = fake.calls[-1]
    assert download_call[download_call.index("-f") + 1] == vs.CAPPED_FORMAT
    assert "--merge-output-format" in download_call
    assert Path(saved.file_path).read_bytes() == b"video"


def test_progress_text_never_names_bilibili_for_youtube_nor_sends_a_douyin_referer():
    assert vs.download_referer_for_url("https://rr5---sn-a5.googlevideo.com/videoplayback") is None
    assert vs.download_referer_for_url("https://example.com/talk.mp4") is None
    assert vs.download_referer_for_url("https://v5.douyinvod.com/x") == "https://www.douyin.com/"
    assert not hasattr(vs, "merge_media_parts")


# ── 3. Douyin's CDN may hand the file to another public host ────────────────

def _dns(monkeypatch, address):
    monkeypatch.setattr(vs.socket, "getaddrinfo", lambda *_a, **_k: [(None, None, None, None, (address, 0))])


def test_a_douyin_media_redirect_to_a_partner_cdn_is_followed(monkeypatch):
    """Requirement: a download that starts on a Douyin media host follows a
    redirect to any public host (seen: *.pkoplink.com)."""
    _dns(monkeypatch, "8.8.8.8")
    handler = vs.PublicHTTPRedirectHandler(vs.DOUYIN_MEDIA_HOST_SUFFIXES, any_public_host=True)
    req = urllib.request.Request("https://v5-se.douyinvod.com/x")

    new = handler.redirect_request(req, None, 302, "Found", {}, "https://1rjsj6o7ry5oc.v1d.pkoplink.com/a/video")

    assert new is not None and "pkoplink.com" in new.full_url


def test_a_douyin_media_redirect_still_refuses_private_addresses_on_any_port(monkeypatch):
    _dns(monkeypatch, "10.0.0.5")
    handler = vs.PublicHTTPRedirectHandler(vs.DOUYIN_MEDIA_HOST_SUFFIXES, any_public_host=True)
    req = urllib.request.Request("https://v5-se.douyinvod.com/x")
    with pytest.raises(ValueError):
        handler.redirect_request(req, None, 302, "Found", {}, "https://cdn.pkoplink.com/a")
    with pytest.raises(ValueError):
        handler.redirect_request(req, None, 302, "Found", {}, "https://cdn.pkoplink.com:8443/a")


def test_a_douyin_download_on_another_port_is_followed(monkeypatch):
    """Seven Douyin links failed on 2026-12-08/09 with 只允许使用公网 HTTP/HTTPS
    端口: a download from a Douyin media host, or its redirect, on a public
    address goes through whatever the port."""
    _dns(monkeypatch, "8.8.8.8")
    handler = vs.PublicHTTPRedirectHandler(vs.DOUYIN_MEDIA_HOST_SUFFIXES, any_public_host=True)
    req = urllib.request.Request("https://v5-se.douyinvod.com/x")
    new = handler.redirect_request(req, None, 302, "Found", {}, "https://cdn.pkoplink.com:8443/a")
    assert new is not None and new.full_url.endswith(":8443/a")
    vs.validate_public_http_url("https://v5-se.douyinvod.com:8080/x", allowed_host_suffixes=vs.DOUYIN_MEDIA_HOST_SUFFIXES, allow_any_port=True)


def test_other_links_still_refuse_another_port_and_say_which(monkeypatch):
    _dns(monkeypatch, "8.8.8.8")
    with pytest.raises(ValueError, match="example.com:8443"):
        vs.validate_public_http_url("https://example.com:8443/a")
    handler = vs.PublicHTTPRedirectHandler(vs.BILIBILI_MEDIA_HOST_SUFFIXES)
    with pytest.raises(ValueError):
        handler.redirect_request(urllib.request.Request("https://x.bilivideo.com/a"), None, 302, "Found", {}, "https://y.bilivideo.com:8443/a")


def test_a_douyin_download_asks_for_the_open_redirect_policy(monkeypatch, tmp_path):
    seen = {}

    class Response(io.BytesIO):
        headers = {"content-length": "5"}

    def fake_open(request, **kwargs):
        seen.update(kwargs)
        return Response(b"video")

    monkeypatch.setattr(vs, "open_public_http_url", fake_open)
    vs.download_file("https://v5.douyinvod.com/x", tmp_path / "v.mp4")
    assert seen["redirect_to_any_public_host"] is True


def test_a_direct_download_bigger_than_the_free_disk_is_refused_before_writing(monkeypatch, tmp_path):
    """Requirement (2026-10-14): with no size limit, a direct or Douyin link is
    refused when its reported size would fill the disk, before anything is written."""

    class Response(io.BytesIO):
        headers = {"content-length": str(40 * 1024 ** 3)}

    monkeypatch.setattr(vs, "open_public_http_url", lambda *_a, **_k: Response(b"video"))
    monkeypatch.setattr(vs.shutil, "disk_usage", lambda _p: type("U", (), {"free": 10 * 1024 ** 3})())
    with pytest.raises(RuntimeError, match="磁盘空间不够"):
        vs.download_file("https://example.com/talk.mp4", tmp_path / "talk.mp4")
    assert list(tmp_path.iterdir()) == []


# ── 4. a Bilibili preview is not a success ──────────────────────────────────

def test_a_bilibili_members_only_video_that_yields_a_preview_fails_clearly(monkeypatch, tmp_path):
    """Requirement: when only a few minutes of a paid video come down, the task
    fails with 会员/付费内容，只能拿到试看片段, and nothing is kept."""
    monkeypatch.setattr(vs, "_run_process", FakeYtDlp())
    monkeypatch.setattr(vs, "_probe_duration_seconds", lambda _p: 180.0)

    with pytest.raises(RuntimeError) as caught:
        vs.download_yt_dlp_media(BILIBILI, tmp_path / "v.mp4", duration_seconds=628.0)

    assert "会员/付费内容，只能拿到试看片段" in str(caught.value)
    assert list(tmp_path.iterdir()) == []
    assert diagnose_error(caught.value)["retryable"] is False


def test_a_bilibili_full_download_is_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(vs, "_run_process", FakeYtDlp())
    monkeypatch.setattr(vs, "_probe_duration_seconds", lambda _p: 627.0)
    vs.download_yt_dlp_media(BILIBILI, tmp_path / "v.mp4", duration_seconds=628.0)
    assert (tmp_path / "v.mp4").is_file()


# ── 5. the message names the actual cause ──────────────────────────────────

def test_a_douyin_image_post_link_is_refused_before_any_download(monkeypatch):
    fake = FakeYtDlp()
    monkeypatch.setattr(vs, "_run_process", fake)
    with pytest.raises(vs.VideoSourceResolutionError, match="图文作品没有可转写的音视频"):
        vs.resolve_video("https://www.douyin.com/note/7542136767090117942")
    assert fake.calls == []


def test_douyin_with_no_media_says_image_post_deleted_or_private_not_login(monkeypatch):
    """Requirement: an unreadable login is not blamed when the third-party
    resolver (which needs no login) also finds no video."""
    monkeypatch.setattr(vs, "_run_process", FakeYtDlp(cookies_unreadable=True, fail_with="ERROR: Fresh cookies are needed"))
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (None, "no_downloadable_media"))

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(DOUYIN, cookies_from_browser="chrome")

    message = str(caught.value)
    assert "图文" in message and "删除" in message and "私密" in message
    assert "读不到" not in message
    assert vs._run_process.calls == []


@pytest.mark.parametrize("stderr,expected", [
    ("ERROR: [youtube] x: Sign in to confirm you’re not a bot. Use --cookies-from-browser or --cookies", "不是机器人"),
    ("ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for some users.", "年龄限制"),
    ("ERROR: [youtube] x: Private video. Sign in if you've been granted access to this video", "私享"),
    ("ERROR: [youtube] x: Video unavailable. This video has been removed by the uploader", "已删除"),
])
def test_youtube_failures_name_their_cause(monkeypatch, stderr, expected):
    monkeypatch.setattr(vs, "_run_process", FakeYtDlp(fail_with=stderr))
    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(YOUTUBE)
    assert expected in str(caught.value)
    assert "重试一次" not in diagnose_error(caught.value)["next_action"]


def test_bilibili_only_asks_for_a_login_when_the_login_is_the_problem(monkeypatch):
    monkeypatch.setattr(vs, "_run_process", FakeYtDlp(fail_with="ERROR: [BiliBili] x: This video may be deleted or geo-restricted."))
    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(BILIBILI)
    assert "需要登录" not in str(caught.value) and "删除" in str(caught.value)


def test_bilibili_with_an_unreadable_login_is_not_told_to_turn_the_login_on(monkeypatch):
    monkeypatch.setattr(vs, "_run_process", FakeYtDlp(cookies_unreadable=True, fail_with="ERROR: HTTP Error 403: Forbidden"))
    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(BILIBILI, cookies_from_browser="chrome")
    assert "读不到 Chrome" in str(caught.value)


@pytest.mark.parametrize("raw", [
    "ERROR: [Douyin] 1: Fresh cookies (not necessarily logged in) are needed",
    "视频链接只允许使用公网 HTTP/HTTPS 端口",
    vs.link_too_large_message(900 * 1024 * 1024, 600 * 1024 * 1024),
])
def test_failures_that_a_retry_cannot_fix_do_not_suggest_one(raw):
    diagnosis = diagnose_error(raw)
    assert diagnosis["code"] != "unknown_error"
    assert "重试一次" not in diagnosis["next_action"] and diagnosis["retryable"] is False


# ── 6. finding the link in share text ───────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("看看【作品】 https://v.douyin.com/XRII7O_AcDI/复制此链接，打开Dou音搜索", "https://v.douyin.com/XRII7O_AcDI/"),
    ("复制打开抖音 v.douyin.com/W84jeWwrjEw/ Mww:/", "https://v.douyin.com/W84jeWwrjEw/"),
    ("【标题】 b23.tv/abc123", "https://b23.tv/abc123"),
    ("https://bili2233.cn/xyz。", "https://bili2233.cn/xyz"),
    ("店铺 https://shop.example.com/a 视频 https://www.bilibili.com/video/BV1x", "https://www.bilibili.com/video/BV1x"),
    # The share code glued onto the link with no space (2026-10-18): the
    # resolver answered the whole string with HTTP 500.
    ("面试互联网大厂必备的三种思维 # 大学生# 找工作... https://v.douyin.com/j0V--oroiqw/11/08:0pmD@h.bNZMw:/",
     "https://v.douyin.com/j0V--oroiqw/"),
    ("https://b23.tv/abc123/xyz:/", "https://b23.tv/abc123/"),
    # Full page links keep their path.
    ("https://www.bilibili.com/video/BV1GJ411x7h7/?p=2", "https://www.bilibili.com/video/BV1GJ411x7h7/?p=2"),
])
def test_the_link_is_found_whole_and_alone(text, expected):
    assert vs.extract_first_url(text) == expected


def test_iesdouyin_and_bili2233_are_recognised():
    assert vs.is_douyin_url("https://www.iesdouyin.com/share/video/7693842253651518287/")
    assert vs.normalize_douyin_url("https://www.iesdouyin.com/share/video/7693842253651518287/") == (
        "https://www.douyin.com/video/7693842253651518287"
    )
    assert vs.is_bilibili_url("https://bili2233.cn/xyz")


def _submit(monkeypatch, text):
    monkeypatch.setattr(lvs, "claim_task_id", lambda *a, **k: "t-1")
    monkeypatch.setattr(lvs, "log_event", lambda **v: None)
    monkeypatch.setattr(lvs, "upsert_job", lambda **v: None)
    monkeypatch.setattr(lvs, "get_preference", lambda name: None)

    async def fake_start(**_k):
        return None

    monkeypatch.setattr(lvs, "_start_behind_queue", fake_start)
    return asyncio.run(lvs.submit_video_source_job(input_text=text, title="", raw_options={}, client_id="c"))


def test_several_links_are_flagged_and_the_full_link_is_stored(monkeypatch):
    """Requirement: one link is processed, the response says the others were
    ignored, and the whole link is stored for retries."""
    long_text = "x" * 300 + " https://www.youtube.com/watch?v=a https://www.youtube.com/watch?v=b"
    job = _submit(monkeypatch, long_text)
    assert job["extra_urls_ignored"] is True and job["warning"]
    assert job["metadata"]["video_source_url"] == "https://www.youtube.com/watch?v=a"

    job = _submit(monkeypatch, "https://www.youtube.com/watch?v=a")
    assert job["extra_urls_ignored"] is False and "warning" not in job


# ── 7. half-written files are never reused, concurrent copies never clash ──

def test_an_interrupted_download_leaves_nothing_behind(monkeypatch, tmp_path):
    class Broken(io.BytesIO):
        headers = {"content-length": "100"}

    monkeypatch.setattr(vs, "open_public_http_url", lambda *_a, **_k: Broken(b"short"))
    with pytest.raises(RuntimeError):
        vs.download_file("https://example.com/talk.mp4", tmp_path / "talk.mp4")
    assert list(tmp_path.iterdir()) == []


def test_a_damaged_earlier_download_is_fetched_again(monkeypatch, tmp_path):
    from backend.core import media_preflight

    target = tmp_path / "v.mp4"
    target.write_bytes(b"truncated")

    def reject(_path):
        raise media_preflight.MediaPreflightError("media_container_unreadable", "媒体文件无法读取")

    monkeypatch.setattr(media_preflight, "preflight_media_file", reject)
    assert vs._reusable_download(target) is False
    assert not target.exists()


def test_two_submissions_of_one_link_download_it_once(monkeypatch, tmp_path):
    resolved = vs.ResolvedVideo(provider="direct", source_url="https://example.com/talk.mp4",
                                download_url="https://example.com/talk.mp4", video_id="talk1")
    monkeypatch.setattr(vs, "resolve_video", lambda *_a, **_k: vs.ResolvedVideo(**vars(resolved)))
    downloads = []

    def slow_download(_resolved, file_path, *_a, **_k):
        downloads.append(file_path)
        time.sleep(0.3)
        file_path.write_bytes(b"video")
        return 5

    monkeypatch.setattr(vs, "_download_media", slow_download)
    monkeypatch.setattr(vs, "_reusable_download", lambda path: path.is_file())
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        vs.download_video_source("https://example.com/talk.mp4", video_dir=tmp_path))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(downloads) == 1 and len(results) == 2
    assert results[0].file_path == results[1].file_path


# ── 9. size and length are checked before downloading ──────────────────────

def test_a_link_has_no_size_limit_unless_one_is_set(monkeypatch):
    """Requirement (2026-10-14): a three-hour lecture link is not refused for its
    size; VIDEO_SOURCE_MAX_BYTES still sets a limit."""
    monkeypatch.delenv("VIDEO_SOURCE_MAX_BYTES", raising=False)
    monkeypatch.setenv("FLUENTFLOW_MAX_UPLOAD_MB", "2048")
    assert vs.max_video_bytes() is None
    monkeypatch.setenv("VIDEO_SOURCE_MAX_BYTES", str(100 * 1024 * 1024))
    assert vs.max_video_bytes() == 100 * 1024 * 1024


def test_a_link_bigger_than_the_free_disk_is_refused_before_downloading(monkeypatch, tmp_path):
    monkeypatch.setattr(vs, "resolve_video", lambda *_a, **_k: vs.ResolvedVideo(
        provider="yt-dlp", source_url=YOUTUBE, download_url="x", estimated_size_bytes=3 * 1024 ** 3))
    monkeypatch.setattr(vs, "captions_first_provider", lambda *_a, **_k: None)
    monkeypatch.setattr(vs, "_download_media", lambda *_a, **_k: pytest.fail("downloaded anyway"))
    monkeypatch.setattr(vs.shutil, "disk_usage", lambda _p: type("U", (), {"free": 4 * 1024 ** 3})())

    with pytest.raises(RuntimeError, match="磁盘空间不够"):
        vs.download_video_source(YOUTUBE, video_dir=tmp_path)


def test_a_link_known_to_be_too_large_is_refused_before_downloading(monkeypatch, tmp_path):
    monkeypatch.setenv("VIDEO_SOURCE_MAX_BYTES", str(100 * 1024 * 1024))
    monkeypatch.setattr(vs, "resolve_video", lambda *_a, **_k: vs.ResolvedVideo(
        provider="yt-dlp", source_url=YOUTUBE, download_url="x", estimated_size_bytes=300 * 1024 * 1024))
    monkeypatch.setattr(vs, "captions_first_provider", lambda *_a, **_k: None)
    monkeypatch.setattr(vs, "_download_media", lambda *_a, **_k: pytest.fail("downloaded anyway"))

    with pytest.raises(RuntimeError) as caught:
        vs.download_video_source(YOUTUBE, video_dir=tmp_path)

    message = str(caught.value)
    assert "300 MB" in message and "100 MB" in message and "先下载到本机" in message


def test_a_link_known_to_be_too_long_is_refused_before_downloading(monkeypatch, tmp_path):
    monkeypatch.setattr(vs, "resolve_video", lambda *_a, **_k: vs.ResolvedVideo(
        provider="yt-dlp", source_url=YOUTUBE, download_url="x", duration_seconds=7200))
    monkeypatch.setattr(vs, "captions_first_provider", lambda *_a, **_k: None)
    monkeypatch.setattr(vs, "_download_media", lambda *_a, **_k: pytest.fail("downloaded anyway"))
    with pytest.raises(RuntimeError, match="时长过长"):
        vs.download_video_source(YOUTUBE, video_dir=tmp_path, duration_limit_seconds=3600)


def test_yt_dlp_refusing_a_large_file_reports_the_size_not_a_missing_file(monkeypatch, tmp_path):
    line = "[download] File is larger than max-filesize (900000000 bytes > 600000000 bytes). Aborting."
    monkeypatch.setenv("VIDEO_SOURCE_MAX_BYTES", "600000000")  # yt-dlp is only told a limit when one is set
    monkeypatch.setattr(vs, "_run_process", FakeYtDlp(download_bytes=b"", stdout_lines=[line]))
    with pytest.raises(RuntimeError) as caught:
        vs.download_yt_dlp_media(YOUTUBE, tmp_path / "v.mp4")
    assert "链接视频过大" in str(caught.value) and "没有写出" not in str(caught.value)


# ── 10. at most two link downloads at a time ────────────────────────────────

def test_no_more_than_two_links_download_at_once(monkeypatch):
    state = {"now": 0, "peak": 0}
    lock = threading.Lock()
    release = threading.Event()

    def download(*_a, **_k):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        # Held until the test has looked: with a fixed short download the five
        # tasks, which now reach the download a few step writes apart
        # (decision 8.30), no longer met inside one another's wait.
        release.wait(30)
        with lock:
            state["now"] -= 1
        raise RuntimeError("stop here")

    monkeypatch.setattr(lvs, "download_video_source", download)
    monkeypatch.setattr(lvs, "upsert_job", lambda **_k: None)
    monkeypatch.setattr(lvs, "log_event", lambda **_k: None)
    monkeypatch.setattr(lvs, "get_preference", lambda _n: None)

    async def publish(*_a, **_k):
        return None

    monkeypatch.setattr(lvs.JOB_EVENTS, "publish", publish)

    async def scenario():
        from backend.core.local_entry_guards import CancellationGate

        jobs = [
            asyncio.ensure_future(lvs._download_then_process(
                task_id=f"t{i}", input_text=YOUTUBE, title=None, options={},
                client_id="c", gate=CancellationGate(), route="/r", previous=None, done=asyncio.Event(),
            ))
            for i in range(5)
        ]
        try:
            for _ in range(3000):
                if state["peak"] >= 2:
                    break
                await asyncio.sleep(0.01)
            # Three more want in; a moment for a third to slip through if the
            # limit were gone.
            for _ in range(50):
                await asyncio.sleep(0.01)
            assert state["peak"] == 2
        finally:
            release.set()
            await asyncio.gather(*jobs, return_exceptions=True)

    asyncio.run(scenario())


# ── 11. download progress moves ─────────────────────────────────────────────

def test_yt_dlp_download_reports_percent(monkeypatch, tmp_path):
    lines = [f"{vs._PROGRESS_PREFIX} {n} 1000 NA" for n in (100, 500, 1000)]
    fake = FakeYtDlp(stdout_lines=lines)
    monkeypatch.setattr(vs, "_run_process", fake)
    reports = []

    vs.download_yt_dlp_media(YOUTUBE, tmp_path / "v.mp4", reports.append)

    percents = [r.percent for r in reports if r.percent is not None]
    assert percents[:3] == [10, 50, 99] and percents[-1] == 100
    assert "--progress-template" in fake.calls[0]


# ── 12. retrying a link task fetches the link again ─────────────────────────

# A link no other test submits: the retry goes through the real duplicate check,
# and a task some other test left queued for a shared link would answer instead.
_RETRIED_LINK = "https://www.douyin.com/video/7600000000000000001"


def _link_job_submitted_with_old_settings() -> dict:
    """A Douyin task first submitted with Chrome's login, which then failed
    while downloading."""
    return {"task_id": "old", "status": "failed", "source_type": "video_link", "metadata": {
        "video_source_url": _RETRIED_LINK,
        "video_source_input_preview": "cut",
        "queue_options": {"cookies_from_browser": "chrome", "note_mode": "auto"},
    }}


def _retry_with_preferences(monkeypatch, preferences: dict) -> dict:
    """Retry the old link task through the real submit path and answer how the
    download would have been made."""
    import backend.routers.local_processing as lp
    from backend.core import task_flow as tf, task_queue as tq, task_submission as ts  # noqa: F401
    from backend.core import job_store

    job = _link_job_submitted_with_old_settings()
    monkeypatch.setattr(lp, "get_job", lambda task_id, client_id=None: job if task_id == "old" else job_store.get_job(task_id, client_id=client_id))
    monkeypatch.setattr(ts, "get_job", lp.get_job)
    monkeypatch.setattr(ts, "find_source_file", lambda _t: None)
    monkeypatch.setattr(lvs, "get_preference", lambda name: preferences.get(name))
    fetched: dict = {}

    async def run_job(**kwargs):
        fetched.update(kwargs)
        fetched["cookies_browser"] = lvs._video_cookies_browser(kwargs["options"])

    async def start(**kwargs):
        await kwargs["chained_worker"](None, asyncio.Event())

    monkeypatch.setattr(lvs, "_run_local_video_source_job", run_job)
    monkeypatch.setattr(lvs, "_start_behind_queue", start)

    result = asyncio.run(ts.retry_task("old", client_id="c", local_caller=True))
    assert result["source_task_id"] == "old" and result["task_id"] != "old"
    # Nothing ran it, so it would stay queued and answer the next retry as an
    # active duplicate of the same link.
    job_store.delete_jobs([result["task_id"]], client_id="c")
    return fetched


def test_retrying_a_link_task_that_never_downloaded_submits_the_link_again(monkeypatch):
    fetched = _retry_with_preferences(monkeypatch, {})

    assert fetched["input_text"] == _RETRIED_LINK
    assert fetched["options"]["note_mode"] == "auto", "the note settings still carry over"


def test_a_retry_reads_the_browser_login_the_user_chose_now(monkeypatch):
    fetched = _retry_with_preferences(monkeypatch, {"video_cookies_browser": "safari"})

    assert "cookies_from_browser" not in fetched["options"]
    assert fetched["cookies_browser"] == "safari"


# ── 13. small things ────────────────────────────────────────────────────────

def test_douyin_titles_lose_their_hashtag_tail():
    assert vs.strip_hashtags("周末做饭 #美食 #日常vlog") == "周末做饭"
    assert vs.strip_hashtags("#美食 #日常") == "美食 日常"


def test_a_direct_link_is_titled_by_its_file_name():
    resolved = vs.resolve_direct_video("https://example.com/files/%E8%AE%B2%E5%BA%A7.mp4")
    assert resolved.title == "讲座"


def test_the_browser_login_preference_round_trips_as_a_name(monkeypatch, tmp_path):
    """Requirement: POST /preferences {"video_cookies_browser": "chrome"} is
    stored as the browser name, and a link task without its own choice uses the remembered browser."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import backend.routers.local_system as local_system
    from backend.core.local_config import load_preferences, save_preferences

    path = tmp_path / "config.json"
    monkeypatch.setattr(local_system, "load_preferences", lambda: load_preferences(path))
    monkeypatch.setattr(local_system, "save_preferences", lambda patch: save_preferences(patch, path))
    app = FastAPI()
    app.include_router(local_system.router)
    client = TestClient(app)

    saved = client.post("/preferences", json={"video_cookies_browser": "Chrome"})
    assert saved.json()["preferences"] == {"video_cookies_browser": "chrome"}
    assert client.post("/preferences", json={"video_cookies_browser": "netscape"}).status_code == 400
    cleared = client.post("/preferences", json={"video_cookies_browser": ""})
    assert "video_cookies_browser" not in cleared.json()["preferences"]

    monkeypatch.setattr(lvs, "get_preference", lambda name: "safari" if name == "video_cookies_browser" else None)
    assert lvs._video_cookies_browser({}) == "safari"
    assert lvs._video_cookies_browser({"cookies_from_browser": "firefox"}) == "firefox"


def test_a_youtube_link_is_downloaded_as_video_by_default(monkeypatch):
    """Owner, 2026-10-15: captions alone left no video, so no picture for the
    note, nothing to cut and no original to keep. Captions first only when
    asked for."""
    from backend.core import video_source

    monkeypatch.delenv(video_source.CAPTIONS_FIRST_ENV, raising=False)
    assert video_source.captions_first_provider("https://youtu.be/abc") is None
    monkeypatch.setenv(video_source.CAPTIONS_FIRST_ENV, "1")
    assert video_source.captions_first_provider("https://youtu.be/abc") == "youtube"


@pytest.mark.parametrize("warning,code", [
    ("WARNING: cannot decrypt v10 cookies: no key found", "video_cookies_unreadable"),
    ("WARNING: find-generic-password failed", "video_cookies_unreadable"),
    ("", "youtube_bot_check"),
])
def test_youtube_login_and_verification_are_distinct(monkeypatch, warning, code):
    # A long help link used to push the decryption warning out of the saved tail.
    failure = warning + "\nERROR: Sign in to confirm you're not a bot. --cookies " + "x" * 500
    runner = FakeYtDlp(fail_with=failure)
    monkeypatch.setattr(vs, "_run_process", runner)
    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(YOUTUBE, cookies_from_browser="edge")
    assert diagnose_error(caught.value)["code"] == code
    assert "--cookies-from-browser" in runner.calls[0]
    assert "youtube:player_client=android" not in runner.calls[0]


def test_verification_only_opens_canonical_youtube_when_enabled(monkeypatch):
    from backend.core import youtube_verification as verify
    opened = []
    monkeypatch.setattr(verify, "_open_video", lambda url, browser: opened.append((url, browser)))
    url = "https://youtu.be/jNQXAC9IVRw?si=discard"
    monkeypatch.setattr(verify, "get_preference", lambda name: None)
    verify.offer(url, "edge")
    assert not opened
    monkeypatch.setattr(verify, "get_preference", lambda name: True)
    for bad in ["https://notyoutube.com/watch?v=jNQXAC9IVRw", "https://youtube.com/redirect?q=bad",
                "https://youtu.be@bad.example/jNQXAC9IVRw", "https://youtu.be/invalid"]:
        verify.offer(bad, "edge")
    verify.offer(url, "edge")
    assert opened == [(YOUTUBE, "edge")]


@pytest.mark.parametrize("unreadable", [True, False])
def test_youtube_bot_check_during_download(monkeypatch, tmp_path, unreadable):
    runner = FakeYtDlp(fail_with="ERROR: [youtube] Sign in to confirm you're not a bot")
    monkeypatch.setattr(vs, "_run_process", runner)
    with pytest.raises(RuntimeError) as caught:
        vs.download_yt_dlp_media(YOUTUBE, tmp_path / "v.mp4", cookies_from_browser="edge",
                                 cookie_use=vs.CookieUse(unreadable=unreadable))
    expected = "video_cookies_unreadable" if unreadable else "youtube_bot_check"
    assert diagnose_error(caught.value)["code"] == expected
