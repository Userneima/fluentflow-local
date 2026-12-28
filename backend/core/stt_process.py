"""Run faster-whisper STT in a cancellable child process."""

from __future__ import annotations

import multiprocessing as mp
import os
import queue
import shutil
import tempfile
import threading
import traceback
import uuid
from contextlib import contextmanager
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, Iterator

_GAP_DIRS_LOCK = threading.Lock()
_GAP_DIRS: dict[int, tuple[BaseProcess, Path]] = {}


def _prune_gap_dirs() -> None:
    with _GAP_DIRS_LOCK:
        stale = [pid for pid, (proc, _path) in _GAP_DIRS.items() if not proc.is_alive()]
        paths = [_GAP_DIRS.pop(pid)[1] for pid in stale]
    for path in paths:
        shutil.rmtree(path, ignore_errors=True)


def _cleanup_gap_dir(process: BaseProcess | None) -> None:
    if process is None or process.pid is None:
        return
    with _GAP_DIRS_LOCK:
        entry = _GAP_DIRS.pop(process.pid, None)
    if entry is not None:
        shutil.rmtree(entry[1], ignore_errors=True)


@contextmanager
def _gap_scratch_dir(configured: str | None) -> Iterator[Path]:
    if configured:
        path = Path(configured)
        # Create exclusively with owner-only mode so shared temp dirs stay private.
        os.mkdir(path, 0o700)
        try:
            yield path
        finally:
            shutil.rmtree(path, ignore_errors=True)
    else:
        with tempfile.TemporaryDirectory(prefix="fluentflow_stt_gaps_") as tmp_dir:
            yield Path(tmp_dir)


def _safe_put(out_queue: mp.Queue, payload: dict[str, Any]) -> None:
    try:
        out_queue.put(payload)
    except Exception:
        pass


def _transcribe_worker(
    out_queue: mp.Queue,
    audio_path: str,
    options: dict[str, Any],
) -> None:
    from backend.core.local_stt import DEFAULT_MODEL_SIZE, transcribe_audio, transcribe_audio_chunked

    from backend.core.stt_coverage import (
        gap_recovered,
        merge_gap_results,
        plan_recovery,
        require_recovery,
        shift_result,
        slice_wav,
    )

    def on_progress(value: float) -> None:
        _safe_put(out_queue, {"type": "progress", "value": float(value)})

    def on_status(status: str) -> None:
        _safe_put(out_queue, {"type": "status", "status": status})

    try:
        common_kwargs = {
            "model_size": options.get("model_size") or DEFAULT_MODEL_SIZE,
            "speed_profile": options.get("speed_profile") or "accurate",
            "language": options.get("language") or "auto",
            # None lets local_stt pick for the device it lands on: float16 on an
            # NVIDIA GPU, int8 on the CPU. A fixed "int8" here ran every Windows
            # GPU transcription at the CPU's precision.
            "compute_type": options.get("compute_type") or None,
            "device": options.get("device") or "auto",
            "cpu_threads": int(options.get("cpu_threads") or 0),
            "num_workers": int(options.get("num_workers") or 1),
            "initial_prompt": options.get("initial_prompt") or None,
            "on_progress": on_progress,
            "on_status": on_status,
        }
        chunk_seconds = float(options.get("chunk_seconds") or 0)

        path = Path(audio_path)
        recognize = transcribe_audio_chunked if chunk_seconds > 0 else transcribe_audio
        if chunk_seconds > 0:
            common_kwargs["chunk_seconds"] = chunk_seconds
        result = recognize(path, **common_kwargs)
        # An empty video still belongs to the screen-text fallback.
        if result.segments or options.get("audio_only"):
            plan = plan_recovery(path, result)
            if plan:
                on_status("retrying_without_vad")
                if plan.mode == "full":
                    # A sparse intro cannot decide the language of the remaining audio.
                    result = recognize(path, vad_filter=False, **common_kwargs)
                    require_recovery(result, plan.active)
                else:
                    accepted = []
                    total_gap_seconds = sum(max(0.0, gap.end_sec - gap.start_sec) for gap in plan.gaps)
                    done_gap_seconds = 0.0
                    with _gap_scratch_dir(options.get("gap_dir")) as tmp_dir:
                        for index, gap in enumerate(plan.gaps):
                            gap_duration = max(0.0, gap.end_sec - gap.start_sec)
                            slice_path = tmp_dir / f"gap_{index:03d}.wav"
                            try:
                                if not slice_wav(path, slice_path, gap.start_sec, gap.end_sec):
                                    continue

                                def gap_progress(
                                    frac: float,
                                    *,
                                    offset: float = done_gap_seconds,
                                    span: float = gap_duration,
                                ) -> None:
                                    if total_gap_seconds > 0:
                                        clamped = max(0.0, min(float(frac or 0.0), 1.0))
                                        on_progress(min((offset + clamped * span) / total_gap_seconds, 1.0))

                                gap_kwargs = {**common_kwargs, "on_progress": gap_progress}
                                # Keep configured language (default "auto") so a sparse pass cannot lock the wrong one.
                                gap_result = recognize(slice_path, vad_filter=False, **gap_kwargs)
                                shifted = shift_result(gap_result, gap.start_sec)
                                if gap_recovered(shifted, gap.active_windows):
                                    accepted.append((gap, shifted))
                            finally:
                                slice_path.unlink(missing_ok=True)
                            done_gap_seconds += gap_duration
                            if total_gap_seconds > 0:
                                on_progress(min(done_gap_seconds / total_gap_seconds, 1.0))
                    result = merge_gap_results(result, accepted, plan.active)
        _safe_put(out_queue, {"type": "result", "result": result})
    except BaseException as exc:
        _safe_put(
            out_queue,
            {
                "type": "error",
                "error": str(exc),
                "traceback": traceback.format_exc(limit=12),
            },
        )


