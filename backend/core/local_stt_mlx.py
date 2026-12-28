"""Apple-Silicon fast path for local transcription.

faster-whisper cannot reach the GPU on a Mac: its CTranslate2 backend has no
Metal path, so it runs int8 on the CPU cores. On this machine that measures
4.7x realtime against 15.6x for the same `medium` model under MLX, Apple's own
framework — a 3.3x difference on identical audio.

MLX only runs on Apple Silicon, so this is an extra lane rather than a
replacement: `local_stt` picks it when it is available and falls back to
faster-whisper everywhere else, and on any failure here.

The one thing MLX does not bring with it is silence handling, and that matters
more than the speed does. Whisper slices audio into fixed 30-second windows and
runs the model on every one, silent or not; on a silent window it invents text,
and with `condition_on_previous_text` left on that invention becomes context for
the next window, so a single hallucinated line can repeat for minutes. A
recording measured while building this was 47% silence and produced 70
consecutive copies of one word that way. faster-whisper avoids this with a VAD
filter, so the product has never shown the failure — shipping a faster lane
without an equivalent would have traded quality for speed silently.

So the speech regions are found first, with faster-whisper's own VAD (already a
dependency, so both lanes agree on what counts as silence), and only those
regions reach the model, each decoded with a clean context.
"""

from __future__ import annotations

import importlib
import logging
import platform
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from backend.core import whisper_stock_lines

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000

# The product exposes one local model size; these are its MLX equivalents.
#
# "large-v3" runs as large-v3-turbo on this lane (owner, 2026-10-16). Measured
# on a 10-minute stretch of a Chinese talk, twice each: 27 s and 51 s against
# 107 s and 165 s for large-v3, 3-4x faster; the two transcripts were 95% the
# same and differed on names and noisy passages, each wrong about as often as
# the other. The note step corrects misheard words from context either way, so
# the time is the deciding difference.
_MLX_REPOS: dict[str, str] = {
    "medium": "mlx-community/whisper-medium-mlx",
    "large-v3": "mlx-community/whisper-large-v3-turbo",
}
_DEFAULT_REPO = _MLX_REPOS["large-v3"]

# The file each repo keeps its weights in. The installer and the readiness
# report look for it to answer "is this model already on the disk", which they
# cannot do by importing the model without also loading it.
_WEIGHTS_FILENAMES: dict[str, str] = {
    "mlx-community/whisper-large-v3-turbo": "weights.safetensors",
}
WEIGHTS_FILENAME = "weights.npz"


def weights_filename(repo: str) -> str:
    return _WEIGHTS_FILENAMES.get(repo, WEIGHTS_FILENAME)

# Keep a little silence on each side of a speech run so word onsets and trailing
# consonants are not clipped by the cut itself.
_PAD_SECONDS = 0.4
# Runs closer together than this are decoded as one, so a natural pause inside a
# sentence does not become a decode boundary.
_MERGE_GAP_SECONDS = 0.35
# Below this a "run" is a click or a chair, not speech worth a model pass.
_MIN_RUN_SECONDS = 0.5
# Silero VAD v6 runs one continuous LSTM across the input; on far-field or
# reverberant audio its probabilities decay to zero within 10-30s. Resetting
# it across overlapping short windows keeps far-field speech audible while
# still rejecting silence and steady noise.
_VAD_THRESHOLD = 0.35
_VAD_WINDOW_SECONDS = 10.0
_VAD_STEP_SECONDS = 8.0
# Multi-sample language detection across voiced stretches stops noisy openings
# or short runs from drifting into the wrong language.
_LANG_DETECT_SAMPLES = 7
_LANG_DETECT_MIN_CONFIDENCE = 0.6


@dataclass(frozen=True)
class RawSegment:
    """Shaped like a faster-whisper segment so `_collect_segments` can consume it.

    The metadata fields are carried through rather than dropped because
    `local_stt._looks_like_low_confidence_hallucination` reads them; without
    them the fast lane would silently lose a guard the CPU lane has.
    """

    start: float
    end: float
    text: str
    no_speech_prob: float | None = None
    avg_logprob: float | None = None
    compression_ratio: float | None = None
    words: tuple[dict[str, Any], ...] | None = None


def _without_stray_outros(
    segments: list[RawSegment],
    segment_runs: list[int],
    run_languages: list[str | None],
    recording_language: str | None,
) -> list[RawSegment]:
    if not recording_language:
        return segments
    kept: list[RawSegment] = []
    for segment, run in zip(segments, segment_runs):
        run_language = run_languages[run] if run < len(run_languages) else None
        stray = run_language and run_language != recording_language
        if stray and whisper_stock_lines.is_stock_outro(segment.text):
            continue
        kept.append(segment)
    return kept


@dataclass(frozen=True)
class MlxInfo:
    duration: float | None
    language: str | None
    language_probability: float | None


