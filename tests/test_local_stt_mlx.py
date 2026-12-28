"""Tests for the Apple-Silicon transcription lane and the choice between lanes.

None of these require mlx-whisper to be installed: the package only exists on
Apple Silicon, and CI runs on Linux, so availability and failure are both
simulated. What is actually being pinned here is that the product keeps working
when the fast lane is absent or broken, and that the guards the CPU lane has are
not quietly missing from the fast one.
"""

from __future__ import annotations

import unittest
from unittest import mock

import numpy as np

from backend.core import local_stt, local_stt_mlx
from backend.core.local_stt import TranscriptSegment


class TestEngineResolution(unittest.TestCase):
    def test_explicit_cpu_never_consults_mlx(self) -> None:
        with mock.patch.object(local_stt_mlx, "unavailable_reason") as probe:
            self.assertEqual(local_stt.resolve_local_stt_engine("cpu"), ("faster_whisper", None))
            probe.assert_not_called()

    def test_auto_takes_mlx_when_available(self) -> None:
        with mock.patch.object(local_stt_mlx, "unavailable_reason", return_value=None):
            self.assertEqual(local_stt.resolve_local_stt_engine("auto"), ("mlx", None))

    def test_auto_falls_back_and_reports_why(self) -> None:
        with mock.patch.object(local_stt_mlx, "unavailable_reason", return_value="没装"):
            lane, reason = local_stt.resolve_local_stt_engine("auto")
        self.assertEqual(lane, "faster_whisper")
        self.assertEqual(reason, "没装")

    def test_demanding_mlx_falls_back_rather_than_failing(self) -> None:
        """A missing fast lane must cost speed, never the user's transcription."""
        with mock.patch.object(local_stt_mlx, "unavailable_reason", return_value="没装"):
            lane, reason = local_stt.resolve_local_stt_engine("mlx")
        self.assertEqual(lane, "faster_whisper")
        self.assertEqual(reason, "没装")

    def test_environment_sets_the_default_and_the_caller_overrides_it(self) -> None:
        with mock.patch.dict("os.environ", {"FLUENTFLOW_LOCAL_STT_ENGINE": "cpu"}):
            with mock.patch.object(local_stt_mlx, "unavailable_reason", return_value=None):
                self.assertEqual(local_stt.resolve_local_stt_engine()[0], "faster_whisper")
                self.assertEqual(local_stt.resolve_local_stt_engine("mlx")[0], "mlx")

    def test_unknown_engine_name_falls_back_to_auto(self) -> None:
        with mock.patch.object(local_stt_mlx, "unavailable_reason", return_value=None):
            self.assertEqual(local_stt.resolve_local_stt_engine("nonsense")[0], "mlx")


class TestUnavailableReason(unittest.TestCase):
    def test_non_mac_is_rejected_before_importing_anything(self) -> None:
        with mock.patch("platform.system", return_value="Linux"):
            reason = local_stt_mlx.unavailable_reason()
        self.assertIn("macOS", str(reason))

    def test_intel_mac_is_rejected(self) -> None:
        with mock.patch("platform.system", return_value="Darwin"), \
             mock.patch("platform.machine", return_value="x86_64"):
            reason = local_stt_mlx.unavailable_reason()
        self.assertIn("Apple", str(reason))


