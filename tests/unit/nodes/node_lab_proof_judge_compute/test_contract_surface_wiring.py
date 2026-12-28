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


def _surface_hook() -> dict[str, object]:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = [
        h
        for r in config["repos"]
        for h in r["hooks"]
        if h["id"] == "contract-lab-surface"
    ]
    assert len(hooks) == 1
    hook: dict[str, object] = hooks[0]
    return hook


def _hook_flags() -> list[str]:
    entry = _surface_hook()["entry"]
    assert isinstance(entry, str)
    assert COMMAND in entry
    return shlex.split(entry.split(COMMAND, 1)[1])


def test_pre_commit_hook_runs_the_command_over_touched_node_files() -> None:
    hook = _surface_hook()
    assert hook.get("always_run") is True
    assert hook["pass_filenames"] is True
    assert hook["files"] == "^src/omnimarket/nodes/[^/]+/"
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
    command = ["contract-surface", *_hook_flags(), *paths]
    assert judge.main(command) == 0
    subprocess.run(
        ["git", "add", "--", str(new)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    new.write_text("runtime_profiles: []\n")
    # The new node is staged but belongs to the other pre-commit batch.
    assert judge.main(["contract-surface", *_hook_flags(), str(old)]) == 0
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


@pytest.mark.parametrize("mixed", [False, True])
def test_hook_checks_a_surviving_contract_on_a_handler_deletion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mixed: bool
) -> None:
    # No filenames reach pre-commit for this deletion. The staged diff still names it.
    changed = "src/omnimarket/nodes/node_changed/handler.py"
    paths = [changed] if mixed else []

    def read_index(*args: str) -> str:
        if args[0] == "diff":
            assert "--cached" in args
            assert "--no-renames" in args
            assert "--name-status" in args
            assert "-z" in args
            assert not any(a.startswith("--diff-filter") for a in args)
            deleted = "D\0src/omnimarket/nodes/node_remaining/removed handler.py\0"
            return deleted + (f"M\0{changed}\0" if mixed else "")
        if args[0] == "ls-files":
            return f"{args[-1]}/contract.yaml\0"
        assert args[0] == "show"
        assert args[1] in {
            ":src/omnimarket/nodes/node_remaining/contract.yaml",
            ":src/omnimarket/nodes/node_changed/contract.yaml",
        }
        return "runtime_profiles: [effects]\n"

    monkeypatch.setattr(judge, "_git", read_index)
    assert judge.main(["contract-surface", *_hook_flags(), *paths]) == 1
    err = capsys.readouterr().err
    assert "REFUSED node_remaining" in err
    assert ("REFUSED node_changed" in err) == mixed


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
            return ("D\0" if staged else "") + contract + "\0"
        assert args[0] == ("ls-files" if staged else "ls-tree")
        assert "--cached" in args if staged else "HEAD" in args
        if args[-1] == contract:
            return ""
        assert args[-1] == node
        assert "-z" in args
        return f"{node}/handler.py\0" if survives else ""

    monkeypatch.setattr(judge, "_git", read_tree)
    flags = _hook_flags() if staged else ["--changed-since", "base"]
    assert judge.main(["contract-surface", *flags]) == (3 if survives else 0)
    if survives:
        assert "node_removed/contract.yaml" in capsys.readouterr().err


def test_caller_and_contract_use_the_same_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args], check=True, env=scrub_git_location_env(os.environ)
        )

    git("init", "-q")
    node = Path("src/omnimarket/nodes/node_example_effect/contract.yaml")
    node.parent.mkdir(parents=True)
    topic = "onex.cmd.example.requested.v1"
    node.write_text(
        f"runtime_profiles: [effects]\nevent_bus:\n  subscribe_topics: [{topic}]\n"
    )
    caller = Path("src/publish here.py")
    caller.write_text(f'TOPIC = "{topic}"\n')
    git("add", "--", str(node), str(caller))
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "initial",
    )
    node.write_text(node.read_text() + "name: node_example_effect\n")
    git("add", "--", str(node))
    staged = ["contract-surface", *_hook_flags(), str(node)]
    # An unchanged caller outside this batch counts, even after an unstaged edit.
    caller.write_text("")
    assert judge.main(staged) == 0
    assert judge.main(["contract-surface", "--changed-since", "HEAD", str(node)]) == 0
    assert judge.main(["contract-surface", str(node)]) == 1
    capsys.readouterr()
    # A restored but untracked publisher must not rescue the staged consumer.
    caller.unlink()
    git("add", "--", str(caller))
    # The deletion is absent from HEAD even when both the index and disk lack the caller.
    assert judge.main(["contract-surface", "--changed-since", "HEAD", str(node)]) == 0
    caller.write_text(f'TOPIC = "{topic}"\n')
    assert judge.main(staged) == 1
    assert "REFUSED node_example_effect" in capsys.readouterr().err
    assert judge.main(["contract-surface", str(node)]) == 0
    git("add", "--", str(caller))
    assert judge.main(staged) == 0


