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


def _wav_with_windows(path, total_windows, active_windows):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        loud = np.full(30 * 16000, 500, dtype="<i2").tobytes()
        quiet = np.zeros(30 * 16000, dtype="<i2").tobytes()
        for i in range(total_windows):
            wav.writeframes(loud if i in active_windows else quiet)
    return path


def _unique_lines(indices):
    # Deterministic varied CJK characters so the fixture does not compress like a loop.
    return [
        "".join(chr(0x4E00 + ((i * 37 + j * 131 + i * j * 7) % 3000)) for j in range(10))
        for i in indices
    ]


def _segments_for(indices, *, offset=0.0, with_words=False):
    segs = []
    for idx, text in zip(indices, _unique_lines(indices)):
        start = idx * 30.0 - offset
        words = ({"start": start + 0.2, "end": start + 1.0, "text": "词"},) if with_words else None
        segs.append(local_stt.TranscriptSegment(start, start + 4.0, text, words=words))
    return tuple(segs)


def _result_for(indices, duration, *, vad_filter=True, offset=0.0, with_words=False):
    segs = _segments_for(indices, offset=offset, with_words=with_words)
    return local_stt.TranscriptionResult(
        " ".join(s.text for s in segs), segs, "zh", None, duration, vad_filter=vad_filter
    )


def _wav_duration(path):
    with wave.open(str(path), "rb") as src:
        return src.getnframes() / src.getframerate()


def test_head_and_tail_above_ten_percent_still_triggers_full_retry(tmp_path, monkeypatch):
    # 12 of 97 active windows (12.4%) with an 82-window middle gap.
    total = 97
    path = _wav_with_windows(tmp_path / "meeting.wav", total, set(range(total)))
    head_tail = [0, 1, 2, 3, 86, 87, 90, 91, 92, 93, 94, 95]
    pass1 = _result_for(head_tail, total * 30.0)
    pass2 = _result_for(list(range(total)), total * 30.0, vad_filter=False)

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True), kwargs.get("language")))
        return pass1 if len(calls) == 1 else pass2

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(total * 30.0, True, "auto"), (total * 30.0, False, "auto")]
    assert last["type"] == "result"
    assert last["result"].vad_filter is False
    assert len(last["result"].segments) == total


@pytest.mark.parametrize("chunk", [0, 60])
def test_localized_audible_gap_uses_targeted_slice_retry(tmp_path, monkeypatch, chunk):
    # 20 active windows: 0..6 and 13..19 covered (14/20 = 70%), gap is 7..12 (6 windows = 180s).
    total = 20
    path = _wav_with_windows(tmp_path / "gap.wav", total, set(range(total)))
    keep_indices = list(range(0, 7)) + list(range(13, 20))
    gap_indices = list(range(7, 13))
    pass1 = _result_for(keep_indices, total * 30.0)
    gap_pass = _result_for(gap_indices, 180.0, vad_filter=False, offset=210.0, with_words=True)

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True), kwargs.get("language")))
        if len(calls) == 1:
            return pass1
        return gap_pass

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    monkeypatch.setattr(local_stt, "transcribe_audio_chunked", recognize)
    stt_process._transcribe_worker(events, str(path), {"chunk_seconds": chunk})
    last = list(events.queue)[-1]

    assert calls == [(600.0, True, "auto"), (180.0, False, "auto")]
    assert last["type"] == "result"
    result = last["result"]
    assert result.vad_filter is False
    assert result.speech_seconds is None
    assert len(result.segments) == total
    for idx in keep_indices:
        assert result.segments[idx].text == pass1.segments[keep_indices.index(idx)].text
    assert result.segments[7].start == 210.0
    assert result.segments[7].words[0]["start"] == 210.2
    assert result.segments[12].start == 360.0
    assert result.segments[12].words[0]["end"] == 361.0


