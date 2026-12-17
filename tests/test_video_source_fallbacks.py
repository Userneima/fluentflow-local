"""The second way to fetch a Bilibili or Douyin link, as the user expects it.

Requirements (task card 2026-12-17 下载备用路径):
- a link the main path fails on is fetched the second way, and the task's
  trace says which way it came;
- when the second way fails too, the user hears the main path's message, as
  before;
- a link the main path fetches never touches the second way.

Only the edges are faked: the yt-dlp child, the third-party resolver, HTTP
responses and DNS. The real fallback functions are taken at import, before
``conftest.no_download_fallback_lookup`` replaces them for every other test.
"""

from __future__ import annotations

import io
import json
import subprocess
import urllib.parse

import pytest

import backend.core.video_source as vs
import backend.core.video_source_fallbacks as fallbacks

REAL_BILIBILI = fallbacks.resolve_bilibili_api
REAL_DOUYIN = fallbacks.resolve_douyin_share_page

BILIBILI = "https://www.bilibili.com/video/BV1N2pc6gErK"
DOUYIN = "https://www.douyin.com/video/7693842253651518287"
BILI_MEDIA = "https://upos-sz-mirrorcosov.bilivideo.com/upgcxcode/1/2/3-1-192.mp4?e=x"
DOUYIN_PLAY_WM = "https://aweme.snssdk.com/aweme/v1/playwm/?line=0&ratio=720p&video_id=v0d00fg"


class Response(io.BytesIO):
    def __init__(self, body: bytes):
        super().__init__(body)
        self.headers = {"content-length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class FakeSites:
    """Bilibili's API, Douyin's share page and both media hosts, answering
    as they did on 2026-12-17; every request is recorded."""

    def __init__(self, *, view=None, play=None, share_item=None, share_html=None):
        self.requests: list[tuple[str, dict]] = []
        self.view = view if view is not None else {
            "code": 0,
            "data": {"bvid": "BV1N2pc6gErK", "title": "梗指南", "cid": 11, "duration": 126, "pic": "https://i0.hdslb.com/p.jpg",
                     "pages": [{"cid": 11, "duration": 126, "part": "一"}]},
        }
        self.play = play if play is not None else {
            "code": 0, "data": {"durl": [{"url": BILI_MEDIA, "length": 126000, "size": 5, "backup_url": []}]},
        }
        item = share_item if share_item is not None else {
            "aweme_type": 4, "desc": "拌饭 #美食", "images": None,
            "video": {"duration": 68200, "play_addr": {"url_list": [DOUYIN_PLAY_WM]}, "cover": {"url_list": ["https://p3.douyinpic.com/c.jpg"]}},
        }
        router = {"loaderData": {"video_(id)/page": {"videoInfoRes": {"status_code": 0, "item_list": [item] if item else []}}}}
        self.share_html = share_html if share_html is not None else (
            f"<html><script>window._ROUTER_DATA = {json.dumps(router, ensure_ascii=False)}</script></html>"
        )

    def __call__(self, request, *, timeout, **_k):
        url = request.full_url if hasattr(request, "full_url") else request
        headers = dict(request.header_items()) if hasattr(request, "header_items") else {}
        self.requests.append((url, headers))
        path = urllib.parse.urlparse(url).path
        if path.endswith("/finger/spi"):
            return Response(json.dumps({"code": 0, "data": {"b_3": "B3", "b_4": "B4"}}).encode())
        if path.endswith("/web-interface/view"):
            return Response(json.dumps(self.view).encode())
        if path.endswith("/player/playurl"):
            return Response(json.dumps(self.play).encode())
        if "iesdouyin.com/share/video/" in url:
            return Response(self.share_html.encode())
        if url.startswith(("https://upos-", "https://aweme.snssdk.com/")):
            return Response(b"video")
        raise AssertionError(f"unexpected request {url}")

    def urls(self, part: str) -> list[str]:
        return [url for url, _h in self.requests if part in url]


@pytest.fixture
def sites(monkeypatch):
    monkeypatch.setattr(fallbacks, "resolve_bilibili_api", REAL_BILIBILI)
    monkeypatch.setattr(fallbacks, "resolve_douyin_share_page", REAL_DOUYIN)
    monkeypatch.setattr(vs.socket, "getaddrinfo", lambda *_a, **_k: [(None, None, None, None, ("8.8.8.8", 0))])
    monkeypatch.setattr(vs, "_pause_before_retry", lambda *_a, **_k: None)
    monkeypatch.delenv("YT_DLP_COOKIES_FROM_BROWSER", raising=False)
    monkeypatch.delenv("VIDEO_SOURCE_MAX_BYTES", raising=False)
    fake = FakeSites()
    monkeypatch.setattr(vs, "open_public_http_url", fake)
    return fake


def _yt_dlp_fails(monkeypatch, stderr="ERROR: [BiliBili] x: Unable to download webpage: HTTP Error 412: Precondition Failed"):
    calls = []

    def run(args, **_k):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 1, "", stderr)

    monkeypatch.setattr(vs, "_run_process", run)
    return calls


