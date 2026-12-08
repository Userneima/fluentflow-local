"""The fake model writes a text note on a copy with no model key (decision 8.37).

A test copy started with ``--fake`` has no key; the text-model step used to
stop at "DEEPSEEK_API_KEY 未设置" before the fake model was asked, so no note
could be checked on a local run.
"""

from __future__ import annotations

import pytest

import backend.core.ai_summarizer as summ
from backend.core import ai_client, text_providers


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    monkeypatch.setattr(ai_client, "load_dotenv", lambda *a, **k: None)
    for entry in text_providers.PROVIDERS.values():
        for name in entry.key_envs:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FLUENTFLOW_FAKE_MODEL_ANSWER_SECONDS", "0")


def test_the_fake_model_writes_a_text_note_without_a_key(monkeypatch):
    monkeypatch.setenv("FLUENTFLOW_FAKE_MODEL", "1")

    result = summ.summarize_transcript_with_metadata("讲座内容。\n" * 20, provider="deepseek")

    assert "假模型" in result.markdown


def test_without_the_fake_model_a_missing_key_is_still_named(monkeypatch):
    monkeypatch.delenv("FLUENTFLOW_FAKE_MODEL", raising=False)

    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY 未设置"):
        ai_client._get_client(provider="deepseek")
