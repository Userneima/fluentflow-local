"""Change only the Local MCP address, retaining the host's registration scope."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import tempfile
from pathlib import Path

NAME = "fluentflow-local"
KEY = "FLUENTFLOW_API_BASE"


def _check_entry(entry, script: Path):
    args = entry.get("args")
    if not isinstance(args, list) or not any(
        isinstance(arg, str) and Path(arg).is_absolute() and Path(arg).resolve() == script.resolve()
        for arg in args
    ):
        raise ValueError("different registration")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ambiguous config")
    return obj


def _claude(raw, scope, script, address):
    data = json.loads(raw, object_pairs_hook=_unique)
    parent = data["projects"][str(Path.cwd())] if scope == "local" else data
    entry = parent["mcpServers"][NAME]
    _check_entry(entry, script)
    entry.setdefault("env", {})[KEY] = address
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _codex(raw, script, address):
    try:
        import tomllib
    except ImportError:  # Python 3.10
        import tomli as tomllib

    expected = tomllib.loads(raw)
    entry = expected["mcp_servers"][NAME]
    _check_entry(entry, script)
    env = entry.setdefault("env", {})
    section = r"mcp_servers\.fluentflow-local"
    header = re.search(rf"(?m)^\[{section}\.env\][ \t]*(?:#.*)?$", raw)
    if not header:
        header = re.search(rf"(?m)^\[{section}\][ \t]*(?:#.*)?$", raw)
    if not header:
        raise ValueError("unknown table")
    end = raw.find("\n[", header.end())
    end = len(raw) if end < 0 else end
    body = raw[header.end():end]
    if KEY in env:
        body, count = re.subn(r"""(\bFLUENTFLOW_API_BASE\s*=\s*)(["'])[^"'\n]*\2""",
                              lambda m: m[1] + m[2] + address + m[2], body)
        if count != 1:
            raise ValueError("ambiguous address")
    elif ".env]" in header[0]:
        body = f'\n{KEY} = "{address}"' + body
    elif re.search(r"(?m)^\s*env\s*=\s*\{", body):
        sep = ", " if env else ""
        body = re.sub(r"(?m)^(\s*env\s*=\s*\{)", lambda m: m[1] + f'{KEY} = "{address}"{sep}', body, count=1)
    else:
        body = f'\nenv = {{ {KEY} = "{address}" }}' + body
    env[KEY] = address
    result = raw[:header.end()] + body + raw[end:]
    if tomllib.loads(result) != expected:
        raise ValueError("unverified change")
    return result


def update(path: Path, scope: str, script: Path, port: int) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("invalid port")
    path = path.resolve(strict=True)
    original = path.read_bytes()
    text = original.decode("utf-8-sig")
    crlf = "\r\n" in text
    address = f"http://127.0.0.1:{port}"
    raw = text.replace("\r\n", "\n")
    changed = _codex(raw, script, address) if scope == "codex" else _claude(raw, scope, script, address)
    if crlf:
        changed = changed.replace("\n", "\r\n")
    encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        temp.write_bytes(changed.encode(encoding))
        temp.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.read_bytes() != original:
            raise ValueError("config changed")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scope", choices=("codex", "user", "local", "project"))
    parser.add_argument("script", type=Path)
    parser.add_argument("port", type=int)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    if args.scope == "codex":
        path = args.config
        if not path:
            return 1
    elif args.scope == "project":
        path = Path.cwd() / ".mcp.json"
    else:
        base = os.environ.get("CLAUDE_CONFIG_DIR")
        path = (Path(base) if base else Path.home()) / ".claude.json"
    try:
        update(path, args.scope, args.script, args.port)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, RuntimeError):
        # The installer explains the manual fallback. Never print config contents.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
