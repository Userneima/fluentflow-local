"""The daily check must not silently miss new files, staged work or the old side of a move."""

from __future__ import annotations

import subprocess

import pytest

from scripts import check_changed


def test_base_and_both_dirty_layers_include_renames_and_untracked_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.org",
                        "-c", "commit.gpgSign=false", *args], check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "source.py").write_text("value = 1\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("mv", "source.py", "new name.py")
    git("commit", "-qm", "move")
    (tmp_path / "first.js").write_text("export default 1\n")
    git("add", "first.js")
    (tmp_path / "new name.py").write_text("value = 2\n")
    (tmp_path / "新文件.md").write_text("clean\n", encoding="utf-8")
    paths, dirty = check_changed.changes("HEAD~1")
    assert dirty == {"first.js", "new name.py", "新文件.md"}
    assert paths == dirty | {"source.py"}
    (tmp_path / "新文件.md").write_text("trailing space \n", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        check_changed.changes("HEAD")


def test_changed_module_selects_direct_users_even_with_unrelated_test_names(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_entry.py").write_text("from backend.core import tasks as api\n")
    (tests / "test_nested.py").write_text("def test_read():\n    from backend.core.tasks import read\n")
    (tests / "test_other.py").write_text("from backend.core import tasks_extra\n")
    (tests / "test_new.py").touch()
    assert check_changed.related_pytests({"backend/core/tasks.py", "tests/test_new.py"}) == {
        "tests/test_entry.py", "tests/test_nested.py", "tests/test_new.py",
    }


def test_package_initializer_selects_imports_of_the_package_and_its_children(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_entry.py").write_text("from backend.routers.agent_v1 import tasks\n")
    (tests / "test_nested.py").write_text("import backend.routers.agent_v1.common\n")
    (tests / "test_other.py").write_text("import backend.routers.agent_v10\n")
    assert check_changed.related_pytests({"backend/routers/agent_v1/__init__.py"}) == {
        "tests/test_entry.py", "tests/test_nested.py",
    }