class TestSpeechRuns(unittest.TestCase):
    """The fast lane's silence handling, which is the reason it is safe to use.

    Whisper invents text on silent windows and, with context carried forward,
    repeats the invention for minutes. faster-whisper avoids this with a VAD
    filter; MLX has none, so this lane finds the speech itself. If this logic
    regresses, the fast lane starts producing the repeated-phrase transcripts
    the CPU lane never produced.
    """

    def _runs(self, stamps, seconds=30.0):
        audio = np.zeros(int(seconds * local_stt_mlx.SAMPLE_RATE), dtype=np.float32)
        with mock.patch.object(local_stt_mlx, "_vad_speech_timestamps", return_value=stamps):
            return local_stt_mlx._speech_runs(audio, None)

    def test_default_threshold_is_lowered_and_explicit_override_wins(self) -> None:
        audio = np.zeros(16000 * 5, dtype=np.float32)
        seen = []

        def fake_ts(_audio, options):
            seen.append(options)
            return []

        with mock.patch.object(local_stt_mlx, "_vad_speech_timestamps", side_effect=fake_ts):
            local_stt_mlx._speech_runs(audio, {"min_silence_duration_ms": 500})
            local_stt_mlx._speech_runs(audio, {"threshold": 0.6, "min_silence_duration_ms": 350})

        self.assertAlmostEqual(seen[0].threshold, 0.35)
        self.assertEqual(seen[0].min_silence_duration_ms, 500)
        self.assertAlmostEqual(seen[1].threshold, 0.6)
        self.assertEqual(seen[1].min_silence_duration_ms, 350)

    def test_vad_timestamps_single_call_on_short_audio(self) -> None:
        sr = local_stt_mlx.SAMPLE_RATE
        audio = np.zeros(8 * sr, dtype=np.float32)
        calls = []

        def fake_get(chunk, options, sampling_rate=16000):
            calls.append(len(chunk))
            return [{"start": sr, "end": 3 * sr}]

        with mock.patch("faster_whisper.vad.get_speech_timestamps", side_effect=fake_get):
            stamps = local_stt_mlx._vad_speech_timestamps(audio, object())

        self.assertEqual(calls, [8 * sr])
        self.assertEqual(stamps, [{"start": sr, "end": 3 * sr}])

    def test_vad_timestamps_reset_in_overlapping_windows(self) -> None:
        sr = local_stt_mlx.SAMPLE_RATE
        audio = np.zeros(25 * sr, dtype=np.float32)
        slices = []

        def fake_get(chunk, options, sampling_rate=16000):
            slices.append(len(chunk))
            idx = len(slices)
            if idx == 1:
                # 0..8s
                return [{"start": 1 * sr, "end": 4 * sr}]
            if idx == 2:
                # slice is 6..16s (pos=8s, warmup=6..8s):
                # first stamp sits wholly inside warmup (dropped),
                # second crosses pos=8s (clamped to 8s..11s).
                return [
                    {"start": 0, "end": 2 * sr},
                    {"start": 1 * sr, "end": 5 * sr},
                ]
            if idx == 3:
                # slice is 14..24s (pos=16s): stamp at 18..22s
                return [{"start": 4 * sr, "end": 8 * sr}]
            # slice is 22..25s (pos=24s): stamp at 24..25s
            return [{"start": 2 * sr, "end": 3 * sr}]

        with mock.patch("faster_whisper.vad.get_speech_timestamps", side_effect=fake_get):
            stamps = local_stt_mlx._vad_speech_timestamps(audio, object())

        self.assertEqual(slices, [8 * sr, 10 * sr, 10 * sr, 3 * sr])
        self.assertEqual(
            stamps,
            [
                {"start": 1 * sr, "end": 4 * sr},
                {"start": 8 * sr, "end": 11 * sr},
                {"start": 18 * sr, "end": 22 * sr},
                {"start": 24 * sr, "end": 25 * sr},
            ],
        )

    def test_silence_between_runs_is_excluded(self) -> None:
        sr = local_stt_mlx.SAMPLE_RATE
        runs = self._runs([
            {"start": 2 * sr, "end": 4 * sr},
            {"start": 20 * sr, "end": 25 * sr},
        ])
        self.assertEqual(len(runs), 2)
        # the 16 silent seconds in the middle never reach the model
        self.assertLess(runs[0][1], runs[1][0])
        self.assertGreater(runs[1][0] - runs[0][1], 10)

    def test_runs_are_padded_but_clamped_to_the_audio(self) -> None:
        sr = local_stt_mlx.SAMPLE_RATE
        runs = self._runs([{"start": 0, "end": 30 * sr}], seconds=30.0)
        self.assertEqual(runs[0][0], 0.0)
        self.assertEqual(runs[0][1], 30.0)

    def test_a_short_pause_does_not_become_a_decode_boundary(self) -> None:
        sr = local_stt_mlx.SAMPLE_RATE
        runs = self._runs([
            {"start": 1 * sr, "end": 3 * sr},
            {"start": int(3.2 * sr), "end": 6 * sr},
        ])
        self.assertEqual(len(runs), 1, "a 0.2s gap inside a sentence must not split it")

    def test_a_click_is_not_a_speech_run(self) -> None:
        sr = local_stt_mlx.SAMPLE_RATE
        runs = self._runs([{"start": sr, "end": sr + int(0.05 * sr)}])
        self.assertEqual(runs, [])

    def test_all_silence_yields_nothing(self) -> None:
        self.assertEqual(self._runs([]), [])


