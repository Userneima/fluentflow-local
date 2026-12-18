"""Pytest bootstrap for FluentFlow.

Runtime storage must be redirected BEFORE any backend module is imported.
``backend.core.job_store`` and its siblings freeze their storage location into
a module constant at import time (``DEFAULT_DB_PATH = default_job_db_path()``)
and then bake that constant into every ``db_path=`` default argument, so a
fixture that sets ``FLUENTFLOW_JOB_DB_PATH`` during a test comes too late and
the writes land in the real user data directory. Conftest module import is the
last moment early enough to redirect them; `tests/test_runtime_storage_isolation.py`
guards that this file keeps doing its job.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# The phone page's publish token in a developer .env let a test's note go to
# the live site: a saved result with a Feishu link schedules a publish 20 s
# later on a thread no test patches, so long full runs left 16 blank pages
# titled 「一篇」 there (2026-12-15, 12-17; decision 6.145). Set for the whole
# run, before any backend import, so ``load_dotenv(override=False)`` keeps the
# empty value and a timer firing between tests (after a test's own fake token is
# restored) still finds none. Tests that publish set a fake token themselves.
os.environ["FLUENTFLOW_REVIEW_TOKEN"] = ""
os.environ["FLUENTFLOW_REVIEW_URL"] = "https://review.test"

# Env var -> location under the data root, mirroring backend/core/runtime_paths.py
#. Local-only paths are intentionally listed here: hosted account, OSS and
# desktop-sync stores do not exist in this repository.
RUNTIME_PATH_ENV_VARS = {
    "FLUENTFLOW_CONFIG_PATH": "fluentflow_config.json",
    "FLUENTFLOW_JOB_DB_PATH": "fluentflow_jobs.sqlite",
    "FLUENTFLOW_EVENT_DB_PATH": "fluentflow_events.sqlite",
    "FLUENTFLOW_SOURCE_DIR": "sources",
    "FLUENTFLOW_ARTIFACT_DIR": "artifacts",
    "FLUENTFLOW_EDITED_TRANSCRIPT_DIR": "edited_transcripts",
    "FLUENTFLOW_TRANSCRIPT_EDIT_RECORDS_DIR": "transcript_edit_records",
    "FLUENTFLOW_VIDEO_SOURCE_DIR": "video_sources",
    "FLUENTFLOW_DIARIZATION_MODEL_DIR": "models/speaker",
}


def _isolate_runtime_storage() -> Path:
    root = Path(tempfile.mkdtemp(prefix="fluentflow-test-runtime-"))
    os.environ["FLUENTFLOW_DATA_DIR"] = str(root)
    # The recommended-model table is not fetched from GitHub in tests.
    os.environ["FLUENTFLOW_MODEL_TABLE_URL"] = ""
    # Starlette's TestClient sends Host: testserver; the service only answers
    # requests addressed to this machine (local_http_boundary).
    os.environ["FLUENTFLOW_ALLOWED_HOSTS"] = "testserver"
    # The MCP client starts the local service when nothing answers (decision
    # 1.20). A test must never start one — a stray launcher would take a port
    # and outlive the run — so the switch is off unless a test asks for it.
    os.environ["FLUENTFLOW_MCP_AUTOSTART"] = "0"
    # Matching note sections to playback costs a model call; it is on by
    # default for a user (decision 6.106), so a test turns it off unless it
    # is about matching. Overrides the settings, as it does for a script.
    os.environ["FLUENTFLOW_NOTE_SECTION_TIMES"] = "off"

    env_file = PROJECT_ROOT / ".env"
    dotenv_keys = set(dotenv_values(env_file)) if env_file.is_file() else set()
    for name, relative in RUNTIME_PATH_ENV_VARS.items():
        if name in dotenv_keys:
            # Backend imports call ``load_dotenv(override=False)``. Clearing the
            # key would let the developer .env fill it back in with a real path,
            # so pin it inside the isolated root instead.
            os.environ[name] = str(root / relative)
        else:
            # A developer shell may export these; the data root override alone
            # would not win against a specific path.
            os.environ.pop(name, None)

    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return root


TEST_RUNTIME_ROOT = _isolate_runtime_storage()

# Importing ``backend.local_main`` chooses the model download host, and that
# choice probes the network unless HF_ENDPOINT is already set. A test run must
# not depend on huggingface.co answering, so pin the default here; the tests
# for the choice itself clear the environment and are unaffected.
os.environ.setdefault("HF_ENDPOINT", "https://huggingface.co")

# onnxruntime's usage reporting can abort a test process as it exits, and every
# abort pops a "Python quit unexpectedly" window on the owner's Mac (onnx_quiet).
# Imports nothing from the backend, so the storage redirect above still holds.
from backend.core import onnx_quiet  # noqa: E402

onnx_quiet.quiet()


@pytest.fixture(scope="session")
def test_runtime_root() -> Path:
    """Isolated data root every runtime storage path must resolve inside."""
    return TEST_RUNTIME_ROOT


@pytest.fixture(autouse=True)
def own_empty_settings_file(monkeypatch):
    """Each test starts with its own empty settings file. Saved choices
    (decision 6.31) change what a task does when it names none, so one test
    saving a provider must not decide another test's note writer."""
    # Inside the isolated runtime root, like every other runtime path.
    folder = Path(tempfile.mkdtemp(prefix="settings-", dir=TEST_RUNTIME_ROOT))
    monkeypatch.setenv("FLUENTFLOW_CONFIG_PATH", str(folder / "fluentflow_config.json"))