# ---- Bilibili --------------------------------------------------------------


def test_a_bilibili_link_yt_dlp_is_refused_on_comes_through_the_api(monkeypatch, sites, tmp_path):
    """Measured 2026-12-17: yt-dlp got HTTP 412 on every Bilibili page without
    a login while the API returned the video."""
    _yt_dlp_fails(monkeypatch)

    saved = vs.download_video_source(BILIBILI, video_dir=tmp_path)

    assert saved.provider == fallbacks.BILIBILI_PROVIDER
    assert (tmp_path / saved.filename).read_bytes() == b"video" or saved.size_bytes == 5
    assert [step["provider"] for step in saved.resolution_trace] == ["yt-dlp", fallbacks.BILIBILI_PROVIDER]
    assert saved.resolution_trace[0]["status"] == "failed"
    assert saved.resolution_trace[1] == {
        "provider": fallbacks.BILIBILI_PROVIDER, "status": "selected", "path": "fallback", "detail": fallbacks.FALLBACK_NOTE,
    }
    # The API wants the visitor cookie and Bilibili's Referer; the media host its Referer.
    view_headers = next(h for url, h in sites.requests if "/web-interface/view" in url)
    assert view_headers.get("Cookie") == "buvid3=B3; buvid4=B4"
    assert view_headers.get("Referer") == "https://www.bilibili.com/"
    media_headers = next(h for url, h in sites.requests if url == BILI_MEDIA)
    assert media_headers.get("Referer") == "https://www.bilibili.com/"
    # 720p, one mp4 with sound.
    play = urllib.parse.parse_qs(urllib.parse.urlparse(sites.urls("/player/playurl")[0]).query)
    assert play["qn"] == ["64"] and play["fnval"] == ["1"] and play["cid"] == ["11"]


def test_a_bilibili_link_yt_dlp_fetches_never_asks_the_api(monkeypatch, sites):
    def run(args, **_k):
        info = {"id": "BV1N2pc6gErK", "title": "梗", "webpage_url": BILIBILI, "duration": 126,
                "formats": [{"url": BILI_MEDIA, "vcodec": "h264", "acodec": "aac", "ext": "mp4"}]}
        return subprocess.CompletedProcess(args, 0, json.dumps(info), "")

    monkeypatch.setattr(vs, "_run_process", run)

    resolved = vs.resolve_video(BILIBILI)

    assert resolved.provider == "yt-dlp"
    assert resolved.resolution_trace == [{"provider": "yt-dlp", "status": "selected", "path": "main"}]
    assert sites.requests == []


def test_when_the_api_fails_too_the_user_hears_the_main_paths_message(monkeypatch, sites):
    _yt_dlp_fails(monkeypatch, "ERROR: [BiliBili] x: Video unavailable. 啥都木有")
    sites.view = {"code": -404, "message": "啥都木有"}

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(BILIBILI)

    assert "已删除" in str(caught.value)
    assert caught.value.resolution_trace[-1] == {
        "provider": fallbacks.BILIBILI_PROVIDER, "status": "failed", "path": "fallback", "reason": "removed",
    }


def test_a_members_only_preview_from_the_api_is_not_taken_for_the_video(monkeypatch, sites):
    """The API hands anyone a few-minute preview of a paid video; that is not
    the video, and the user hears the main path's login message."""
    _yt_dlp_fails(monkeypatch, "ERROR: [BiliBili] x: 该视频需要大会员")
    sites.view["data"]["duration"] = 600
    sites.view["data"]["pages"][0]["duration"] = 600
    sites.play["data"]["durl"][0]["length"] = 180000

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(BILIBILI)

    assert "登录" in str(caught.value)
    assert caught.value.resolution_trace[-1]["reason"] == "premium_only"
    assert sites.urls(BILI_MEDIA) == []


