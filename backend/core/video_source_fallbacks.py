"""Second ways to fetch a Bilibili or Douyin link, tried only after the main
resolver failed (owner, 2026-12-17: "就算是多一条备用路径也都值了").

- Bilibili: the site's own web API (``x/web-interface/view`` for the part's
  cid, ``x/player/playurl`` for one mp4 with sound and picture). Measured
  2026-12-17 on this machine without a login: yt-dlp was refused with HTTP 412
  on the video page itself for both public links tried, while the API, once it was
  given the ``buvid3`` visitor cookie Bilibili hands out at
  ``x/frontend/finger/spi``, returned a 720p mp4. The idea of calling these
  endpoints directly and the Referer/User-Agent they want come from BiliNote
  (MIT, ``backend/app/downloaders/bilibili_subtitle.py``,
  https://github.com/JefferyHcool/BiliNote); BiliNote uses them for captions,
  here they fetch the video.
- Douyin: the public share page ``www.iesdouyin.com/share/video/<id>/``, which
  carries the post as JSON (``window._ROUTER_DATA``) with its play address, no
  signature and no login. Used when the third-party resolver fails. BiliNote's
  own Douyin path (``aweme/v1/web/aweme/detail`` signed with ``a_bogus``) was
  not taken: it needs a new crypto dependency and a Douyin login cookie, and
  the signing code is GPL from another project.

Each resolver answers ``(ResolvedVideo, None)`` or ``(None, reason)``. They
are asked when the main path cannot resolve the link (``video_source.resolve_video``)
and when it resolved but its file would not download
(``video_source._download_media``); the caller keeps the main path's error
when the fallback fails too.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from backend.core import video_source as vs

logger = logging.getLogger(__name__)

BILIBILI_API = "https://api.bilibili.com"
BILIBILI_PROVIDER = "bilibili-api"
DOUYIN_PROVIDER = "douyin-share-page"
FALLBACK_NOTE = "主路径失败，已改走备用路径"

_BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_AID_RE = re.compile(r"/av(\d+)", re.I)
_DOUYIN_ID_RE = re.compile(r"/(?:share/)?(video|note|slides)/(\d{8,})")
# The share page is served to phones; a desktop User-Agent gets a shell page.
_PHONE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_ROUTER_DATA_RE = re.compile(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", re.S)
# Douyin's post types that are pictures with music (图文), not a video.
_DOUYIN_IMAGE_TYPES = frozenset({2, 68, 150})


def _get_json(url: str, headers: dict[str, str], allowed: tuple[str, ...]) -> dict[str, Any]:
    request = urllib.request.Request(url, headers=headers)
    with vs.open_public_http_url(request, timeout=20, allowed_host_suffixes=allowed) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _redirect_target(url: str, allowed: tuple[str, ...]) -> str | None:
    """Where a short link points, read from its redirect without following it
    (following it to Bilibili's video page is what gets the 412)."""
    request = urllib.request.Request(url, headers={"User-Agent": vs.BILIBILI_USER_AGENT})
    vs.validate_public_http_url(url, allowed_host_suffixes=allowed)
    try:
        urllib.request.build_opener(vs._NoRedirect).open(request, timeout=10).close()
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") if exc.headers else None
        return urllib.parse.urljoin(url, location) if location else None
    return None


# ---- Bilibili -------------------------------------------------------------


def _bilibili_ids(url: str) -> tuple[str | None, str | None, int]:
    """The BV id or av number and the part (``?p=``, 1-based) of a link."""
    if vs._url_host(url) in {"b23.tv", "bili2233.cn"} or vs._url_host(url).endswith((".b23.tv", ".bili2233.cn")):
        url = _redirect_target(url, ("b23.tv", "bili2233.cn")) or url
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parsed.query)
    try:
        part = max(int((query.get("p") or ["1"])[0]), 1)
    except ValueError:
        part = 1
    bvid = _BVID_RE.search(parsed.path or "") or _BVID_RE.search((query.get("bvid") or [""])[0])
    if bvid:
        return bvid.group(1), None, part
    aid = _AID_RE.search(parsed.path or "")
    if aid:
        return None, aid.group(1), part
    aid_query = (query.get("aid") or [""])[0]
    return None, (aid_query if aid_query.isdigit() else None), part


