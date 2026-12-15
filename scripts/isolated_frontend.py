"""Build the Local page without publishing it to the service on port 8000."""

from __future__ import annotations

import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def isolated_frontend():
    with TemporaryDirectory(prefix="fluentflow-page-") as scratch:
        output = Path(scratch).resolve() / "page"
        subprocess.run(["node", "node_modules/vite/bin/vite.js", "build",
                        "--config", "vite.local.config.mjs", "--outDir", str(output)], check=True)
        subprocess.run(["node", "scripts/write_frontend_config.js", str(output)], check=True)
        if not (output / "local.html").is_file() or not (output / "assets/config.js").is_file():
            raise SystemExit("Missing Local page or config in the scratch build")
        yield output