class TestFieldsSurviveNormalization(unittest.TestCase):
    """Word timings and speakers must survive the post-processing steps.

    `_simplify_segments` used to rebuild each segment from three fields, which
    silently dropped both. Word timings are the expensive kind of loss: nothing
    downstream can rebuild them, so losing them means transcribing again.
    """

    def test_simplify_keeps_words_and_speaker(self) -> None:
        segments = (
            TranscriptSegment(
                start=0,
                end=1,
                text="現在",
                speaker="A",
                words=({"start": 0.0, "end": 0.5, "text": "現", "conf": 0.9},),
            ),
        )
        out = local_stt._simplify_segments(segments)
        self.assertEqual(out[0].text, "现在")
        self.assertEqual(out[0].speaker, "A")
        self.assertIsNotNone(out[0].words)
        self.assertEqual(out[0].words[0]["text"], "现")
        self.assertEqual(out[0].words[0]["conf"], 0.9)

    def test_collect_takes_dict_words_and_ignores_other_shapes(self) -> None:
        dict_words = local_stt_mlx.RawSegment(
            start=0, end=1, text="你好",
            words=({"start": 0.0, "end": 0.4, "text": "你"},),
        )
        collected, _ = local_stt._collect_segments([dict_words])
        self.assertIsNotNone(collected[0].words)

        class FasterWhisperish:
            start, end, text = 0.0, 1.0, "你好"
            words = [("not", "a", "dict")]

        collected, _ = local_stt._collect_segments([FasterWhisperish()])
        self.assertIsNone(collected[0].words)


class TestFallbackOnFailure(unittest.TestCase):
    def test_a_broken_fast_lane_returns_none_instead_of_raising(self) -> None:
        """Callers fall back on None; an exception here would fail the job."""
        with mock.patch.object(local_stt_mlx, "transcribe", side_effect=RuntimeError("boom")):
            result = local_stt._transcribe_with_mlx(
                __import__("pathlib").Path(__file__),
                model_size="medium",
                vad_filter=True,
                language="zh",
                speed_profile="balanced",
                hotwords=None,
                initial_prompt=None,
                transcribe_kwargs={},
                word_timestamps=False,
                on_progress=None,
                on_status=None,
            )
        self.assertIsNone(result)