def unavailable_reason() -> str | None:
    """Return why this lane cannot run here, or None when it can."""
    if platform.system() != "Darwin":
        return f"MLX 只在 macOS 上可用（当前 {platform.system()}）"
    if platform.machine() != "arm64":
        return f"MLX 需要 Apple 芯片（当前 {platform.machine()}）"
    try:
        import mlx_whisper  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - any import failure disqualifies the lane
        return f"mlx-whisper 未安装：{exc}"
    return None


def supported_sizes() -> tuple[str, ...]:
    """The sizes this lane has weights for, in the product's own vocabulary."""
    return tuple(_MLX_REPOS)


def resolve_size(model_size: str | None) -> str:
    """The size this lane will really load, which is not always the one asked for.

    `resolve_repo` already collapses an unknown size onto the default repo; this
    returns the same decision as a size, so a caller reporting "which model will
    run" cannot report one thing while `resolve_repo` downloads another.
    """
    requested = (model_size or "").strip()
    return requested if requested in _MLX_REPOS else "large-v3"


def resolve_repo(model_size: str | None) -> str:
    return _MLX_REPOS.get((model_size or "").strip(), _DEFAULT_REPO)


def _vad_speech_timestamps(audio, options) -> list[dict[str, int]]:
    """Run Silero VAD across overlapping short windows so its state resets."""
    from faster_whisper.vad import get_speech_timestamps

    total = len(audio)
    win = int(_VAD_WINDOW_SECONDS * SAMPLE_RATE)
    step = int(_VAD_STEP_SECONDS * SAMPLE_RATE)
    warm = win - step
    if total <= win:
        return list(get_speech_timestamps(audio, options, sampling_rate=SAMPLE_RATE))

    stamps: list[dict[str, int]] = []
    pos = 0
    while pos < total:
        slice_start = max(0, pos - warm)
        slice_end = min(total, pos + step)
        for stamp in get_speech_timestamps(
            audio[slice_start:slice_end], options, sampling_rate=SAMPLE_RATE
        ):
            g_start = slice_start + int(stamp["start"])
            g_end = slice_start + int(stamp["end"])
            if g_end <= pos:
                continue
            if pos > 0 and g_start < pos:
                g_start = pos
            if g_end > g_start:
                stamps.append({"start": g_start, "end": g_end})
        pos = slice_end
    return stamps


def _speech_runs(audio, vad_parameters: dict[str, Any] | None) -> list[tuple[float, float]]:
    """Speech regions in seconds, via the same VAD the faster-whisper lane uses."""
    from faster_whisper.vad import VadOptions

    options = VadOptions(**{"threshold": _VAD_THRESHOLD, **(vad_parameters or {})})
    stamps = _vad_speech_timestamps(audio, options)

    total = len(audio) / SAMPLE_RATE
    # `voiced` tracks the un-padded speech inside each run, and the minimum
    # length is judged on that. Judging the padded span instead let a 0.05s
    # click through: 0.4s of padding on each side lifted it over a 0.5s floor,
    # so the filter passed exactly the input it existed to reject.
    runs: list[list[float]] = []
    for stamp in stamps:
        speech_start = stamp["start"] / SAMPLE_RATE
        speech_end = stamp["end"] / SAMPLE_RATE
        start = max(0.0, speech_start - _PAD_SECONDS)
        end = min(total, speech_end + _PAD_SECONDS)
        if runs and start - runs[-1][1] <= _MERGE_GAP_SECONDS:
            runs[-1][1] = max(runs[-1][1], end)
            runs[-1][2] += speech_end - speech_start
        else:
            runs.append([start, end, speech_end - speech_start])
    return [(start, end) for start, end, voiced in runs if voiced >= _MIN_RUN_SECONDS]


