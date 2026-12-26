"""A loud long recording with just a few words must not be marked complete."""
import queue
import sys
import types
import wave

import numpy as np
import pytest

from backend.core import local_stt, local_stt_mlx, stt_process
from backend.core.local_error_diagnostics import diagnose_error


def recording(tmp_path, active=10):
    path = tmp_path / "voice.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        for i in range(10):
            wav.writeframes(np.full(30 * 16000, 500 if i < active else 0, dtype="<i2").tobytes())
    return path


def transcript(lines):
    segments = tuple(local_stt.TranscriptSegment(i * 30, i * 30 + 4, line) for i, line in enumerate(lines))
    return local_stt.TranscriptionResult(" ".join(lines), segments, "zh", None, 300)


def run(monkeypatch, path, responses, **options):
    events = queue.Queue()
    passes = []
    def recognize(path, **kwargs):
        assert kwargs["language"] == options.get("language", "auto")
        passes.append(kwargs.get("vad_filter", True))
        return transcript(responses[len(passes)-1])

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    monkeypatch.setattr(local_stt, "transcribe_audio_chunked", recognize)
    stt_process._transcribe_worker(events, str(path), options)
    return passes, list(events.queue)[-1]


LINES = "今天讨论制作方法 先看用户的选择 展示第一份案例 反馈如何收集 页面需要改进 接下来讨论细节 请大家看看结果 介绍这项活动 我们明天再见 谢谢现场同学".split()


@pytest.mark.parametrize("chunk", [0, 60])
@pytest.mark.parametrize("initial", [[], ["一句话"]])
def test_one_retry_recovers_distributed_speech(tmp_path, monkeypatch, chunk, initial):
    passes, last = run(monkeypatch, recording(tmp_path), [initial, LINES], audio_only=True, chunk_seconds=chunk)
    assert passes == [True, False]
    assert last["result"].segments[-1].start == 270


@pytest.mark.parametrize("second", [[], ["残句"], ["循环文本"] * 10, ["啊" * 200 + str(i) for i in range(10)]])
def test_poor_retry_fails_with_stable_diagnosis(tmp_path, monkeypatch, second):
    passes, last = run(monkeypatch, recording(tmp_path), [["开场"], second])
    assert passes == [True, False]
    assert last["type"] == "error"
    diagnosis = diagnose_error(last["error"])
    assert diagnosis["code"] == "incomplete_transcript"
    assert diagnose_error(diagnosis["detail"]) == diagnosis


@pytest.mark.parametrize("active,lines", [(1, ["仅有一句话"]), (10, LINES), (10, [])])
def test_pauses_good_transcript_and_empty_video_keep_normal_path(tmp_path, monkeypatch, active, lines):
    passes, last = run(monkeypatch, recording(tmp_path, active), [lines])
    assert passes == [True]
    assert last["result"].text == " ".join(lines)


def test_no_filter_windows_keep_absolute_word_times(monkeypatch, tmp_path):
    def decode(clip, **kwargs):
        return {"language": "zh", "segments": [{"start": .1, "end": .8, "text": "测试",
                "words": [{"start": .2, "end": .7, "word": "测试"}]}]}
    monkeypatch.setitem(sys.modules, "mlx_whisper", types.SimpleNamespace(transcribe=decode))
    segments, info, _ = local_stt_mlx.transcribe(recording(tmp_path), vad_filter=False, word_timestamps=True)
    assert info.duration == 300
    assert [s.start for s in segments] == [0.1, 60.1, 120.1, 180.1, 240.1]
    assert segments[-1].words[0]["end"] == 240.7