@pytest.fixture(autouse=True)
def isolate_local_auth_env(monkeypatch):
    """Keep developer .env auth settings from changing default API tests."""
    monkeypatch.delenv("FLUENTFLOW_AUTH_MODE", raising=False)
    monkeypatch.delenv("FLUENTFLOW_ACCOUNT_AUTH", raising=False)
    monkeypatch.delenv("FLUENTFLOW_ALLOW_SIGNUPS", raising=False)
    # A developer who turns on the local Agent API has an access token in .env,
    # and every route that takes one then answers 401 to a test client that sends
    # none: 46 failures that CI never sees, because CI has no .env. Three test
    # files had each found this and cleared it for themselves; it belongs here.
    monkeypatch.delenv("FLUENTFLOW_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("FLUENTFLOW_ACCESS_TOKENS", raising=False)
    # OAuth redirect/domain overrides must not leak from a developer .env into
    # tests that assert the default request-derived redirect_uri and base URL.
    monkeypatch.delenv("FEISHU_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.delenv("LARK_OPEN_BASE_URL", raising=False)
    # Which channel writes the visual note is a per-machine preference that a
    # developer .env may pin. Left in place it decides whether a finished task
    # "wants" a note, so the same test passes on one machine and fails on the
    # next; tests that need a channel set it themselves.
    monkeypatch.delenv("FLUENTFLOW_VISUAL_NOTE_CHANNEL", raising=False)


@pytest.fixture(autouse=True)
def no_douyin_short_link_lookup(monkeypatch):
    """Submitting a Douyin short link looks up where it points (is it an
    image post?); a test run does not reach Douyin. Tests about it patch
    ``douyin_short_link_target`` themselves."""
    from backend.core import video_source

    monkeypatch.setattr(video_source, "douyin_short_link_target", lambda url, timeout=5.0: None)


@pytest.fixture(autouse=True)
def no_download_fallback_lookup(monkeypatch):
    """When yt-dlp or the Douyin resolver fails, the second way asks Bilibili's
    API or Douyin's share page; a test run reaches neither, so the fallback
    fails as if the site said nothing. ``tests/test_video_source_fallbacks.py``
    keeps the real functions (taken at import) and fakes their requests."""
    from backend.core import video_source_fallbacks

    monkeypatch.setattr(video_source_fallbacks, "resolve_bilibili_api", lambda *_a, **_k: (None, "unavailable"))
    monkeypatch.setattr(video_source_fallbacks, "resolve_douyin_share_page", lambda *_a, **_k: (None, "unavailable"))


@pytest.fixture(autouse=True)
def software_encoder_unless_a_test_asks(monkeypatch):
    """The cut video defaults to the Mac's hardware encoder wherever there is
    one, so without this the same test renders differently on a Mac and on CI.
    Tests about the hardware encoder set the variable themselves."""
    monkeypatch.setenv("FLUENTFLOW_DEBREATH_HARDWARE_ENCODE", "0")


@pytest.fixture(autouse=True)
def reset_auth_rate_limits():
    """Per-IP auth/webhook budgets live in module state, so without this reset
    one test's registrations or failed logins would throttle the next test
    (every case shares the TestClient's 'testclient' IP)."""
    try:
        from backend.core import auth_rate_limit
    except ImportError:
        yield
        return

    auth_rate_limit.reset_rate_limits()
    yield
    auth_rate_limit.reset_rate_limits()


_ACCOUNT_PROGRAMS = {"lark-cli", "claude"}


@pytest.fixture(autouse=True)
def no_real_account_programs(monkeypatch, tmp_path_factory):
    """No test starts the developer's real ``lark-cli`` or ``claude``.

    Both act on the owner's own accounts (his Feishu documents, his Claude
    subscription). On 2026-11-19 four tests were found reading his Feishu
    through the installed lark-cli (``auth status``, ``docs +fetch``,
    ``drive metas batch_query``) because the code they reached asked whether
    lark-cli was ready. Every way the backend starts a program goes through
    ``subprocess.Popen`` (``subprocess.run`` builds one), so the check sits
    there: a program with one of these names that is not a fake under a
    temporary folder fails the test with a message saying what to patch.
    """
    import subprocess

    real_popen = subprocess.Popen
    temp_roots = tuple(
        os.path.realpath(p)
        for p in (tempfile.gettempdir(), str(TEST_RUNTIME_ROOT), str(tmp_path_factory.getbasetemp()))
    )

    class _GuardedPopen(real_popen):
        def __init__(self, args, *rest, **kwargs):
            argv = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args or [])
            program = os.fsdecode(argv[0]) if argv else ""
            if kwargs.get("shell") and isinstance(args, str):
                program = args.split()[0] if args.split() else ""
            name = os.path.basename(program)
            if name in _ACCOUNT_PROGRAMS:
                found = shutil.which(program) or program
                real = os.path.realpath(found)
                if not any(real == root or real.startswith(root + os.sep) for root in temp_roots):
                    raise RuntimeError(
                        f"a test tried to run the real {name} ({found}). Patch "
                        "lark_cli_run._run / lark_cli_ready (Feishu) or the "
                        "claude_code_note runner (Claude) instead."
                    )
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen)
    # And by default there is no lark-cli at all, so "is Feishu set up?" checks
    # (health, settings, workflow status) answer the same on every machine.
    # Tests about lark-cli give it a fake path themselves.
    from backend.core import lark_cli_run

    monkeypatch.setattr(lark_cli_run, "_resolve_lark_cli_bin", lambda explicit=None: explicit or None)