def test_unrecoverable_noise_gap_discards_garbage_and_keeps_pass1(tmp_path, monkeypatch):
    # 30 active windows: 24/30 = 80% covered, 6-window audible music break (12..17).
    total = 30
    path = _wav_with_windows(tmp_path / "music_break.wav", total, set(range(total)))
    keep_indices = list(range(0, 12)) + list(range(18, 30))
    pass1 = _result_for(keep_indices, total * 30.0, vad_filter=True)
    garbage = local_stt.TranscriptionResult(
        "啊" * 100,
        (local_stt.TranscriptSegment(0.0, 2.0, "噪声"),),
        "en",
        None,
        180.0,
        vad_filter=False,
    )

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True)))
        return pass1 if len(calls) == 1 else garbage

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(900.0, True), (180.0, False)]
    assert last["type"] == "result"
    assert last["result"].vad_filter is True
    assert [s.text for s in last["result"].segments] == [s.text for s in pass1.segments]


def test_unrecoverable_gap_leaving_coverage_below_sixty_percent_fails(tmp_path, monkeypatch):
    # 20 active windows: 10 covered (0..4, 15..19 = 50%), 10-window audible gap (5..14).
    # Gap retry returns nothing, total coverage stays 50% (< 60%) -> incomplete_transcript.
    total = 20
    path = _wav_with_windows(tmp_path / "bad_gap.wav", total, set(range(total)))
    keep_indices = list(range(0, 5)) + list(range(15, 20))
    pass1 = _result_for(keep_indices, total * 30.0, vad_filter=True)
    empty_gap = local_stt.TranscriptionResult("", (), None, None, 300.0, vad_filter=False)

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True)))
        return pass1 if len(calls) == 1 else empty_gap

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(600.0, True), (300.0, False)]
    assert last["type"] == "error"
    assert diagnose_error(last["error"])["code"] == "incomplete_transcript"


def test_scattered_low_coverage_triggers_full_retry(tmp_path, monkeypatch):
    # 20 active windows: 6 covered evenly (0, 3, 6, 9, 12, 15 = 30%, no 6-window gap).
    total = 20
    path = _wav_with_windows(tmp_path / "scattered.wav", total, set(range(total)))
    pass1 = _result_for([0, 3, 6, 9, 12, 15], total * 30.0)
    pass2 = _result_for(list(range(total)), total * 30.0, vad_filter=False)

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True)))
        return pass1 if len(calls) == 1 else pass2

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(600.0, True), (600.0, False)]
    assert last["type"] == "result"
    assert last["result"].vad_filter is False


def test_long_silent_middle_gap_does_not_trigger_retry(tmp_path, monkeypatch):
    # 20 windows total, only 0..4 and 15..19 are audible and all 10 are covered.
    # Middle 10 windows (5..14) are digitally silent -> no retry.
    total = 20
    active = set(range(0, 5)) | set(range(15, 20))
    path = _wav_with_windows(tmp_path / "silent_break.wav", total, active)
    pass1 = _result_for(sorted(active), total * 30.0, vad_filter=True)

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True)))
        return pass1

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(total * 30.0, True)]
    assert last["type"] == "result"
    assert last["result"].vad_filter is True


def test_merged_gap_recovery_picks_majority_language_and_clears_stale_probability():
    from backend.core import stt_coverage

    active = frozenset(range(10))
    base_segs = (
        local_stt.TranscriptSegment(0.0, 10.0, "opening line"),
        local_stt.TranscriptSegment(30.0, 40.0, "second line"),
    )
    base_en = local_stt.TranscriptionResult(
        "opening line second line", base_segs, "en", 0.9, 300.0, vad_filter=True
    )
    gap_indices = list(range(2, 10))
    gap_zh = _result_for(gap_indices, 240.0, vad_filter=False)
    gap = stt_coverage.GapSpan(60.0, 300.0, frozenset(gap_indices))

    merged = stt_coverage.merge_gap_results(base_en, [(gap, gap_zh)], active)
    assert merged.language == "zh"
    assert merged.language_probability is None

    base_zh = local_stt.TranscriptionResult(
        "开场内容 第二句内容", base_segs, "zh", 0.92, 300.0, vad_filter=True
    )
    merged_same = stt_coverage.merge_gap_results(base_zh, [(gap, gap_zh)], active)
    assert merged_same.language == "zh"
    assert merged_same.language_probability == 0.92


