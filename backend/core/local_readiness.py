"""Local-edition startup readiness checks.

One source of truth for "can this machine actually run FluentFlow Local":
the composition root logs failures at startup, and the launcher / CLI script
(`scripts/check_local_readiness.py`) prints the same report before booting.

Checks must not load a model, download anything, or reach the network: this
report runs on every launch, and a check that fetched 3GB to answer a question
would be worse than the failure it was meant to report. The transcription
checks below do import the engine module — asking a lighter question elsewhere
is how an installer ends up downloading one model while a run loads another.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
from dataclasses import dataclass

from backend.core.frontend_paths import local_frontend_index_path
from backend.core.runtime_paths import app_data_root
from backend.core.windows_gpu_runtime import inspect_windows_gpu_runtime


@dataclass(frozen=True)
class ReadinessCheck:
    name: str
    ok: bool
    required: bool
    detail: str


def _module_available(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _av_conflict() -> str | None:
    """Why transcription would fail on the installed av, or None.

    faster-whisper 1.2.1 and earlier pass ``metadata_errors`` to ``av.open``,
    which av 19 removed; every transcription then fails at its first step with
    a TypeError. requirements-local.txt caps av below 19, and this catches an
    environment installed before the cap.
    """
    from importlib import metadata

    try:
        av_major = int(metadata.version("av").split(".")[0])
        fw_version = metadata.version("faster-whisper")
    except (metadata.PackageNotFoundError, ValueError):
        return None
    fw_parts = tuple(int(part) for part in fw_version.split(".")[:3] if part.isdigit())
    if av_major >= 19 and fw_parts <= (1, 2, 1):
        return (
            f"av {metadata.version('av')} 和 faster-whisper {fw_version} 不兼容，转录会在读取音频时失败。"
            "请在项目目录运行：python -m pip install \"av<19\"（Windows 为 .venv\\Scripts\\python.exe -m pip install \"av<19\"）。"
        )
    return None


def _data_dir_writable() -> tuple[bool, str]:
    root = app_data_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=root, prefix=".fluentflow-write-check-") as probe:
            probe.write(b"ok")
        return True, f"数据目录可写：{root}"
    except OSError as exc:
        return False, f"数据目录不可写（{root}）：{exc}。可用 FLUENTFLOW_DATA_DIR 指定其他目录。"


def _ffmpeg_install_hint() -> str:
    if sys.platform.startswith("win"):
        return "重新运行安装脚本（launchers\\windows\\setup-local.ps1）会自动下载；也可以自己安装（例如 winget install Gyan.FFmpeg），然后重新打开启动器。"
    return "请先安装 ffmpeg（macOS 执行 brew install ffmpeg）。"


def _transcription_checks() -> list[ReadinessCheck]:
    """Which lane will run, and whether its weights are already here.

    Both are reported rather than inferred. "Is it using the Apple GPU" was
    answerable only from a line the installer printed once and nobody can see
    again, and "why is my first video taking so long" had no answer at all
    while a multi-gigabyte download was the reason.

    Neither is required: a missing model downloads itself on first use, and the
    slow lane still transcribes. They are here so that both facts are visible
    before a user waits on them.
    """
    try:
        from backend.core.local_stt import resolve_local_stt_engine, resolve_stt_device
        from backend.core.local_stt_assets import is_downloaded, planned_model
    except Exception as exc:  # noqa: BLE001 - the faster-whisper check above already said so
        return [ReadinessCheck(
            name="stt-engine",
            ok=False,
            required=False,
            detail=f"无法确定本地转录引擎：{exc}",
        )]

    checks: list[ReadinessCheck] = []
    lane, lane_reason = resolve_local_stt_engine()
    if lane == "mlx":
        engine_detail = "Apple 芯片加速（mlx-whisper）"
    else:
        # The device, not the missing MLX lane, is what decides the speed here:
        # a Windows machine with an NVIDIA card used to read "CPU" because MLX
        # is macOS-only, while its transcription ran on the GPU.
        device, device_reason = resolve_stt_device()
        if device.startswith("cuda"):
            engine_detail = "NVIDIA 显卡加速（faster-whisper）"
        else:
            reasons = [reason for reason in (
                lane_reason if sys.platform == "darwin" else None, device_reason,
            ) if reason]
            engine_detail = "CPU（faster-whisper）" + (f"：{'；'.join(reasons)}" if reasons else "")
    checks.append(ReadinessCheck(name="stt-engine", ok=True, required=False, detail=engine_detail))

    try:
        plan = planned_model()
        present = is_downloaded(plan)
    except Exception as exc:  # noqa: BLE001 - never fail a launch over a status line
        checks.append(ReadinessCheck(
            name="stt-model",
            ok=False,
            required=False,
            detail=f"无法确定转录模型状态：{exc}",
        ))
        return checks

    if present:
        detail = f"{plan.model_size} 已下载（{plan.repo_id}）"
        if plan.downgraded:
            detail += f"；这台机器跑不动 {plan.requested_size}，已按 {plan.model_size} 准备"
    else:
        detail = (
            f"转录模型 {plan.model_size} 尚未下载（{plan.repo_id}）。"
            "第一次转录会自动下载，需要几 GB 空间和一段等待；"
            "也可以先运行 python scripts/stt_model.py fetch 下好。"
            "服务启动时和 fetch 时都会先探一下 huggingface.co，连不上就改用镜像源；"
            "探测也失败时加 --mirror 直接走镜像。"
        )
    checks.append(ReadinessCheck(name="stt-model", ok=present, required=False, detail=detail))
    return checks


def run_readiness_checks() -> list[ReadinessCheck]:
    checks: list[ReadinessCheck] = []

    ffmpeg = shutil.which("ffmpeg")
    checks.append(ReadinessCheck(
        name="ffmpeg",
        ok=bool(ffmpeg),
        required=True,
        detail=(f"已找到：{ffmpeg}" if ffmpeg
                else f"未找到 ffmpeg：{_ffmpeg_install_hint()}"),
    ))

    ffprobe = shutil.which("ffprobe")
    checks.append(ReadinessCheck(
        name="ffprobe",
        ok=bool(ffprobe),
        required=True,
        detail=(f"已找到：{ffprobe}" if ffprobe
                else f"未找到 ffprobe：它随 ffmpeg 一起安装。{_ffmpeg_install_hint()}"),
    ))

    fw = _module_available("faster_whisper")
    checks.append(ReadinessCheck(
        name="faster-whisper",
        ok=fw,
        required=True,
        detail=("本地转录引擎可用" if fw
                else "未安装 faster-whisper：请运行 pip install -r requirements-local.txt。"),
    ))

    av_conflict = _av_conflict()
    if av_conflict:
        checks.append(ReadinessCheck(name="av", ok=False, required=True, detail=av_conflict))

    ytdlp = _module_available("yt_dlp")
    checks.append(ReadinessCheck(
        name="yt-dlp",
        ok=ytdlp,
        required=False,
        detail=("视频链接解析可用" if ytdlp
                else "未安装 yt-dlp：视频链接功能不可用；本机文件不受影响。"),
    ))

    bundle = local_frontend_index_path()
    checks.append(ReadinessCheck(
        name="frontend-bundle",
        ok=bundle.exists(),
        required=False,
        detail=(f"本地前端已构建：{bundle}" if bundle.exists()
                else "本地前端未构建：请运行 npm run build:frontend（API 仍可用）。"),
    ))

    writable, detail = _data_dir_writable()
    checks.append(ReadinessCheck(name="data-dir", ok=writable, required=True, detail=detail))

    checks.extend(_transcription_checks())

    # Not required: without it transcription still runs, just on the CPU. It is
    # reported so that "why is this so slow" has an answer here rather than in
    # a log line nobody reads.
    if sys.platform.startswith("win"):
        gpu_runtime = inspect_windows_gpu_runtime()
        checks.append(ReadinessCheck(
            name="windows-gpu-runtime",
            ok=gpu_runtime.ready,
            required=False,
            detail=(
                "NVIDIA 显卡转录需要的运行库已装好。"
                if gpu_runtime.ready
                else f"缺少 NVIDIA 显卡转录需要的运行库（{', '.join(gpu_runtime.missing_dlls)}），"
                f"转录会用 CPU，慢一些。要用显卡，在项目目录运行：{gpu_runtime.install_hint}"
            ),
        ))

    return checks


def failed_required_checks(checks: list[ReadinessCheck]) -> list[ReadinessCheck]:
    return [check for check in checks if check.required and not check.ok]


def format_report(checks: list[ReadinessCheck]) -> str:
    lines = []
    for check in checks:
        mark = "OK " if check.ok else ("FAIL" if check.required else "WARN")
        lines.append(f"[{mark}] {check.name}: {check.detail}")
    return "\n".join(lines)
