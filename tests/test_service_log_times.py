"""Every line the service writes to its log starts with the time (decision 8.38).

``local.log`` used to carry only uvicorn's request lines, so a slow step could
not be lined up with what else ran on the machine at that moment.
"""

from __future__ import annotations

import copy
import io
import logging
import logging.config
import re

import pytest
from uvicorn.config import LOGGING_CONFIG

from backend.core import service_log

STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ")


@pytest.fixture
def uvicorn_logging():
    """Logging as uvicorn sets it up before it loads the app, written to a buffer."""
    saved = {name: (logging.getLogger(name).handlers[:], logging.getLogger(name).propagate)
             for name in ("uvicorn", "uvicorn.error", "uvicorn.access")}
    saved_last = logging.lastResort
    logging.config.dictConfig(copy.deepcopy(LOGGING_CONFIG))
    out = io.StringIO()
    for name in ("uvicorn", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setStream(out)
    yield out
    logging.lastResort = saved_last
    for name, (handlers, propagate) in saved.items():
        logging.getLogger(name).handlers = handlers
        logging.getLogger(name).propagate = propagate


def test_request_and_service_lines_start_with_the_time(uvicorn_logging):
    service_log.stamp_times()

    logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/health", "1.1", 200)
    logging.getLogger("uvicorn.error").info("Application startup complete.")

    lines = uvicorn_logging.getvalue().splitlines()
    assert len(lines) == 2
    assert all(STAMP.match(line) for line in lines), lines
    assert "GET /health" in lines[0] and "Application startup complete." in lines[1]


def test_starting_twice_stamps_a_line_once(uvicorn_logging):
    service_log.stamp_times()
    service_log.stamp_times()

    logging.getLogger("uvicorn.error").info("ready")

    line = uvicorn_logging.getvalue().strip()
    assert STAMP.match(line) and not STAMP.match(line[20:]), line


def test_the_services_own_warnings_carry_the_time(uvicorn_logging, capsys):
    """Warnings from FluentFlow's own code reach the log through Python's last-resort handler."""
    service_log.stamp_times()

    # pytest gives the root logger a handler of its own, so the record is
    # handed to the last-resort handler directly, as Python does in the service.
    record = logging.getLogger("backend.some_part").makeRecord(
        "backend.some_part", logging.WARNING, __file__, 0, "readiness issue", None, None)
    logging.lastResort.handle(record)

    assert STAMP.match(capsys.readouterr().err), "warning line has no time"