class TestRecordingLanguage(unittest.TestCase):
    """Each run detects its own language; the recording's is the one most speech had."""

    def _run(self, detections, language=None):
        import sys
        import tempfile
        import types

        calls = iter(detections)

        def fake_transcribe(clip, **kwargs):
            run_language, text = next(calls)
            return {"language": run_language, "segments": [{"start": 0.0, "end": 1.0, "text": text}]}

        fake_mlx = types.SimpleNamespace(transcribe=fake_transcribe)
        runs = [(0.0, 20.0), (20.0, 600.0), (600.0, 1200.0)][: len(detections)]
        with tempfile.NamedTemporaryFile(suffix=".wav") as audio_file, \
                mock.patch.dict(sys.modules, {"mlx_whisper": fake_mlx}), \
                mock.patch("faster_whisper.audio.decode_audio", return_value=np.zeros(16000 * 1200, dtype=np.float32)), \
                mock.patch.object(local_stt_mlx, "_speech_runs", return_value=runs):
            segments, info, _ = local_stt_mlx.transcribe(audio_file.name, language=language)
        return [segment.text for segment in segments], info.language

    def test_an_intro_jingle_does_not_decide_the_language(self) -> None:
        texts, detected = self._run([("en", "Thank you."), ("zh", "同学你好"), ("zh", "欢迎选修")])

        self.assertEqual(detected, "zh")
        self.assertEqual(texts, ["同学你好", "欢迎选修"], "the jingle's stock line goes too")

    def test_real_words_in_another_language_are_kept(self) -> None:
        texts, detected = self._run([("en", "Agent harness"), ("zh", "我们来讲"), ("zh", "自我学习")])

        self.assertEqual(detected, "zh")
        self.assertIn("Agent harness", texts)

    def test_a_thank_you_in_the_recordings_own_language_is_kept(self) -> None:
        texts, detected = self._run([("en", "Hello everyone"), ("en", "Thank you.")])

        self.assertEqual(detected, "en")
        self.assertEqual(texts, ["Hello everyone", "Thank you."])

    def test_a_language_the_caller_chose_is_not_second_guessed(self) -> None:
        texts, detected = self._run([("en", "Thank you."), ("zh", "同学你好")], language="zh")

        self.assertEqual(detected, "zh")
        self.assertIn("Thank you.", texts)

    def _detect_with_probs(self, sample_probs, runs, audio_seconds=600):
        import sys
        import types

        seen_clips = []
        seq = iter(sample_probs)

        class FakeModel:
            dims = types.SimpleNamespace(n_mels=80)

            def detect_language(self, _mel):
                return None, next(seq)

        class Holder:
            @classmethod
            def get_model(cls, _path, _dtype):
                return FakeModel()

        def fake_mel(clip, n_mels, padding):
            seen_clips.append(len(clip))
            return np.zeros((10, n_mels), dtype=np.float32)

        fake_transcribe = types.SimpleNamespace(
            ModelHolder=Holder, mx=types.SimpleNamespace(float16="float16"),
        )
        fake_audio = types.SimpleNamespace(
            log_mel_spectrogram=fake_mel,
            pad_or_trim=lambda arr, length, axis=-2: arr,
            N_SAMPLES=480000,
            N_FRAMES=3000,
        )
        audio = np.zeros(local_stt_mlx.SAMPLE_RATE * audio_seconds, dtype=np.float32)
        with mock.patch.dict(sys.modules, {
            "mlx_whisper.transcribe": fake_transcribe,
            "mlx_whisper.audio": fake_audio,
        }):
            return local_stt_mlx._detect_recording_language(audio, runs, "repo"), seen_clips

    def test_multi_sample_language_vote_ignores_noisy_opening(self) -> None:
        probs = [
            {"en": 0.9, "zh": 0.1},
            {"zh": 0.95, "en": 0.05},
            {"zh": 0.92, "en": 0.08},
            {"zh": 0.96, "en": 0.04},
            {"zh": 0.94, "en": 0.06},
            {"zh": 0.97, "en": 0.03},
            {"zh": 0.98, "en": 0.02},
        ]
        runs = [(i * 80.0, i * 80.0 + 40.0) for i in range(7)]
        detected, clips = self._detect_with_probs(probs, runs)
        self.assertEqual(detected, "zh")
        self.assertEqual(len(clips), 7)

    def test_balanced_bilingual_samples_stay_unlocked(self) -> None:
        probs = [
            {"zh": 0.95, "en": 0.05},
            {"en": 0.95, "zh": 0.05},
            {"zh": 0.95, "en": 0.05},
            {"en": 0.95, "zh": 0.05},
        ]
        runs = [(0.0, 20.0), (20.0, 40.0), (40.0, 60.0), (60.0, 80.0)]
        detected, _ = self._detect_with_probs(probs, runs, audio_seconds=100)
        self.assertIsNone(detected)

    def test_single_long_run_samples_multiple_offsets(self) -> None:
        probs = [{"zh": 0.95, "en": 0.05}] * 7
        detected, clips = self._detect_with_probs(probs, [(0.0, 300.0)], audio_seconds=300)
        self.assertEqual(detected, "zh")
        self.assertEqual(len(clips), 7)

    def test_zero_pad_ghost_segments_and_words_are_dropped_or_clamped(self) -> None:
        import sys
        import tempfile
        import types

        def fake_transcribe(clip, **kwargs):
            return {
                "language": "zh",
                "segments": [
                    {
                        "start": -0.2,
                        "end": 7.5,
                        "text": "有效句",
                        "words": [
                            {"start": -0.1, "end": 1.0, "word": "有"},
                            {"start": 4.5, "end": 6.8, "word": "效"},
                            {"start": 6.2, "end": 8.0, "word": "越界"},
                        ],
                    },
                    {"start": 13.4, "end": 18.5, "text": "填充幻觉"},
                ],
            }

        fake_mlx = types.SimpleNamespace(transcribe=fake_transcribe)
        with tempfile.NamedTemporaryFile(suffix=".wav") as audio_file, \
                mock.patch.dict(sys.modules, {"mlx_whisper": fake_mlx}), \
                mock.patch("faster_whisper.audio.decode_audio", return_value=np.zeros(16000 * 30, dtype=np.float32)), \
                mock.patch.object(local_stt_mlx, "_speech_runs", return_value=[(10.0, 15.8)]):
            segments, _info, _ = local_stt_mlx.transcribe(
                audio_file.name, language="zh", word_timestamps=True
            )

        self.assertEqual([s.text for s in segments], ["有效句"])
        self.assertEqual(segments[0].start, 10.0)
        self.assertEqual(segments[0].end, 15.8)
        self.assertEqual(
            segments[0].words,
            (
                {"start": 10.0, "end": 11.0, "text": "有", "conf": None},
                {"start": 14.5, "end": 15.8, "text": "效", "conf": None},
            ),
        )