def _sample_voiced_clips(audio, runs: list[tuple[float, float]]) -> list[Any]:
    """Extract up to `_LANG_DETECT_SAMPLES` voiced clips (<=30s each) evenly."""
    import numpy as np

    if not runs:
        return []
    total_voiced = sum(end - start for start, end in runs)
    long_runs = [(s, e) for s, e in runs if (e - s) >= 2.0]
    candidates = long_runs if sum(e - s for s, e in long_runs) >= total_voiced * 0.1 else runs
    total_cand = sum(e - s for s, e in candidates)
    if total_cand < 0.5:
        return []

    if total_cand <= 30.0:
        offsets = [0.0]
    else:
        n = min(_LANG_DETECT_SAMPLES, max(2, int(total_cand // 15) + 1))
        span = max(0.0, total_cand - 15.0)
        offsets = [span * i / (n - 1) for i in range(n)]

    clips: list[Any] = []
    for target in offsets:
        parts: list[Any] = []
        remaining = 30.0
        cursor = 0.0
        for s, e in candidates:
            dur = e - s
            if cursor + dur <= target:
                cursor += dur
                continue
            take_start = s + max(0.0, target - cursor)
            take_len = min(e - take_start, remaining)
            if take_len > 0:
                piece = audio[int(take_start * SAMPLE_RATE):int((take_start + take_len) * SAMPLE_RATE)]
                if len(piece) > 0:
                    parts.append(piece)
                    remaining -= len(piece) / SAMPLE_RATE
            cursor += dur
            if remaining <= 0.0:
                break
        if parts:
            clip = parts[0] if len(parts) == 1 else np.concatenate(parts)
            if len(clip) >= int(0.5 * SAMPLE_RATE):
                clips.append(clip)
    return clips


def _detect_recording_language(audio, runs: list[tuple[float, float]], repo: str) -> str | None:
    """Detect a single recording language by averaging probabilities across voiced samples."""
    try:
        transcribe_module = importlib.import_module("mlx_whisper.transcribe")
        audio_module = importlib.import_module("mlx_whisper.audio")
        holder = transcribe_module.ModelHolder
        mx = transcribe_module.mx
        model = holder.get_model(repo, mx.float16)
        if not (hasattr(model, "detect_language") and hasattr(model, "dims")):
            return None

        clips = _sample_voiced_clips(audio, runs)
        if not clips:
            return None

        scores: dict[str, float] = {}
        total_weight = 0.0
        for clip in clips:
            weight = min(len(clip) / SAMPLE_RATE, 30.0)
            mel = audio_module.log_mel_spectrogram(
                clip, n_mels=model.dims.n_mels, padding=audio_module.N_SAMPLES
            )
            mel_seg = audio_module.pad_or_trim(mel, audio_module.N_FRAMES, axis=-2).astype(mx.float16)
            _, probs = model.detect_language(mel_seg)
            total_weight += weight
            for code, prob in probs.items():
                scores[code] = scores.get(code, 0.0) + float(prob) * weight

        if total_weight <= 0 or not scores:
            return None
        best_lang, best_score = max(scores.items(), key=lambda item: item[1])
        confidence = best_score / total_weight
        logger.info(
            "MLX lane: multi-sample language vote across %d clip(s) -> %s (%.3f)",
            len(clips), best_lang, confidence,
        )
        return best_lang if confidence >= _LANG_DETECT_MIN_CONFIDENCE else None
    except Exception as exc:  # noqa: BLE001 - fall back to per-run auto detection
        logger.info("MLX lane: multi-sample language detection skipped: %s", exc)
        return None


def transcribe(
    audio_path: str | Path,
    *,
    model_size: str = "large-v3",
    language: str | None = None,
    initial_prompt: str | None = None,
    vad_filter: bool = True,
    vad_parameters: dict[str, Any] | None = None,
    word_timestamps: bool = False,
    on_progress: Callable[[float], None] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> tuple[tuple[RawSegment, ...], MlxInfo, dict[str, Any]]:
    """Transcribe on the Apple GPU, returning faster-whisper-shaped segments.

    `word_timestamps` is off by default because the alignment pass costs real
    time — repeated runs over the same 120s of audio measured 18%, 30% and 40%
    over the same run without it — and nothing in the product reads word timings
    yet. It is a parameter rather than a deletion because the timings cannot be
    recovered later without transcribing again, and callers that want them
    should not have to re-implement this lane to get them.
    """
    import mlx_whisper
    from faster_whisper.audio import decode_audio

    path = Path(audio_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Audio not found: {path}")

    repo = resolve_repo(model_size)
    if on_status:
        on_status("preparing_audio")
    audio = decode_audio(str(path), sampling_rate=SAMPLE_RATE)
    total_duration = len(audio) / SAMPLE_RATE

    if vad_filter:
        runs = _speech_runs(audio, vad_parameters)
    else:
        # Bound memory, cancellation latency and language drift on the rescue pass.
        runs = [(i / SAMPLE_RATE, min(i / SAMPLE_RATE + 60, total_duration))
                for i in range(0, len(audio), SAMPLE_RATE * 60)]
    if not runs:
        logger.info("MLX lane found no speech in %s", path.name)
        return (), MlxInfo(duration=total_duration, language=language, language_probability=None), {
            "engine": "mlx",
            "mlx_repo": repo,
            "speech_seconds": 0.0,
            "speech_runs": 0,
            "model_load_seconds": 0.0,
        }

    voiced = sum(b - a for a, b in runs)
    logger.info(
        "MLX lane: %.1fs of speech in %.1fs of audio across %d runs (%s)",
        voiced, total_duration, len(runs), repo,
    )

    segments: list[RawSegment] = []
    # Seconds of speech each language was detected on. With no language given,
    # every run detects its own, and taking the first run's answer let an intro
    # jingle label a Chinese lecture English — which then sent the whole
    # transcript to be "translated" (seen on two recordings, 2026-09-24/25).
    language_seconds: dict[str, float] = {}
    run_languages: list[str | None] = []
    segment_runs: list[int] = []
    # Load the model on its own clock. Left to the first transcribe call, the
    # load and that call's decoding were timed together and recorded as "model
    # load": 187 seconds on a recording that was one long run of speech, which
    # was almost all decoding. ``transcribe`` asks the same holder for the same
    # repo and precision, so this is the load it would have done anyway.
    load_seconds: float | None = None
    try:
        # The module, not the package attribute of the same name (the package
        # exports the ``transcribe`` function). Its own ``mx`` gives the
        # precision without importing mlx here a second time.
        transcribe_module = importlib.import_module("mlx_whisper.transcribe")
        holder = transcribe_module.ModelHolder
        if holder.model is not None and holder.model_path == repo:
            load_seconds = 0.0  # already in this process: what "cache hit" reads
        else:
            load_started = time.perf_counter()
            holder.get_model(repo, transcribe_module.mx.float16)
            load_seconds = round(time.perf_counter() - load_started, 3)
    except Exception as exc:  # noqa: BLE001 - only the measurement is lost
        logger.info("MLX lane: could not preload %s separately: %s", repo, exc)
    decode_language = language or _detect_recording_language(audio, runs, repo)
    started_at = time.perf_counter()
    first_run_seconds: float | None = None
    done = 0.0
    first_seen = False

    for index, (start, end) in enumerate(runs):
        clip_duration = end - start
        clip = audio[int(start * SAMPLE_RATE):int(end * SAMPLE_RATE)]
        result = mlx_whisper.transcribe(
            clip,
            path_or_hf_repo=repo,
            language=decode_language,
            initial_prompt=initial_prompt,
            word_timestamps=word_timestamps,
            # Each run decodes from a clean slate. Carrying context across runs is
            # what lets one bad line repeat for minutes.
            condition_on_previous_text=False,
        )
        if index == 0:
            first_run_seconds = round(time.perf_counter() - started_at, 3)
        run_language = decode_language or result.get("language")
        run_languages.append(run_language)
        if run_language:
            language_seconds[run_language] = language_seconds.get(run_language, 0.0) + clip_duration

        for raw in result.get("segments") or []:
            text = (raw.get("text") or "").strip()
            if not text:
                continue
            raw_start = float(raw["start"])
            raw_end = float(raw["end"])
            # mlx_whisper pads clips shorter than 30s with zeros and can invent
            # timestamps inside that padding past the real end of the clip.
            if raw_start >= clip_duration or raw_end <= 0.0:
                continue
            seg_start = max(0.0, raw_start)
            seg_end = min(clip_duration, raw_end)
            if seg_end <= seg_start:
                continue
            if not first_seen:
                first_seen = True
                if on_status:
                    on_status("transcribing_segments")
            words_list: list[dict[str, Any]] = []
            for w in raw.get("words") or []:
                if w.get("start") is None or w.get("end") is None:
                    continue
                w_raw_start = float(w["start"])
                w_raw_end = float(w["end"])
                if w_raw_start >= clip_duration or w_raw_end <= 0.0:
                    continue
                w_start = max(0.0, w_raw_start)
                w_end = min(clip_duration, w_raw_end)
                if w_end <= w_start:
                    continue
                words_list.append({
                    "start": round(w_start + start, 3),
                    "end": round(w_end + start, 3),
                    "text": str(w.get("word") or "").strip(),
                    "conf": w.get("probability"),
                })
            words = tuple(words_list)
            segment_runs.append(index)
            segments.append(
                RawSegment(
                    start=round(seg_start + start, 3),
                    end=round(seg_end + start, 3),
                    text=text,
                    no_speech_prob=raw.get("no_speech_prob"),
                    avg_logprob=raw.get("avg_logprob"),
                    compression_ratio=raw.get("compression_ratio"),
                    words=words or None,
                )
            )

        done += clip_duration
        if on_progress and voiced > 0:
            on_progress(min(done / voiced, 1.0))

    detected_language = decode_language or (
        max(language_seconds, key=language_seconds.get) if language_seconds else None
    )
    segments = _without_stray_outros(segments, segment_runs, run_languages, detected_language)
    segments.sort(key=lambda s: s.start)
    info = MlxInfo(
        duration=total_duration,
        language=detected_language,
        language_probability=None,
    )
    stats = {
        "engine": "mlx",
        "mlx_repo": repo,
        "speech_seconds": round(voiced, 2) if vad_filter else None,
        "speech_runs": len(runs),
        "model_load_seconds": load_seconds,
        "first_run_seconds": first_run_seconds,
    }
    return tuple(segments), info, stats
