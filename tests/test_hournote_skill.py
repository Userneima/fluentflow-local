"""Exercise the shipped install blocks without touching a real agent profile."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_skill_identity():
    skill = ROOT / "agent/skills/hournote/SKILL.md"
    assert skill.read_text(encoding="utf-8").splitlines()[1] == "name: hournote"
    assert not (skill.parents[1] / "fluentflow").exists()


@pytest.mark.parametrize("shell", ["bash", "pwsh"])
def test_migrate_only_owned_skills(tmp_path, shell):
    if not shutil.which(shell) or (os.name == "nt" and shell == "bash"):
        pytest.skip(f"{shell} unavailable")
    src = tmp_path / "agent/skills"
    old = src / "fluentflow"
    old.mkdir(parents=True)
    (old / "SKILL.md").write_text("old")
    codex = tmp_path / ".codex/skills"
    claude = tmp_path / ".claude/skills"
    codex.mkdir(parents=True)
    claude.mkdir(parents=True)
    personal = claude / "fluentflow"
    personal.mkdir()
    (personal / "keep").write_text("keep")
    if shell == "bash":
        script = (ROOT / "install.sh").read_text(encoding="utf-8")
        block = script[script.index("skill_name=hournote"):].split('if [[ "$UPDATING"', 1)[0]
        cmd = ["bash", "-ec", 'HOME=$PWD; DIR=$PWD; CODEX_HOME_DIR="$PWD/.codex"\n' + block]
    else:
        script = (ROOT / "install.ps1").read_text(encoding="utf-8")
        block = script[script.index('$SkillName = "hournote"'):].split("\n    }\n} catch", 1)[0]
        cmd = ["pwsh", "-NoProfile", "-Command", """
$ErrorActionPreference = 'Stop'
$Dir = $PWD.Path
$env:USERPROFILE = $Dir
function Get-FluentFlowCodexHome { Join-Path $Dir '.codex' }
""" + block]
    subprocess.run(cmd, check=True, cwd=tmp_path)
    assert (codex / "fluentflow/SKILL.md").read_text() == "old"
    old.rename(src / "hournote")
    (src / "hournote/SKILL.md").write_text("new")
    (claude / "hournote").mkdir()
    (claude / "hournote/SKILL.md").write_text("custom")
    for _ in range(2):
        subprocess.run(cmd, check=True, cwd=tmp_path)
        assert (codex / "hournote/SKILL.md").read_text() == "new"
        assert not os.path.lexists(codex / "fluentflow")
        assert (personal / "keep").read_text() == "keep"
        assert (claude / "hournote/SKILL.md").read_text() == "custom"