class TestModelLoadTiming(unittest.TestCase):
    """"Model load" is the load, not the load plus the first stretch of decoding.

    It used to be timed around the first transcribe call, which on a recording
    that is one long run of speech is nearly the whole transcription: recorded
    as 187 seconds of "model load" on a 21-minute talk.
    """

    def _run(self, *, already_loaded: bool):
        import sys
        import tempfile
        import time as _time
        import types

        class Holder:
            model = "loaded" if already_loaded else None
            model_path = "mlx-community/whisper-large-v3-mlx" if already_loaded else None

            @classmethod
            def get_model(cls, path, dtype):
                if cls.model is None or cls.model_path != path:
                    _time.sleep(0.2)
                    cls.model, cls.model_path = "loaded", path
                return cls.model

        def fake_transcribe(clip, **kwargs):
            Holder.get_model(kwargs["path_or_hf_repo"], None)
            _time.sleep(0.3)
            return {"language": "zh", "segments": [{"start": 0.0, "end": 1.0, "text": "你好"}]}

        fake_mlx = types.SimpleNamespace(transcribe=fake_transcribe)
        fake_transcribe_module = types.SimpleNamespace(
            ModelHolder=Holder, mx=types.SimpleNamespace(float16="float16"),
        )
        with tempfile.NamedTemporaryFile(suffix=".wav") as audio_file, \
                mock.patch.dict(sys.modules, {
                    "mlx_whisper": fake_mlx,
                    "mlx_whisper.transcribe": fake_transcribe_module,
                }), \
                mock.patch.object(local_stt_mlx, "resolve_repo", return_value="mlx-community/whisper-large-v3-mlx"), \
                mock.patch("faster_whisper.audio.decode_audio", return_value=np.zeros(16000 * 60, dtype=np.float32)), \
                mock.patch.object(local_stt_mlx, "_speech_runs", return_value=[(0.0, 60.0)]):
            _segments, _info, stats = local_stt_mlx.transcribe(audio_file.name, language="zh")
        return stats

    def test_the_load_is_timed_apart_from_decoding(self) -> None:
        stats = self._run(already_loaded=False)

        self.assertGreaterEqual(stats["model_load_seconds"], 0.15)
        self.assertLess(stats["model_load_seconds"], 0.3, "decoding is not counted as load")
        self.assertGreaterEqual(stats["first_run_seconds"], 0.3)

    def test_a_model_already_in_the_process_reads_as_a_cache_hit(self) -> None:
        stats = self._run(already_loaded=True)

        self.assertEqual(stats["model_load_seconds"], 0.0)

if __name__ == "__main__":
    unittest.main()


def test_the_default_size_runs_as_turbo_on_apple_silicon():
    """Owner, 2026-10-16: large-v3-turbo on this lane, 3-4x faster for about
    the same transcript; the readiness check looks for its own weights file."""
    from backend.core import local_stt_mlx

    repo = local_stt_mlx.resolve_repo("large-v3")
    assert repo == "mlx-community/whisper-large-v3-turbo"
    assert local_stt_mlx.weights_filename(repo) == "weights.safetensors"
    assert local_stt_mlx.weights_filename("mlx-community/whisper-medium-mlx") == "weights.npz"
