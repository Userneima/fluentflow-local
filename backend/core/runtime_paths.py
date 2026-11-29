"""Runtime storage paths for FluentFlow.

Code lives in the repository. Runtime data belongs in a user/system data
directory unless an explicit environment variable says otherwise.

Where such a variable comes from is decided here too: the process environment
first, then the repository's ``.env``. Every Python entry point (the service,
the readiness check, the model fetchers, the uninstaller's question) calls
:func:`load_project_env` before it asks for a path, so they all agree on the
data folder and on ``HF_HOME`` (the transcription models). The installer writes
both into ``.env`` when it puts the whole product in one folder. The shell
scripts read the same lines with the same rule:
``launchers/windows/fluentflow-env.ps1`` and ``launchers/macos/fluentflow-env.sh``.

Standard library only: the speaker-model fetcher runs this before anything
else is importable.
"""

from __future__ import annotations

import os
import platform
import re
from pathlib import Path


APP_NAME = "FluentFlow"

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
# ${NAME} or ${NAME:-default}, which python-dotenv expands in every value
# (a data folder written as ${HOME}/FluentFlow).
_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def project_env_file() -> Path:
    return PROJECT_ROOT / ".env"


def _expand(value: str, known: dict[str, str]) -> str:
    def lookup(match: re.Match) -> str:
        name, default = match.group(1), match.group(2)
        found = os.environ.get(name) or known.get(name)
        return found if found else (default or "")

    return _REFERENCE.sub(lookup, value)


_DOUBLE_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "a": "\a", "b": "\b", "f": "\f", "v": "\v",
                   "\\": "\\", "'": "'", '"': '"'}


def _quoted(value: str) -> str | None:
    """The text inside a leading quoted string, escapes decoded as
    python-dotenv decodes them: \\ and \' in single quotes, the usual
    backslash escapes in double quotes. None when the quote is not closed."""
    quote, out, i = value[0], [], 1
    while i < len(value):
        char = value[i]
        if char == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if quote == "'" and nxt in ("\\", "'"):
                out.append(nxt)
                i += 2
                continue
            if quote == '"' and nxt in _DOUBLE_ESCAPES:
                out.append(_DOUBLE_ESCAPES[nxt])
                i += 2
                continue
        if char == quote:
            return "".join(out)
        out.append(char)
        i += 1
    return None


def _env_value(raw: str, known: dict[str, str], *, expand: bool = True) -> str:
    value = raw.strip()
    if value[:1] in ("'", '"'):
        inner = _quoted(value)
        if inner is not None:
            # References are expanded in both kinds, as python-dotenv does
            # (checked by a test).
            return _expand(inner, known) if expand else inner
    # An unquoted value ends at a " #" comment, as in python-dotenv.
    unquoted = re.split(r"\s+#", value, maxsplit=1)[0].strip()
    return _expand(unquoted, known) if expand else unquoted


