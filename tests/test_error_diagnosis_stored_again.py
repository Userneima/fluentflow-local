"""A failure's explanation is stored on the task, then diagnosed again each time
the task is read (2026-12-07, delivery review): what was stored must be
recognised as the same cause, or the page drops to 「任务处理失败」, shows
Chinese on the English page, and loses its retry and settings advice.

Every case in ``fixtures/error_diagnosis_cases.json`` is turned into the
sentence the pipeline stores (the Chinese detail, as ``link_submission``,
``transcript_note`` and ``local_entry_guards`` store it) and diagnosed again.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.core.local_error_diagnostics import diagnose_error

CASES = json.loads((Path(__file__).parent / "fixtures" / "error_diagnosis_cases.json").read_text(encoding="utf-8"))

# Never stored on a task: the page says these itself, or nothing was known.
NOT_STORED = {"unknown_error", "backend_unreachable"}

STORED = sorted(
    {(c["expected"]["code"], c["expected"]["zh"]["detail"], json.dumps(c["context"], sort_keys=True))
     for c in CASES if c["expected"]["code"] not in NOT_STORED}
)


@pytest.mark.parametrize(("code", "detail", "context"), STORED, ids=[f"{s[0]}:{s[1][:24]}" for s in STORED])
def test_a_stored_explanation_is_recognised_as_the_same_cause(code, detail, context):
    again = diagnose_error(detail, **json.loads(context))
    assert again["code"] == code, f"stored {detail!r} came back as {again['code']}"