def test_gap_boundary_crossing_segment_is_not_duplicated(tmp_path, monkeypatch):
    from backend.core import stt_coverage

    # 20 active windows: 0..6 and 13..19 covered, 7..12 uncovered.
    # Segment in window 6 crosses 210s boundary to 218s -> gap slice starts at 218s (172s long).
    total = 20
    path = _wav_with_windows(tmp_path / "boundary.wav", total, set(range(total)))
    keep_indices = list(range(0, 7)) + list(range(13, 20))
    base_segs = list(_segments_for(keep_indices))
    base_segs[6] = local_stt.TranscriptSegment(209.0, 218.0, "跨界原句保留")
    pass1 = local_stt.TranscriptionResult(
        " ".join(s.text for s in base_segs), tuple(base_segs), "zh", 0.9, total * 30.0
    )
    gap_indices = list(range(7, 13))
    gap_segs = list(_segments_for(gap_indices, offset=218.0))
    gap_segs[0] = local_stt.TranscriptSegment(0.0, 4.0, gap_segs[0].text)
    gap_pass = local_stt.TranscriptionResult(
        " ".join(s.text for s in gap_segs), tuple(gap_segs), "zh", None, 172.0, vad_filter=False
    )

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True)))
        return pass1 if len(calls) == 1 else gap_pass

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(600.0, True), (172.0, False)]
    segs = last["result"].segments
    assert all(segs[i].start >= segs[i - 1].end for i in range(1, len(segs)))
    assert sum(1 for s in segs if s.text == "跨界原句保留") == 1

    # Direct merge guard also drops a gap segment that overlaps a kept base segment.
    gap = stt_coverage.GapSpan(210.0, 390.0, frozenset(gap_indices))
    overlapping = _segments_for(gap_indices)
    overlapping = (
        local_stt.TranscriptSegment(212.0, 220.0, "重复部分"),
        *overlapping[1:],
    )
    gap_res = local_stt.TranscriptionResult(
        " ".join(s.text for s in overlapping), overlapping, "zh", None, 180.0, vad_filter=False
    )
    merged = stt_coverage.merge_gap_results(pass1, [(gap, gap_res)], frozenset(range(total)))
    assert all(s.text != "重复部分" for s in merged.segments)


def test_slice_wav_uses_owner_only_permissions(tmp_path):
    import os
    import stat
    from backend.core import stt_coverage

    if os.name == "nt":
        pytest.skip("POSIX file mode check")
    src = _wav_with_windows(tmp_path / "src.wav", 2, {0, 1})
    dst = tmp_path / "slice.wav"
    assert stt_coverage.slice_wav(src, dst, 0.0, 30.0)
    assert stat.S_IMODE(dst.stat().st_mode) == 0o600


def test_gap_plus_scattered_omissions_unable_to_reach_sixty_percent_triggers_full_retry(tmp_path, monkeypatch):
    # 30 active windows: 9 covered (30%), one 6-window gap (9..14), rest scattered.
    # Filling only the gap yields 15/30 (50% < 60%) -> must fall back to full retry.
    total = 30
    path = _wav_with_windows(tmp_path / "mixed.wav", total, set(range(total)))
    covered = [0, 2, 4, 6, 8, 16, 19, 23, 27]
    pass1 = _result_for(covered, total * 30.0)
    pass2 = _result_for(list(range(total)), total * 30.0, vad_filter=False)

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True)))
        return pass1 if len(calls) == 1 else pass2

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(900.0, True), (900.0, False)]
    assert last["type"] == "result"
    assert last["result"].vad_filter is False


def test_silence_splits_audible_gap_runs(tmp_path, monkeypatch):
    # Two 3-window (90s) uncovered audible stretches separated by 10 silent windows.
    # Overall active windows: 10 covered + 6 uncovered = 16 (62.5% covered).
    # Silence must break the run so neither 3-window stretch triggers retry.
    total = 26
    covered = set(range(0, 5)) | set(range(21, 26))
    active = covered | {5, 6, 7} | {18, 19, 20}
    path = _wav_with_windows(tmp_path / "split_silence.wav", total, active)
    pass1 = _result_for(sorted(covered), total * 30.0, vad_filter=True)

    events = queue.Queue()
    calls = []

    def recognize(audio_path, **kwargs):
        calls.append((_wav_duration(audio_path), kwargs.get("vad_filter", True)))
        return pass1

    monkeypatch.setattr(local_stt, "transcribe_audio", recognize)
    stt_process._transcribe_worker(events, str(path), {})
    last = list(events.queue)[-1]

    assert calls == [(total * 30.0, True)]
    assert last["type"] == "result"
    assert last["result"].vad_filter is True