def test_the_part_named_in_the_link_is_the_part_fetched(monkeypatch, sites):
    _yt_dlp_fails(monkeypatch)
    sites.view["data"]["pages"] = [{"cid": 11, "duration": 126, "part": "一"}, {"cid": 22, "duration": 90, "part": "二"}]

    resolved = vs.resolve_video(BILIBILI + "?p=2")

    play = urllib.parse.parse_qs(urllib.parse.urlparse(sites.urls("/player/playurl")[0]).query)
    assert play["cid"] == ["22"]
    assert resolved.duration_seconds == 90
    assert resolved.video_id == "BV1N2pc6gErK_p2"
    assert resolved.source_url.endswith("?p=2")


def test_a_media_address_on_another_port_is_passed_over_for_a_backup(monkeypatch, sites):
    """Our downloader refuses PCDN hosts on other ports; a backup on the
    standard port is used instead, and none at all fails the fallback."""
    _yt_dlp_fails(monkeypatch)
    sites.play["data"]["durl"][0].update(url="https://x.mcdn.bilivideo.cn:8082/v.mp4", backup_url=[BILI_MEDIA])
    assert vs.resolve_video(BILIBILI).download_url == BILI_MEDIA

    sites.play["data"]["durl"][0].update(backup_url=[])
    with pytest.raises(vs.VideoSourceResolutionError):
        vs.resolve_video(BILIBILI)


# ---- Douyin ----------------------------------------------------------------


def test_a_douyin_link_the_resolver_fails_on_comes_through_the_share_page(monkeypatch, sites, tmp_path):
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (None, "unavailable"))

    saved = vs.download_video_source(DOUYIN, video_dir=tmp_path)

    assert saved.provider == fallbacks.DOUYIN_PROVIDER
    assert saved.size_bytes == 5
    # Without the watermark, and the hashtags gone from the title.
    assert saved.download_url == DOUYIN_PLAY_WM.replace("/playwm/", "/play/")
    assert saved.title == "拌饭"
    assert saved.duration_seconds == 68.2
    assert [(s["provider"], s["status"]) for s in saved.resolution_trace] == [
        ("miuistore", "failed"), (fallbacks.DOUYIN_PROVIDER, "selected"),
    ]
    assert saved.resolution_trace[-1]["path"] == "fallback"
    assert sites.urls("iesdouyin.com/share/video/7693842253651518287/")


def test_a_douyin_link_the_resolver_fetches_never_reads_the_share_page(monkeypatch, sites):
    resolved_by_miuistore = vs.ResolvedVideo(provider="miuistore", source_url=DOUYIN, download_url="https://v.douyinvod.com/a")
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (resolved_by_miuistore, None))

    resolved = vs.resolve_video(DOUYIN)

    assert resolved.provider == "miuistore"
    assert resolved.resolution_trace == [{"provider": "miuistore", "status": "selected", "path": "main"}]
    assert sites.requests == []


@pytest.mark.parametrize("main_reason,message", [
    ("no_downloadable_media", vs.DOUYIN_NO_MEDIA_MESSAGE),
    ("resolver_no_data", vs.DOUYIN_RESOLVER_EMPTY_MESSAGE),
    ("unavailable", vs.GENERIC_UNRESOLVED_MESSAGE),
])
def test_when_the_share_page_fails_too_the_user_hears_the_resolvers_message(monkeypatch, sites, main_reason, message):
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (None, main_reason))
    sites.share_html = "<html>nothing here</html>"

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(DOUYIN)

    assert str(caught.value) == message
    assert caught.value.resolution_trace[-1] == {
        "provider": fallbacks.DOUYIN_PROVIDER, "status": "failed", "path": "fallback", "reason": "invalid_response",
    }


def test_an_image_post_found_by_the_share_page_is_called_one(monkeypatch, sites):
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (None, "no_downloadable_media"))
    sites.__init__(share_item={"aweme_type": 2, "desc": "杭州", "images": [{"url_list": ["x"]}], "video": {}})
    monkeypatch.setattr(vs, "open_public_http_url", sites)

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(DOUYIN)

    assert str(caught.value) == vs.DOUYIN_IMAGE_POST_MESSAGE