STT_FOLDER_ACCESS_LOST = (
    "后台服务失去了访问自己程序文件夹的权限（macOS 隐私保护），转写没法启动。"
    "退出 HourNote 再重新打开；如果还是这样，到「系统设置 → 隐私与安全性 → 文件与文件夹」，"
    "给用来启动 HourNote 的终端或应用打开「文稿」权限。"
)


def start_transcription_process(
    audio_path: str | Path,
    *,
    model_size: str,
    speed_profile: str,
    language: str,
    compute_type: str | None = None,
    device: str = "auto",
    cpu_threads: int = 0,
    num_workers: int = 1,
    audio_only: bool = False,
    chunk_seconds: float = 0,
    initial_prompt: str | None = None,
) -> tuple[BaseProcess, mp.Queue]:
    """Start STT in a subprocess and return ``(process, queue)``."""
    # Spawning asks for the current directory first. On macOS a long-running
    # backend can lose permission to its own folder (it sits under ~/Documents,
    # which is privacy-protected), and the spawn then dies with a bare
    # "[Errno 1] Operation not permitted" that retrying never fixes.
    try:
        os.getcwd()
    except PermissionError as exc:
        raise RuntimeError(STT_FOLDER_ACCESS_LOST) from exc
    _prune_gap_dirs()
    gap_dir = Path(tempfile.gettempdir()) / f"fluentflow_stt_gaps_{uuid.uuid4().hex}"
    ctx = mp.get_context("spawn")
    out_queue: mp.Queue = ctx.Queue()
    process = ctx.Process(
        target=_transcribe_worker,
        args=(
            out_queue,
            str(Path(audio_path).expanduser().resolve()),
            {
                "audio_only": audio_only,
                "model_size": model_size,
                "speed_profile": speed_profile,
                "language": language,
                "compute_type": compute_type,
                "device": device,
                "cpu_threads": cpu_threads,
                "num_workers": num_workers,
                "chunk_seconds": chunk_seconds,
                "initial_prompt": initial_prompt,
                "gap_dir": str(gap_dir),
            },
        ),
        daemon=True,
    )
    process.start()
    if process.pid is not None:
        with _GAP_DIRS_LOCK:
            _GAP_DIRS[process.pid] = (process, gap_dir)
    return process, out_queue


def drain_queue(out_queue: mp.Queue) -> list[dict[str, Any]]:
    """Return all currently available STT worker messages."""
    messages: list[dict[str, Any]] = []
    while True:
        try:
            messages.append(out_queue.get_nowait())
        except queue.Empty:
            break
    return messages


def terminate_process(process: BaseProcess | None, *, timeout: float = 2.0) -> bool:
    """Terminate a child process. Returns true if the process is no longer alive."""
    if process is None:
        return True
    if not process.is_alive():
        process.join(timeout=0)
        _cleanup_gap_dir(process)
        return True
    process.terminate()
    process.join(timeout=timeout)
    if process.is_alive():
        process.kill()
        process.join(timeout=timeout)
    alive = process.is_alive()
    if not alive:
        _cleanup_gap_dir(process)
    return not alive


__all__ = [
    "drain_queue",
    "start_transcription_process",
    "terminate_process",
]