def read_env_file(path: Path, *, expand: bool = True) -> dict[str, str]:
    """The ``KEY=value`` lines of a dotenv file; the last one of a key wins.

    ``expand=False`` gives each value as the file writes it — quotes removed and
    escapes decoded, but ``${NAME}`` references left alone — which is what a
    writer puts back so a line like ``${FLUENTFLOW_HOME}\\data`` stays a
    reference (``env_settings``'s "how to revert").
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    values: dict[str, str] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = _ENV_LINE.match(lines[index])
        index += 1
        if not match:
            continue
        raw = match.group(2)
        # A quoted value may run over several lines, as python-dotenv reads it.
        stripped = raw.strip()
        if stripped[:1] in ("'", '"'):
            while _quoted(stripped) is None and index < len(lines):
                raw += "\n" + lines[index]
                stripped = raw.strip()
                index += 1
        values[match.group(1)] = _env_value(raw, values, expand=expand)
    return values


def env_line_key(line: str) -> str | None:
    """The variable an assignment line sets (``export KEY=value`` included), else None.

    The same pattern ``read_env_file`` matches, so a line is found here exactly
    when the service would read it (writing back into ``.env`` needs that
    agreement, or a writer adds a line beside the one already in effect).
    """
    match = _ENV_LINE.match(line)
    return match.group(1) if match else None


def env_line(name: str, value: str) -> str:
    """One assignment line that ``read_env_file`` reads back as exactly ``value``.

    Double quoted, with ``\\`` and ``"`` escaped: this reader and the launchers'
    copy (``ff_unquote``) decode those the same way. ``$`` has no literal form
    (both expand ``${NAME}``), so a value holding one is the caller's to refuse.
    """
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'{name}="{escaped}"'


def expand_env_value(value: str, known: dict[str, str] | None = None) -> str:
    """A ``.env`` value with its ``${NAME}`` / ``${NAME:-default}`` references
    filled in, as ``read_env_file`` fills them: this process's environment
    first, then the file's own earlier lines (``known``).

    A writer checks the folder a line means before saving it, without judging
    references a second way (a one-folder install writes ``${FLUENTFLOW_HOME}``).
    """
    return _expand(value, known or {})


# The names whose value this process took from .env (not from its own
# environment): local_config carries old settings over only for those.
FROM_ENV_FILE: set[str] = set()

# The names ``pin_running_paths`` filled in because nothing else had set them:
# a value this service fixed itself, so a reader may say it is the default or
# what .env says rather than "the environment".
PINNED_BY_SERVICE: set[str] = set()


def load_project_env(path: Path | None = None) -> None:
    """Put the repository ``.env`` into the environment; set variables win."""
    for key, value in read_env_file(path or project_env_file()).items():
        if key not in os.environ:
            os.environ[key] = value
            FROM_ENV_FILE.add(key)


def app_data_root() -> Path:
    override = (os.environ.get("FLUENTFLOW_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    return default_app_data_root()


def default_app_data_root() -> Path:
    """The platform's own data folder, whatever FLUENTFLOW_DATA_DIR says."""
    system = platform.system().lower()
    if system == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if system == "windows":
        appdata = os.environ.get("APPDATA")
        return (Path(appdata).expanduser() if appdata else Path.home() / "AppData" / "Roaming") / APP_NAME

    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    root = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
    return root / "fluentflow"


def runtime_path(env_name: str, *parts: str) -> Path:
    override = (os.environ.get(env_name) or "").strip()
    if override:
        return Path(override).expanduser()
    return app_data_root().joinpath(*parts)


def default_config_path() -> Path:
    return runtime_path("FLUENTFLOW_CONFIG_PATH", "fluentflow_config.json")


def default_job_db_path() -> Path:
    return runtime_path("FLUENTFLOW_JOB_DB_PATH", "fluentflow_jobs.sqlite")


def default_event_db_path() -> Path:
    return runtime_path("FLUENTFLOW_EVENT_DB_PATH", "fluentflow_events.sqlite")


def default_source_dir() -> Path:
    return runtime_path("FLUENTFLOW_SOURCE_DIR", "sources")


def default_huggingface_home() -> Path:
    """The Hugging Face folder when ``HF_HOME`` names none."""
    return Path.home() / ".cache" / "huggingface"


def huggingface_home() -> Path:
    """Where the Hugging Face cache starts: ``HF_HOME``, else the default."""
    home = (os.environ.get("HF_HOME") or "").strip()
    return Path(home).expanduser() if home else default_huggingface_home()


