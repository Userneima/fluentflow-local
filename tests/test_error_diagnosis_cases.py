"""Every raw failure sentence, in every context, diagnoses to the answer the
pre-change frontend and backend were merged into (2026-12-07).

The cases and their expected code, retryability, settings target, picture-note
offer, and Chinese and English words are in ``fixtures/error_diagnosis_cases.json``.
A mismatch prints the raw string and the fields that differ.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from backend.core.local_error_diagnostics import diagnose_error

CASES = json.loads((Path(__file__).parent / "fixtures" / "error_diagnosis_cases.json").read_text())


def _check(raw, context, expected):
    provider = str(context.get("provider") or "")
    source_type = str(context.get("source_type") or "")
    got = diagnose_error(raw, provider=provider, source_type=source_type)

    problems = []
    for key in ("code", "retryable", "settings_target"):
        if got.get(key) != expected[key]:
            problems.append(f"{key}: got {got.get(key)!r}, expected {expected[key]!r}")
    if bool(got.get("picture_note")) != bool(expected["picture_note"]):
        problems.append(f"picture_note: got {bool(got.get('picture_note'))!r}, expected {expected['picture_note']!r}")
    for field in ("title", "detail", "next_action"):
        if got[field] != expected["zh"][field]:
            problems.append(f"zh.{field}: got {got[field]!r}, expected {expected['zh'][field]!r}")
        if got["en"][field] != expected["en"][field]:
            problems.append(f"en.{field}: got {got['en'][field]!r}, expected {expected['en'][field]!r}")

    if problems:
        raise AssertionError(
            f"raw={raw!r} context={context!r}\n" + "\n".join(f"  - {problem}" for problem in problems)
        )


@pytest.mark.parametrize("case", CASES, ids=[f"{index}:{case['raw'][:40]}" for index, case in enumerate(CASES)])
def test_every_case_diagnoses_to_the_merged_answer(case, monkeypatch):
    # The standard answers were recorded on macOS; a permission error words
    # itself by sys.platform, and the Windows wording is checked below.
    monkeypatch.setattr(sys, "platform", "darwin")
    _check(case["raw"], case["context"], case["expected"])


def test_a_permission_error_names_the_file_on_windows(monkeypatch):
    """The frontend asked the browser for Windows or macOS; the backend and the
    user are on one machine, so it asks ``sys.platform``.  The standard answer
    was made where there is no navigator, so this case is written here."""
    monkeypatch.setattr(sys, "platform", "win32")
    raw = "[Errno 13] Permission denied: 'C:\\Users\\a\\Videos\\会.mp4'"
    got = diagnose_error(raw)
    assert got["code"] == "file_permission"
    assert got["retryable"] is True
    assert got["settings_target"] == ""
    assert not got.get("picture_note")
    assert got["title"] == "没有权限读写这个文件"
    assert got["detail"] == (
        "Windows 不让 FluentFlow 读写这个位置（C:\\Users\\a\\Videos\\会.mp4）："
        "文件可能正被别的程序打开，或者放在受保护的文件夹里（Windows 安全中心的「受控文件夹访问」）。"
    )
    assert got["next_action"] == "关掉正在用这个文件的程序再重试，或把文件挪到「视频」「文档」里再提交。"
    assert got["en"]["title"] == "No permission to read or write this file"
    assert got["en"]["detail"] == (
        "Windows kept FluentFlow from this location (C:\\Users\\a\\Videos\\会.mp4): "
        "the file may be open in another program, or sit in a protected folder "
        "(Controlled folder access in Windows Security)."
    )
    assert got["en"]["next_action"] == (
        "Close the program using the file and try again, or move the file to Videos or Documents."
    )
