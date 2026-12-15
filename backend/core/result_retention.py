"""Result-storage finalization shared by local and hosted media pipelines."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from backend.core.storage_cleanup import cleanup_video_source_temp_files


def finalize_completed_result_storage(task_id: str, result: dict[str, Any], metadata: dict[str, Any] | None, *, find_source_file: Callable[[str], Path | None]) -> dict[str, Any]:
    next_result = dict(result)
    artifacts = dict(next_result.get("artifacts") or {})
    if artifacts.get("playback_audio"):
        next_result["playback_audio_available"] = True
    cleanup_video_source_temp_files(metadata)
    if not find_source_file(task_id):
        next_result.update({"source_file_available": False, "source_retention_status": "not_found"})
        return next_result
    next_result.update({"source_file_available": True, "source_file_storage": "local", "source_retention_status": "retained"})
    return next_result