def huggingface_cache_root() -> Path:
    """The Hugging Face hub cache, where the speech models really live.

    The same rule ``huggingface_hub.constants`` uses: ``HF_HUB_CACHE`` when
    set, else ``HF_HOME/hub``, else ``~/.cache/huggingface/hub``. Reporting
    ``HF_HOME`` itself points one level above the models (2026-11-29).
    """
    explicit = (os.environ.get("HF_HUB_CACHE") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return huggingface_home() / "hub"


def default_diarization_model_dir() -> Path:
    """Where the speaker-diarization model files live.

    Holds ``segmentation.onnx`` and ``embedding.onnx`` for the default
    sherpa-onnx backend, put there by `scripts/fetch_diarization_models.py`
    (the installers run it).
    """
    return runtime_path("FLUENTFLOW_DIARIZATION_MODEL_DIR", "models", "speaker")


def default_pyannote_model_dir() -> Path:
    """Where the optional pyannote backend's model files live.

    Filled by `scripts/fetch_pyannote_models.py` (``config.yaml`` plus two
    checkpoints, from ModelScope). Only used with
    ``FLUENTFLOW_SPEAKER_BACKEND=pyannote``.
    """
    return runtime_path("FLUENTFLOW_PYANNOTE_MODEL_DIR", "models", "pyannote")


def default_artifact_dir() -> Path:
    return runtime_path("FLUENTFLOW_ARTIFACT_DIR", "artifacts")


def default_edited_transcript_dir() -> Path:
    return runtime_path("FLUENTFLOW_EDITED_TRANSCRIPT_DIR", "edited_transcripts")


def default_transcript_edit_records_dir() -> Path:
    return runtime_path("FLUENTFLOW_TRANSCRIPT_EDIT_RECORDS_DIR", "transcript_edit_records")


def default_video_source_dir() -> Path:
    return runtime_path("FLUENTFLOW_VIDEO_SOURCE_DIR", "video_sources")


def bundled_tools_bin() -> Path:
    """Where the installer puts the tools it downloads (FFmpeg, uv).

    The installer downloads them here instead of going through a package manager
    that would ask for a password, so an agent can install FluentFlow unattended.
    """
    return app_data_root() / "bin"


def put_bundled_tools_on_path() -> None:
    """Put the installer's tool directory first on PATH.

    Prepended, so a downloaded FFmpeg is found by every ``shutil.which`` and
    subprocess call; skipped when the directory does not exist, so a machine
    whose FFmpeg came from elsewhere is unaffected.
    """
    directory = bundled_tools_bin()
    if not directory.is_dir():
        return
    entries = os.environ.get("PATH", "").split(os.pathsep)
    if str(directory) not in entries:
        os.environ["PATH"] = os.pathsep.join([str(directory), *[e for e in entries if e]])


# The folders a running service must keep: the data folder, the speech models,
# and every folder below the data folder the service reads or writes. Nothing
# here is a name a service is expected to change while it runs.
_PINNED_FOLDERS = (
    ("FLUENTFLOW_DATA_DIR", lambda: app_data_root()),
    ("HF_HOME", lambda: huggingface_home()),
    ("HF_HUB_CACHE", lambda: huggingface_cache_root()),
    ("FLUENTFLOW_SOURCE_DIR", lambda: default_source_dir()),
    ("FLUENTFLOW_ARTIFACT_DIR", lambda: default_artifact_dir()),
    ("FLUENTFLOW_EDITED_TRANSCRIPT_DIR", lambda: default_edited_transcript_dir()),
    ("FLUENTFLOW_TRANSCRIPT_EDIT_RECORDS_DIR", lambda: default_transcript_edit_records_dir()),
    ("FLUENTFLOW_VIDEO_SOURCE_DIR", lambda: default_video_source_dir()),
    ("FLUENTFLOW_DIARIZATION_MODEL_DIR", lambda: default_diarization_model_dir()),
    ("FLUENTFLOW_PYANNOTE_MODEL_DIR", lambda: default_pyannote_model_dir()),
)


def pin_running_paths(port: int | None = None) -> dict[str, str]:
    """Fix where this process keeps its files, by writing those places into its
    own environment. Call once, when the service starts.

    ``.env`` can be rewritten while the service runs (an agent's
    ``update_environment`` does, and a person may edit it). Two readers fill in
    names the process does not have — ``load_project_env`` (``workflow_status``
    calls it on every request) and python-dotenv (``ai_summarizer`` calls it
    before writing a note) — so a folder the service did not start with would
    otherwise move part of its storage mid-run while the task database stayed
    where it was imported. The service has taken ``.env``'s values already
    (``load_project_env`` ran first); writing them back changes nothing except
    that those two readers can no longer fill them in a second time. A process
    started from this one inherits the same places.

    The three ``*_PATH`` settings (settings file, task database, event
    database) are deliberately left alone: the two databases froze their path
    when this process imported them, and the settings file's carry-over from
    its old place asks whether that name was set (``local_config``), which
    pinning would answer wrongly.

    ``port`` is pinned when the caller knows it (the launcher's own entry
    point); an empty environment is not given the default, since a service
    started on another port would then be told the wrong one.
    """
    from backend.core.output_folder import LINK_ROOT_ENV, link_root

    pinned: dict[str, str] = {}
    for name, fallback in (*_PINNED_FOLDERS, (LINK_ROOT_ENV, link_root)):
        value = (os.environ.get(name) or "").strip()
        if value:
            # Exactly as this process already has it: text rewritten here (an
            # absolute form of a relative path, say) would make the line in
            # .env look changed to the next reader.
            pinned[name] = value
            continue
        pinned[name] = os.path.abspath(os.path.expanduser(str(fallback())))
        PINNED_BY_SERVICE.add(name)
    if port is not None:
        pinned["FLUENTFLOW_LOCAL_PORT"] = str(port)
        if not (os.environ.get("FLUENTFLOW_LOCAL_PORT") or "").strip():
            PINNED_BY_SERVICE.add("FLUENTFLOW_LOCAL_PORT")
    os.environ.update(pinned)
    return pinned