def test_an_image_post_the_resolver_recognised_is_not_asked_again(monkeypatch, sites):
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (None, "image_post"))

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(DOUYIN)

    assert str(caught.value) == vs.DOUYIN_IMAGE_POST_MESSAGE
    assert sites.requests == []


# ---- a download that fails after the main path resolved -------------------


def _resolver_answers(monkeypatch):
    first = vs.ResolvedVideo(provider="miuistore", source_url=DOUYIN, download_url="https://v3-dy.douyinvod.com/a.mp4", title="拌饭")
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (first, None))


def _downloads(monkeypatch, *, failing: set[str], error: str = f"{vs.DOUYIN_MEDIA_UNREACHABLE}（timed out）"):
    calls = []

    def download(url, file_path, *_a, **_k):
        calls.append(url)
        if any(part in url for part in failing):
            raise RuntimeError(error)
        file_path.write_bytes(b"video")
        return 5

    monkeypatch.setattr(vs, "download_file", download)
    return calls


def test_a_douyin_download_that_cannot_connect_comes_through_the_share_pages_address(monkeypatch, sites, tmp_path):
    """Measured 2026-12-17 behind a global VPN: the resolver's address failed
    after four minutes, the share page's came down in nine seconds."""
    _resolver_answers(monkeypatch)
    calls = _downloads(monkeypatch, failing={"douyinvod.com"})

    saved = vs.download_video_source(DOUYIN, video_dir=tmp_path)

    assert calls == ["https://v3-dy.douyinvod.com/a.mp4", DOUYIN_PLAY_WM.replace("/playwm/", "/play/")]
    assert saved.provider == fallbacks.DOUYIN_PROVIDER
    assert saved.download_url == DOUYIN_PLAY_WM.replace("/playwm/", "/play/")
    assert [(s["provider"], s["status"], s.get("stage")) for s in saved.resolution_trace] == [
        ("miuistore", "selected", None), ("miuistore", "failed", "download"), (fallbacks.DOUYIN_PROVIDER, "selected", None),
    ]
    assert saved.resolution_trace[-1]["path"] == "fallback"


def test_when_both_downloads_fail_the_user_hears_the_first_one(monkeypatch, sites, tmp_path):
    _resolver_answers(monkeypatch)
    _downloads(monkeypatch, failing={"douyinvod.com", "snssdk.com"})

    with pytest.raises(RuntimeError) as caught:
        vs.download_video_source(DOUYIN, video_dir=tmp_path)

    assert str(caught.value).startswith(vs.DOUYIN_MEDIA_UNREACHABLE)
    assert caught.value.resolution_trace[-1]["provider"] == fallbacks.DOUYIN_PROVIDER
    assert caught.value.resolution_trace[-1]["status"] == "failed"


def test_a_refusal_of_our_own_is_not_tried_the_second_way(monkeypatch, sites, tmp_path):
    _resolver_answers(monkeypatch)
    calls = _downloads(monkeypatch, failing={"douyinvod.com"}, error=vs.link_too_large_message(5_000_000_000, 1_000_000_000))

    with pytest.raises(RuntimeError, match="链接视频过大"):
        vs.download_video_source(DOUYIN, video_dir=tmp_path)

    assert len(calls) == 1 and sites.requests == []


def test_a_bilibili_download_yt_dlp_fails_on_comes_through_the_api(monkeypatch, sites, tmp_path):
    def run(args, **_k):
        if "--dump-single-json" in args:
            info = {"id": "BV1N2pc6gErK", "title": "梗", "webpage_url": BILIBILI, "duration": 126,
                    "formats": [{"url": BILI_MEDIA, "vcodec": "h264", "acodec": "aac", "ext": "mp4"}]}
            return subprocess.CompletedProcess(args, 0, json.dumps(info), "")
        return subprocess.CompletedProcess(args, 1, "", "ERROR: unable to download video data: HTTP Error 403: Forbidden")

    monkeypatch.setattr(vs, "_run_process", run)

    saved = vs.download_video_source(BILIBILI, video_dir=tmp_path)

    assert saved.provider == fallbacks.BILIBILI_PROVIDER
    assert saved.resolution_trace[-1]["path"] == "fallback"
    assert saved.resolution_trace[-2] | {"detail": ""} == {
        "provider": "yt-dlp", "status": "failed", "stage": "download", "reason": "forbidden", "detail": "",
    }


