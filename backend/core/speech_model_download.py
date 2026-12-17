"""Whether this service is downloading the transcription model, and why one failed.

The installer leaves the model downloading in its own process, and a first
transcription fetches it when it is still missing (``local_stt``). Neither told
the page anything: someone who opened FluentFlow right after installing saw no
sign that their first recording would wait several gigabytes, and a download
that failed (no network, a full disk) was only a log line. Every download this
service makes goes through ``fetch``, so the start page and Settings (through
``workflow_status``) can say it is under way, or why it stopped, and start it
again with one click (``start``).

The state lives in this process only: a restart forgets a failure, and the next
``start`` or transcription tries again. A download the installer is still
running is not seen here; ``fetch`` started meanwhile waits on the Hugging Face
file locks and carries on from where that one is, so nothing is fetched twice.

The transcription modules are imported when asked, not with this one: the
service imports this through ``workflow_status`` at startup, and loading the
speech engine there slows every start.
"""
from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from backend.core.local_stt_assets import PlannedModel

logger = logging.getLogger(__name__)

_lock = threading.Lock()
# repo_id -> "downloading" | "failed"; repo_id -> the last failure's reason
_state: dict[str, str] = {}
_errors: dict[str, str] = {}


def fetch(plan: PlannedModel) -> None:
    """Download ``plan`` unless it is on disk, recording the attempt. Raises
    what ``ensure_downloaded`` raises, after recording it as the failure."""
    from backend.core import local_stt_assets

    if local_stt_assets.is_downloaded(plan):
        return
    key = plan.repo_id
    with _lock:
        _state[key] = "downloading"
        _errors.pop(key, None)
    try:
        local_stt_assets.ensure_downloaded(plan)
    except Exception as exc:
        with _lock:
            _state[key] = "failed"
            _errors[key] = str(exc).strip() or type(exc).__name__
        raise
    with _lock:
        _state.pop(key, None)


def start() -> dict[str, Any]:
    """Start downloading the model a transcription would load, in the
    background, unless it is here or already coming. Returns ``status()``."""
    from backend.core import local_stt_assets

    plan = local_stt_assets.planned_model()
    if local_stt_assets.is_downloaded(plan):
        return status()
    # Checked and marked under one hold, so two pages opening together start
    # one download.
    with _lock:
        busy = _state.get(plan.repo_id) == "downloading"
        if not busy:
            _state[plan.repo_id] = "downloading"
            _errors.pop(plan.repo_id, None)
    if busy:
        return status()

    def run() -> None:
        try:
            fetch(plan)
        except Exception as exc:  # noqa: BLE001 - recorded for the page by fetch
            logger.warning("转录模型下载没有成功：%s", exc)

    threading.Thread(target=run, name="speech-model-download", daemon=True).start()
    return status()


def status() -> dict[str, Any]:
    """{ready, downloading, error, model}: whether the model a transcription
    would load is on disk, whether this service is fetching it, and the last
    failure's reason ('' when none)."""
    from backend.core import local_stt_assets

    plan = local_stt_assets.planned_model()
    ready = local_stt_assets.is_downloaded(plan)
    with _lock:
        state = _state.get(plan.repo_id)
        error = _errors.get(plan.repo_id, "")
    return {
        "ready": ready,
        "downloading": not ready and state == "downloading",
        "error": "" if ready or state != "failed" else error,
        "model": plan.model_size,
    }


__all__ = ["fetch", "start", "status"]
