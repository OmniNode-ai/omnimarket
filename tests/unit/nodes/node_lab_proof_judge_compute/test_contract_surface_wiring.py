# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118: the contract-surface command runs at pre-commit and in the PR's CI."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_proof_judge_compute import (
    runtime_lab_proof_judge as judge,
)

ROOT = Path(__file__).resolve().parents[4]
COMMAND = "omnimarket.nodes.node_lab_proof_judge_compute contract-surface"


def _hook_flags() -> list[str]:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = [
        h
        for r in config["repos"]
        for h in r["hooks"]
        if h["id"] == "contract-lab-surface"
    ]
    assert len(hooks) == 1
    hook = hooks[0]
    assert COMMAND in hook["entry"]
    assert hook["always_run"] is True
    assert hook["pass_filenames"] is False
    return shlex.split(hook["entry"].split(COMMAND, 1)[1])


def test_pre_commit_hook_runs_the_command_over_touched_node_files() -> None:
    assert _hook_flags() == ["--staged"]


def test_ci_runs_the_same_command_over_the_changed_nodes() -> None:
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "Contract lab surface gate (changed nodes)" in text
    assert f"{COMMAND} --changed-since" in text


def test_hook_checks_only_staged_nodes_even_during_all_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The hook must judge the staged contract even when the worktree has a fix."""
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    subprocess.run(
        ["git", "init", "-q"], check=True, env=scrub_git_location_env(os.environ)
    )
    nodes = Path("src/omnimarket/nodes")
    old = nodes / "node_old_effect" / "contract.yaml"
    new = nodes / "node_new_effect" / "contract.yaml"
    for contract in (old, new):
        contract.parent.mkdir(parents=True)
        contract.write_text("runtime_profiles: [effects]\n")
    paths = [str(old), str(new)]
    command = ["contract-surface", *_hook_flags()]
    assert judge.main(command) == 0
    subprocess.run(
        ["git", "add", "--", str(new)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    new.write_text("runtime_profiles: []\n")
    assert judge.main(command) == 1
    err = capsys.readouterr().err
    assert "REFUSED node_new_effect" in err
    assert "node_old_effect" not in err
    subprocess.run(
        ["git", "add", "--", str(new)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    assert judge.main(command) == 0
    assert judge.main(["contract-surface", *paths]) == 1
    assert "REFUSED node_old_effect" in capsys.readouterr().err


def test_hook_refuses_an_unreadable_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "absent"))
    assert judge.main(["contract-surface", *_hook_flags()]) == 3
    assert "INDETERMINATE" in capsys.readouterr().err


def test_hook_checks_a_surviving_contract_on_a_handler_deletion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # No filenames reach pre-commit for this deletion. The staged diff still names it.
    def read_index(*args: str) -> str:
        if args[0] == "diff":
            assert "--cached" in args
            assert "--no-renames" in args
            assert "-z" in args
            assert not any(a.startswith("--diff-filter") for a in args)
            return "src/omnimarket/nodes/node_remaining/removed handler.py\0"
        if args[0] == "ls-files":
            return "src/omnimarket/nodes/node_remaining/contract.yaml\0"
        assert args == ("show", ":src/omnimarket/nodes/node_remaining/contract.yaml")
        return "runtime_profiles: [effects]\n"

    monkeypatch.setattr(judge, "_git", read_index)
    assert judge.main(["contract-surface", *_hook_flags()]) == 1
    assert "REFUSED node_remaining" in capsys.readouterr().err


@pytest.mark.parametrize("staged", [True, False])
@pytest.mark.parametrize("survives", [True, False])
def test_contract_removal_requires_removing_the_node(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    staged: bool,
    survives: bool,
) -> None:
    """A deleted contract is safe only when its entire node has gone."""
    node = "src/omnimarket/nodes/node_removed"
    contract = f"{node}/contract.yaml"

    def read_tree(*args: str) -> str:
        if args[0] == "diff":
            assert ("--cached" in args) == staged
            return contract + "\0"
        if args[0] in {"ls-files", "ls-tree"}:
            assert args[0] == ("ls-files" if staged else "ls-tree")
            assert "--cached" in args if staged else "HEAD" in args
            if args[-1] == contract:
                return ""
            assert args[-1] == node
            assert "-z" in args
            return f"{node}/handler.py\0" if survives else ""
        pytest.fail(f"Unexpected git operation: {args[0]}")

    monkeypatch.setattr(judge, "_git", read_tree)
    flags = _hook_flags() if staged else ["--changed-since", "base"]
    assert judge.main(["contract-surface", *flags]) == (3 if survives else 0)
    if survives:
        assert "node_removed/contract.yaml" in capsys.readouterr().err