def _bilibili_headers(cookie: str = "") -> dict[str, str]:
    headers = {"User-Agent": vs.BILIBILI_USER_AGENT, "Referer": "https://www.bilibili.com/"}
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _bilibili_visitor_cookie() -> str:
    """The visitor ids Bilibili hands any browser; without them the view API
    answers 412 (measured 2026-12-17)."""
    try:
        data = _get_json(f"{BILIBILI_API}/x/frontend/finger/spi", _bilibili_headers(), ("bilibili.com",)).get("data") or {}
    except Exception as exc:  # noqa: BLE001 - try the API without them
        logger.info("bilibili visitor id request failed: %s", exc)
        return ""
    parts = [f"buvid3={data['b_3']}" if data.get("b_3") else "", f"buvid4={data['b_4']}" if data.get("b_4") else ""]
    return "; ".join(part for part in parts if part)


def _bilibili_view_reason(code: Any) -> str:
    # -404 / 62002 / 62004: deleted, hidden or under review; -403: no access.
    if code in (-404, 62002, 62004, 62012):
        return "removed"
    if code == -403:
        return "login_required"
    if code == -412:
        return "rate_limited"
    return "unavailable"


def _pick_media_url(entry: dict[str, Any]) -> str | None:
    """The first of a part's addresses our downloader will fetch: a Bilibili
    media host on the standard port (the PCDN hosts on other ports are refused)."""
    for candidate in [entry.get("url"), *(entry.get("backup_url") or [])]:
        if not candidate:
            continue
        try:
            vs.validate_public_http_url(str(candidate), allowed_host_suffixes=vs.BILIBILI_MEDIA_HOST_SUFFIXES)
        except ValueError:
            continue
        return str(candidate)
    return None


def resolve_bilibili_api(
    source_url: str,
    *,
    cancellation_event: threading.Event | None = None,
) -> tuple[vs.ResolvedVideo | None, str | None]:
    try:
        vs._raise_if_cancelled(cancellation_event)
        bvid, aid, part = _bilibili_ids(source_url)
        if not bvid and not aid:
            return None, "unsupported_source"
        cookie = _bilibili_visitor_cookie()
        id_query = {"bvid": bvid} if bvid else {"aid": aid}
        view = _get_json(
            f"{BILIBILI_API}/x/web-interface/view?{urllib.parse.urlencode(id_query)}",
            _bilibili_headers(cookie),
            ("bilibili.com",),
        )
        vs._raise_if_cancelled(cancellation_event)
        if view.get("code") != 0:
            return None, _bilibili_view_reason(view.get("code"))
        data = view.get("data") or {}
        pages = data.get("pages") or []
        if part > max(len(pages), 1):
            # A part the video does not have: not the first part instead.
            return None, "removed"
        page = pages[part - 1] if pages else {}
        cid = page.get("cid") or data.get("cid")
        if not cid:
            return None, "no_downloadable_media"
        duration = vs._number_or_none(page.get("duration") or data.get("duration"))
        bvid = bvid or data.get("bvid")
        play_query = {
            **({"bvid": bvid} if bvid else {"aid": aid}),
            "cid": cid,
            "qn": 64,  # 720p, the same cap as the yt-dlp path
            "fnval": 1,  # one mp4 with sound, not separate DASH streams
            "fnver": 0,
            "fourk": 0,
            "platform": "html5",
            "high_quality": 1,
        }
        play = _get_json(
            f"{BILIBILI_API}/x/player/playurl?{urllib.parse.urlencode(play_query)}",
            _bilibili_headers(cookie),
            ("bilibili.com",),
        )
        vs._raise_if_cancelled(cancellation_event)
        if play.get("code") != 0:
            return None, _bilibili_view_reason(play.get("code"))
        durl = (play.get("data") or {}).get("durl") or []
        # shortcut: one file only, when a part comes in several pieces this path gives up rather than join them
        if len(durl) != 1:
            return None, "no_downloadable_media"
        length = vs._number_or_none(durl[0].get("length"))
        got_seconds = length / 1000 if length else None
        if vs._is_preview_only(source_url, "", got_seconds, duration):
            return None, "premium_only"
        download_url = _pick_media_url(durl[0])
        if not download_url:
            return None, "no_downloadable_media"
        title = data.get("title")
        if len(pages) > 1 and page.get("part"):
            title = f"{title} {page.get('part')}"
        return vs.ResolvedVideo(
            provider=BILIBILI_PROVIDER,
            source_url=f"https://www.bilibili.com/video/{bvid}" + (f"?p={part}" if part > 1 else "") if bvid else source_url,
            download_url=download_url,
            video_id=f"{bvid or 'av' + str(aid)}" + (f"_p{part}" if part > 1 else ""),
            title=title,
            thumbnail_url=data.get("pic"),
            referer="https://www.bilibili.com/",
            duration_seconds=duration,
            estimated_size_bytes=int(durl[0]["size"]) if durl[0].get("size") else None,
        ), None
    except vs.VideoSourceCancelled:
        raise
    except Exception as exc:
        reason = vs._resolver_failure_reason(exc)
        logger.warning("bilibili API fallback could not resolve %s (%s): %s", source_url, reason, vs._failure_detail(exc))
        return None, reason


