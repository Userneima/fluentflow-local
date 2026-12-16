"""Offer a real YouTube watch page, never an arbitrary submitted URL."""

import logging
import re
import subprocess
import sys
import webbrowser
from urllib.parse import parse_qs, urlsplit

from backend.core.local_config import get_preference

_MAC_APPS = {
    "edge": "Microsoft Edge", "chrome": "Google Chrome", "firefox": "Firefox",
    "safari": "Safari", "brave": "Brave Browser",
}


def _watch_url(url: str) -> str | None:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        return None
    path = parsed.path.strip("/")
    if parsed.hostname == "youtu.be":
        video = path
    elif parsed.hostname in {"www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com"}:
        if path == "watch":
            video = parse_qs(parsed.query).get("v", [""])[0]
        elif path.startswith(("shorts/", "live/", "embed/")):
            video = path.split("/", 1)[1]
        else:
            return None
    else:
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        return f"https://www.youtube.com/watch?v={video}"
    return None


def _open_video(url: str, browser: str | None) -> None:
    if sys.platform == "darwin" and browser in _MAC_APPS:
        subprocess.run(["/usr/bin/open", "-a", _MAC_APPS[browser], url], check=True, timeout=10)
    else:
        webbrowser.open_new_tab(url)


def offer(url: str, browser: str | None) -> None:
    # The record's manual link remains available even if launching fails.
    try:
        if get_preference("youtube_auto_open") is True and (watch := _watch_url(url)):
            _open_video(watch, browser)
    except Exception:
        logging.getLogger(__name__).warning("Could not open the YouTube verification page")