def test_merge_commit_judges_only_what_the_merge_authored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A node the merged branch brought in is not judged; one edited in the merge is."""
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            check=True,
            env=scrub_git_location_env(os.environ),
        )

    def add_node(name: str) -> Path:
        contract = Path("src/omnimarket/nodes") / name / "contract.yaml"
        contract.parent.mkdir(parents=True)
        contract.write_text("runtime_profiles: [effects]\n")
        git("add", "--", str(contract))
        return contract

    git("init", "-q", "-b", "topic")
    git("commit", "-qm", "root", "--allow-empty")
    git("branch", "base")
    git("commit", "-qm", "topic", "--allow-empty")
    git("switch", "-q", "base")
    brought_in = add_node("node_brought_in_effect")
    git("commit", "-qm", "base node")
    git("switch", "-q", "topic")
    git("merge", "-q", "--no-commit", "--no-ff", "base")

    command = ["contract-surface", *_hook_flags()]
    assert judge.main(command) == 0
    assert judge.main([*command, str(brought_in)]) == 0

    add_node("node_added_in_merge_effect")
    assert judge.main(command) == 1
    err = capsys.readouterr().err
    assert "REFUSED node_added_in_merge_effect" in err
    assert "node_brought_in_effect" not in err

    brought_in.write_text("runtime_profiles: [effects]\n# edited in the merge\n")
    git("add", "--", str(brought_in))
    assert judge.main(command) == 1
    assert "REFUSED node_brought_in_effect" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("changed", "touches"),
    [
        ("tests/test_handler.py", False),
        ("tests/fixtures/recorded.json", False),
        ("node_tests/conftest.py", False),
        ("node_tests/test_handler.py", False),
        ("contract.yaml", True),
        ("handlers/handler_example.py", True),
        ("metadata.yaml", True),
        # Production names the test-side definition also matches.
        ("handlers/handler_customer_path_container_test.py", True),
        ("models/model_customer_path_container_test.py", True),
    ],
)
def test_a_test_side_path_alone_does_not_touch_its_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: str,
    touches: bool,
) -> None:
    """The hook (index) and CI (diff) judge the same nodes, in both directions."""
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            check=True,
            env=scrub_git_location_env(os.environ),
        )

    node = Path("src/omnimarket/nodes/node_example_effect")
    node.mkdir(parents=True)
    (node / "contract.yaml").write_text("runtime_profiles: [effects]\n")
    git("init", "-q")
    git("add", "--", str(node))
    git("commit", "-qm", "base")

    path = node / changed
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = path.read_text() if path.exists() else ""
    path.write_text(previous + "# changed\n")
    git("add", "--", str(path))
    expected = 1 if touches else 0
    assert judge.main(["contract-surface", *_hook_flags(), str(path)]) == expected
    # pre-commit passes no filename for a deletion, so the diff alone must agree.
    assert judge.main(["contract-surface", *_hook_flags()]) == expected
    git("commit", "-qm", "change")
    assert judge.main(["contract-surface", "--changed-since", "HEAD~1"]) == expected
    assert ("REFUSED node_example_effect" in capsys.readouterr().err) == touches