# ---- Douyin ---------------------------------------------------------------


def _douyin_post(url: str) -> tuple[str | None, str | None]:
    """The kind (video, note, slides) and id of a Douyin post link."""
    target = vs.douyin_short_link_target(url) if vs._url_host(url) == "v.douyin.com" else url
    for candidate in (target or "", url):
        parsed = urllib.parse.urlparse(candidate)
        match = _DOUYIN_ID_RE.search(parsed.path or "")
        if match:
            return match.group(1), match.group(2)
        modal = (urllib.parse.parse_qs(parsed.query).get("modal_id") or [""])[0]
        if modal.isdigit():
            return "video", modal
    return None, None


def _douyin_item(page_html: str) -> tuple[dict[str, Any] | None, bool]:
    """The post in the share page, and whether the page answered at all."""
    match = _ROUTER_DATA_RE.search(page_html or "")
    if not match:
        return None, False
    data = json.loads(match.group(1))
    for value in (data.get("loaderData") or {}).values():
        if isinstance(value, dict) and isinstance(value.get("videoInfoRes"), dict):
            items = value["videoInfoRes"].get("item_list") or []
            return (items[0] if items else None), True
    return None, True


def resolve_douyin_share_page(
    source_url: str,
    *,
    cancellation_event: threading.Event | None = None,
) -> tuple[vs.ResolvedVideo | None, str | None]:
    try:
        vs._raise_if_cancelled(cancellation_event)
        kind, aweme_id = _douyin_post(source_url)
        if kind in {"note", "slides"}:
            return None, "image_post"
        if not aweme_id:
            return None, "unsupported_source"
        page_url = f"https://www.iesdouyin.com/share/video/{aweme_id}/"
        request = urllib.request.Request(page_url, headers={"User-Agent": _PHONE_USER_AGENT})
        with vs.open_public_http_url(request, timeout=20, allowed_host_suffixes=("iesdouyin.com",)) as response:
            page_html = response.read().decode("utf-8", errors="replace")
        vs._raise_if_cancelled(cancellation_event)
        item, answered = _douyin_item(page_html)
        if not answered:
            return None, "invalid_response"
        if not item:
            # The page answers with an empty list for a deleted or private post.
            return None, "no_downloadable_media"
        if item.get("images") or item.get("aweme_type") in _DOUYIN_IMAGE_TYPES:
            return None, "image_post"
        video = item.get("video") or {}
        urls = (video.get("play_addr") or {}).get("url_list") or []
        # "playwm" is the copy with Douyin's watermark; "play" the same video without it.
        download_url = next((str(u).replace("/playwm/", "/play/") for u in urls if u), None)
        if not download_url:
            return None, "no_downloadable_media"
        vs.validate_public_http_url(download_url, allowed_host_suffixes=vs.DOUYIN_MEDIA_HOST_SUFFIXES)
        duration_ms = vs._number_or_none(video.get("duration"))
        cover = ((video.get("cover") or {}).get("url_list") or [None])[0]
        return vs.ResolvedVideo(
            provider=DOUYIN_PROVIDER,
            source_url=f"https://www.douyin.com/video/{aweme_id}",
            download_url=download_url,
            video_id=aweme_id,
            title=item.get("desc") or None,
            thumbnail_url=cover,
            referer="https://www.douyin.com/",
            duration_seconds=duration_ms / 1000 if duration_ms else None,
        ), None
    except vs.VideoSourceCancelled:
        raise
    except Exception as exc:
        reason = vs._resolver_failure_reason(exc)
        logger.warning("douyin share page fallback could not resolve %s (%s): %s", source_url, reason, vs._failure_detail(exc))
        return None, reason
