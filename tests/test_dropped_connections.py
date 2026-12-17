"""A connection the network drops halfway is tried again, and if it keeps
dropping the user reads what happened, not the raw SSL error.

Found 2026-10-18 on a Windows machine behind a proxy: a Douyin link failed with
"<urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] ...>" shown on the page as
it was; the same link resolved three times out of three right after.
"""

from __future__ import annotations

import socket
import ssl
import threading
import time
import urllib.error

import pytest

import backend.core.video_source as vs
from backend.core.local_error_diagnostics import diagnose_error

DROPPED = urllib.error.URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol"))


class _Opener:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def opener(monkeypatch):
    holder = {}

    def build(*_handlers):
        return holder["opener"]

    monkeypatch.setattr(vs.urllib.request, "build_opener", build)
    monkeypatch.setattr(vs, "validate_public_http_url", lambda *a, **k: None)
    monkeypatch.setattr(vs, "_CONNECTION_RETRY_SECONDS", 0)
    return holder


def test_a_dropped_connection_is_tried_again(opener):
    opener["opener"] = _Opener([DROPPED, "response"])
    assert vs.open_public_http_url("https://sph.miuistore.com/x", timeout=5) == "response"
    assert opener["opener"].calls == 2


def test_it_gives_up_after_three_tries(opener):
    opener["opener"] = _Opener([DROPPED, DROPPED, DROPPED])
    with pytest.raises(urllib.error.URLError):
        vs.open_public_http_url("https://sph.miuistore.com/x", timeout=5)
    assert opener["opener"].calls == 3


def test_an_answer_from_the_server_is_not_asked_again(opener):
    refused = urllib.error.HTTPError("https://sph.miuistore.com/x", 500, "Internal Server Error", {}, None)
    opener["opener"] = _Opener([refused])
    with pytest.raises(urllib.error.HTTPError):
        vs.open_public_http_url("https://sph.miuistore.com/x", timeout=5)
    assert opener["opener"].calls == 1


def test_the_user_reads_what_happened_not_the_ssl_error():
    diagnosis = diagnose_error(f"<urlopen error {DROPPED.reason}>")
    assert diagnosis["code"] == "network_connection_dropped"
    assert "SSL" not in diagnosis["detail"] and "代理" in diagnosis["next_action"]


# ---- Douyin's video file out of reach behind a global VPN ---------------------
#
# Requirement (to-do, measured 2026-10-31): when downloading the video file
# itself (a *.douyinvod.com address) fails with a connection or TLS error, the
# message says it may be a VPN routing Douyin abroad and to set Douyin to
# direct. Failures in the parsing steps keep their wording.

HANDSHAKE_TIMEOUT = urllib.error.URLError(TimeoutError("_ssl.c:1011: The handshake operation timed out"))


@pytest.mark.parametrize("failure", [DROPPED, HANDSHAKE_TIMEOUT], ids=["eof", "handshake-timeout"])
def test_a_douyin_video_file_out_of_reach_suggests_the_vpn(opener, tmp_path, failure):
    opener["opener"] = _Opener([failure] * vs._CONNECTION_ATTEMPTS)
    with pytest.raises(RuntimeError) as raised:
        vs.download_file(
            "https://v26-web.douyinvod.com/abc/video.mp4", tmp_path / "v.mp4",
            allowed_host_suffixes=vs.DOUYIN_MEDIA_HOST_SUFFIXES,
        )
    diagnosis = diagnose_error(str(raised.value))
    assert diagnosis["code"] == "douyin_media_unreachable"
    assert "VPN" in diagnosis["detail"] and "直连" in diagnosis["next_action"]
    assert not list(tmp_path.iterdir()), "nothing half-written is left behind"


def test_a_parsing_step_that_drops_keeps_its_wording(opener):
    opener["opener"] = _Opener([DROPPED] * vs._CONNECTION_ATTEMPTS)
    with pytest.raises(urllib.error.URLError) as raised:
        vs.open_public_http_url("https://sph.miuistore.com/dy-check", timeout=5)
    assert diagnose_error(str(raised.value))["code"] == "network_connection_dropped"


def test_another_host_dropping_keeps_its_wording(opener, tmp_path):
    opener["opener"] = _Opener([DROPPED] * vs._CONNECTION_ATTEMPTS)
    with pytest.raises(urllib.error.URLError) as raised:
        vs.download_file("https://cdn.example.com/video.mp4", tmp_path / "v.mp4")
    assert diagnose_error(str(raised.value))["code"] == "network_connection_dropped"


def test_an_answer_from_the_douyin_server_is_not_called_a_vpn_problem(opener, tmp_path):
    refused = urllib.error.HTTPError("https://v26-web.douyinvod.com/x", 403, "Forbidden", {}, None)
    opener["opener"] = _Opener([refused])
    with pytest.raises(RuntimeError) as raised:
        vs.download_file("https://v26-web.douyinvod.com/x", tmp_path / "v.mp4",
                         allowed_host_suffixes=vs.DOUYIN_MEDIA_HOST_SUFFIXES)
    assert "VPN" not in diagnose_error(str(raised.value))["detail"]


# ---- A media host that never answers gives up quickly -------------------------
#
# Requirement (owner, 2026-12-17): a Douyin address that never finishes
# connecting held the download about five minutes before the fallback path was
# tried. Reaching the host and its first answer now get a short wait; a host
# that answers at once and then sends slowly still gets the long wait between
# reads.


def _serve_once(handle):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def run():
        conn, _ = server.accept()
        try:
            handle(conn)
        finally:
            time.sleep(0.2)
            conn.close()
            server.close()

    threading.Thread(target=run, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}/video.mp4"


@pytest.fixture
def short_connect(monkeypatch):
    monkeypatch.setattr(vs, "validate_public_http_url", lambda *a, **k: None)
    monkeypatch.setattr(vs, "_CONNECTION_RETRY_SECONDS", 0)
    monkeypatch.setattr(vs, "_MEDIA_CONNECT_SECONDS", 0.3)


def test_a_host_that_never_answers_fails_within_the_short_wait(short_connect, tmp_path):
    url = _serve_once(lambda conn: time.sleep(3))
    started = time.monotonic()
    with pytest.raises(Exception):
        vs.download_file(url, tmp_path / "v.mp4")
    assert time.monotonic() - started < 2
    assert not list(tmp_path.iterdir())


def test_a_host_that_answers_then_sends_slowly_still_finishes(short_connect, tmp_path):
    def slow_body(conn):
        conn.recv(65536)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nvi")
        time.sleep(0.8)
        conn.sendall(b"deo")

    url = _serve_once(slow_body)
    assert vs.download_file(url, tmp_path / "v.mp4") == 5
    assert (tmp_path / "v.mp4").read_bytes() == b"video"
