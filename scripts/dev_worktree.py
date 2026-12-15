"""Run a foreground Local service with its own page, port and disposable task copy."""

from __future__ import annotations

import argparse
import os
import secrets
import signal
import socket
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from scripts import prepare_test_copy as copy
from scripts.isolated_frontend import isolated_frontend


class WorktreeServer(uvicorn.Server):
    ignored_duplicate = False

    def handle_exit(self, sig, frame):
        # npm forwards the terminal's Ctrl+C to us a second time. Uvicorn would
        # treat that as a forced exit and skip the application's shutdown.
        if sig == signal.SIGINT and self.should_exit and not self.ignored_duplicate:
            self.ignored_duplicate = True
            return
        super().handle_exit(sig, frame)


def worktree_environment(data: Path, page: Path, port: int) -> dict[str, str]:
    return {
        **copy.service_environment(data, port=port, token=secrets.token_urlsafe(24), fake=True, frontend_dir=page),
        "FLUENTFLOW_RELEASE_CHECK": "0",
        "FLUENTFLOW_REVIEW_TOKEN": "",
        "FLUENTFLOW_API_BASE": f"http://127.0.0.1:{port}",
    }


def serve(source: Path, scratch: Path, page: Path) -> None:
    if not copy.is_page_build(page):
        raise SystemExit("Expected compiled Local assets")
    data = scratch / "data"
    result = copy.prepare(source, data)
    # Keep the kernel-assigned socket through startup, including slow database migrations.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        if port == 8000:
            raise SystemExit("Port 8000 is reserved")
        os.environ.update(worktree_environment(data, page, port))
        print(f"Starting http://127.0.0.1:{port}/ (Ctrl+C to stop)", flush=True)
        print(f"Test copy: {result['copied_tasks']} read-only tasks, fake model, {data}", flush=True)
        server = WorktreeServer(uvicorn.Config("backend.local_main:app", host="127.0.0.1", port=port))
        server.run(sockets=[listener])
        if not server.started:
            raise SystemExit("Local service did not start")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=copy.DEFAULT_SOURCE, help="directory containing the task database")
    args = parser.parse_args()
    # Uvicorn re-raises SIGTERM after graceful shutdown. Unwind both temporary directories.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with isolated_frontend() as page, TemporaryDirectory(prefix="fluentflow-copy-") as scratch:
            serve(args.source, Path(scratch).resolve(), page)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