@pytest.fixture(autouse=True)
def no_real_claude_login_check(monkeypatch, request):
    """Tests never ask the real ``claude`` program whether it is logged in.

    The answer depends on the developer's machine, and asking takes seconds.
    Unknown (``None``) is the behaviour from before the check existed. Tests of
    the check itself mark themselves ``real_login_check`` and fake the program.
    """
    if request.node.get_closest_marker("real_login_check"):
        return
    from backend.core import claude_code_note

    claude_code_note.reset_login_cache()
    monkeypatch.setattr(claude_code_note, "login_state", lambda **_kw: None)


@pytest.fixture(autouse=True)
def no_real_coverage_checker(monkeypatch, request):
    """Tests never send a finished note to a real model to be checked for gaps.

    Which model would answer depends on the keys in a developer's .env; with
    none set the check is simply skipped, which is what this pins. Tests of the
    check pass their own checker, or mark themselves ``real_coverage_checker``.
    """
    if request.node.get_closest_marker("real_coverage_checker"):
        return
    from backend.core import visual_note_job

    monkeypatch.setattr(visual_note_job, "coverage_checker", lambda *_a, **_kw: None)



@pytest.fixture(autouse=True)
def _no_real_cut_judge(monkeypatch):
    """No test reaches a real model through the cut judge: on a machine signed
    in to Claude it would spend the owner's allowance."""
    from backend.core import cut_judge

    monkeypatch.setattr(cut_judge, "choose", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def _no_task_in_scope():
    """Every test starts outside any task's step. A test that starts a step on
    its own thread (``task_steps.start``) leaves that task set for the thread,
    and a later test's call would be recorded against it."""
    from backend.core import model_usage

    token = model_usage._SCOPE.set(None)
    yield
    model_usage._SCOPE.reset(token)


@pytest.fixture(autouse=True)
def _service_not_stopping():
    """Every test runs against a service that is up. A test that starts and
    stops the whole app leaves ``task_stop`` marked as shutting down, which
    freezes step records (``task_stop.shutdown``) for the tests after it."""
    from backend.core import task_stop

    task_stop.service_started()
    yield
    task_stop.service_started()
