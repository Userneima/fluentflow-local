"""The development server must override inherited addresses, paths and real model settings."""

from backend.core import test_copy
from scripts.dev_worktree import worktree_environment


def test_worktree_overrides_real_paths_and_uses_a_fake_model(tmp_path, monkeypatch):
    data = tmp_path / "data"
    page = tmp_path / "page"
    for name in test_copy.PINNED_PATHS:
        monkeypatch.setenv(name, str(tmp_path / "owner"))
    settings = worktree_environment(data, page, 54321)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    assert test_copy.enabled() and not test_copy.paths_outside()
    assert settings["FLUENTFLOW_DATA_DIR"] == str(data)
    assert settings[test_copy.FRONTEND_ENV] == str(page)
    assert settings["FLUENTFLOW_FAKE_MODEL"] == "1"
    assert settings["FLUENTFLOW_API_BASE"] == "http://127.0.0.1:54321"
    assert not settings["FLUENTFLOW_REVIEW_TOKEN"]