# ---- push review 2026-12-17 ---------------------------------------------------


def test_a_part_the_video_does_not_have_is_not_fetched_as_the_first(monkeypatch, sites):
    _yt_dlp_fails(monkeypatch)
    sites.view["data"]["pages"] = [{"cid": 11, "duration": 126, "part": "一"}, {"cid": 22, "duration": 90, "part": "二"}]

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.resolve_video(BILIBILI + "?p=3")

    assert caught.value.resolution_trace[-1]["reason"] == "removed"
    assert sites.urls("/player/playurl") == []


def test_a_fallback_video_over_the_length_limit_is_refused_before_downloading(monkeypatch, sites, tmp_path):
    """The resolver gives no length; the share page does, and the limit holds."""
    _resolver_answers(monkeypatch)
    calls = _downloads(monkeypatch, failing={"douyinvod.com"})

    with pytest.raises(RuntimeError, match="视频时长过长") as caught:
        vs.download_video_source(DOUYIN, video_dir=tmp_path, duration_limit_seconds=60)

    assert calls == ["https://v3-dy.douyinvod.com/a.mp4"]
    assert [(s["provider"], s["status"]) for s in caught.value.resolution_trace] == [
        ("miuistore", "selected"), ("miuistore", "failed"), (fallbacks.DOUYIN_PROVIDER, "failed"),
    ]


def test_a_full_disk_found_by_the_fallbacks_download_is_what_the_user_hears(monkeypatch, sites, tmp_path):
    _resolver_answers(monkeypatch)
    calls = []

    def download(url, file_path, *_a, **_k):
        calls.append(url)
        if "douyinvod.com" in url:
            raise RuntimeError(f"{vs.DOUYIN_MEDIA_UNREACHABLE}（timed out）")
        raise RuntimeError(vs.link_needs_more_disk_message(10_000_000, 1_000_000))

    monkeypatch.setattr(vs, "download_file", download)

    with pytest.raises(RuntimeError, match="磁盘空间不够") as caught:
        vs.download_video_source(DOUYIN, video_dir=tmp_path)

    assert len(calls) == 2
    assert caught.value.resolution_trace[-1]["provider"] == fallbacks.DOUYIN_PROVIDER


def test_when_the_fallbacks_file_fails_after_the_main_path_could_not_resolve_the_main_message_stays(monkeypatch, sites, tmp_path):
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (None, "no_downloadable_media"))
    _downloads(monkeypatch, failing={"snssdk.com"}, error="视频下载失败：403")

    with pytest.raises(vs.VideoSourceResolutionError) as caught:
        vs.download_video_source(DOUYIN, video_dir=tmp_path)

    assert str(caught.value) == vs.DOUYIN_NO_MEDIA_MESSAGE
    assert [(s["provider"], s["status"], s.get("stage")) for s in caught.value.resolution_trace] == [
        ("miuistore", "failed", None), (fallbacks.DOUYIN_PROVIDER, "failed", "download"),
    ]


@pytest.mark.parametrize("limit", ["disk", "length"])
def test_a_limit_of_our_own_on_a_video_only_the_fallback_found_keeps_both_paths_in_the_record(monkeypatch, sites, tmp_path, limit):
    monkeypatch.setattr(vs, "_resolve_with_miuistore_attempt", lambda *_a, **_k: (None, "no_downloadable_media"))
    if limit == "disk":
        _downloads(monkeypatch, failing={"snssdk.com"}, error=vs.link_needs_more_disk_message(10_000_000, 1_000_000))
        kwargs, message = {}, "磁盘空间不够"
    else:
        _downloads(monkeypatch, failing=set())
        kwargs, message = {"duration_limit_seconds": 30}, "视频时长过长"

    with pytest.raises(RuntimeError, match=message) as caught:
        vs.download_video_source(DOUYIN, video_dir=tmp_path, **kwargs)

    assert [(s["provider"], s["status"], s.get("stage")) for s in caught.value.resolution_trace] == [
        ("miuistore", "failed", None), (fallbacks.DOUYIN_PROVIDER, "failed", "download"),
    ]
