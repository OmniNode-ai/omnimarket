# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex scm merge`` and ``enqueue`` ask the landing decision's merged-tree gate (OMN-28857).

The recorded case: omnimarket#9744 branched before #9936 merged, both changed the landing
decision's handler, each was green alone, and the base branch went red once #9744 was merged
by hand. The file lists below are the shared ones and a sample of each side's own.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner, Result
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.scm import scm_cli

REPO = "OmniNode-ai/omnimarket"
_NODE = "src/omnimarket/nodes/node_pr_landing_decision_compute"
_SHARED = f"{_NODE}/handlers/handler_pr_landing_decision.py"
PR_9744 = (
    _SHARED,
    "contracts/OMN-27211.yaml",
    "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml",
    "tests/nodes/node_overlay_setting_set_effect/test_collaborator_logins_setting_omn27211.py",
)
MERGED_9936 = (
    _SHARED,
    f"{_NODE}/models/model_landing_state.py",
    "tests/unit/nodes/node_pr_landing_decision_compute/test_upstream_open_hold_omn26208.py",
)
UNRELATED = ("docs/notes.md",)
GATED = ("merge", "pr-merge", "enqueue")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@localhost",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(repo: Path, files: tuple[str, ...], text: str) -> str:
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{text}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", text)
    return _git(repo, "rev-parse", "HEAD")


def _clone(root: Path, merged_since: tuple[str, ...]) -> str:
    """A clone under ``root`` whose base branch moved by ``merged_since`` after the PR head branched."""
    source = root / "source"
    source.mkdir()
    _git(source, "init", "-q", "-b", "dev")
    _commit(source, ("README.md",), "base")
    _git(source, "checkout", "-qb", "pr")
    head = _commit(source, PR_9744, "the pull request")
    _git(source, "checkout", "-q", "dev")
    _commit(source, merged_since, "merged since")
    clones = root / "clones"
    clones.mkdir()
    _git(clones, "clone", "-q", str(source), "omnimarket")
    return head


def _run(monkeypatch: pytest.MonkeyPatch, root: Path, *args: str) -> Result:
    monkeypatch.setenv("ONEX_SCM_CLONE_ROOT", str(root / "clones"))
    return CliRunner().invoke(scm_cli.scm_group, list(args), catch_exceptions=False)


@pytest.mark.parametrize("verb", GATED)
def test_the_recorded_9744_case_is_refused_with_the_gate_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, verb: str
) -> None:
    head = _clone(tmp_path, MERGED_9936)
    result = _run(monkeypatch, tmp_path, verb, f"{REPO}#9744", "--head-sha", head)
    assert result.exit_code == scm_cli.EXIT_FAILED
    answer = json.loads(result.stdout)
    assert answer["gate_passes"] is False
    assert answer["reason"] == "merged_tree_needed"
    assert "node:node_pr_landing_decision_compute" in answer["shared"]
    assert "tests/test_handler_routing_boot_resolvable.py" in answer["tests_required"]
    assert answer["merge_sent"] is False


@pytest.mark.parametrize("verb", GATED)
def test_a_pass_sends_no_merge_and_still_exits_as_an_unserved_verb(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, verb: str
) -> None:
    head = _clone(tmp_path, UNRELATED)
    result = _run(monkeypatch, tmp_path, verb, f"{REPO}#9744", "--head-sha", head)
    assert result.exit_code == scm_cli.EXIT_USAGE
    answer = json.loads(result.stdout)
    assert answer["gate_passes"] is True
    assert answer["merge_sent"] is False
    assert answer["head_sha"] == head
    assert "/omni:pr-handoff" in result.stderr


def test_a_head_the_clone_does_not_hold_is_refused_as_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clone(tmp_path, UNRELATED)
    result = _run(
        monkeypatch, tmp_path, "merge", f"{REPO}#9744", "--head-sha", "f" * 40
    )
    assert result.exit_code == scm_cli.EXIT_FAILED
    assert json.loads(result.stdout)["reason"] == "merged_tree_unread"


def test_a_passing_merged_tree_check_of_this_head_and_base_passes_the_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    head = _clone(tmp_path, MERGED_9936)
    held = json.loads(
        _run(monkeypatch, tmp_path, "merge", f"{REPO}#9744", "--head-sha", head).stdout
    )
    check = tmp_path / "check.json"
    check.write_text(
        json.dumps(
            {
                "head_sha": head,
                "base_head": held["base_head"],
                "tests_run": held["tests_required"],
                "verdict": "pass",
            }
        ),
        encoding="utf-8",
    )
    result = _run(
        monkeypatch,
        tmp_path,
        "merge",
        f"{REPO}#9744",
        "--head-sha",
        head,
        "--merged-tree-check",
        str(check),
    )
    assert json.loads(result.stdout)["gate_passes"] is True


def test_a_merged_tree_run_older_than_a_later_merge_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    head = _clone(tmp_path, MERGED_9936)
    held = json.loads(
        _run(monkeypatch, tmp_path, "merge", f"{REPO}#9744", "--head-sha", head).stdout
    )
    check = tmp_path / "check.json"
    check.write_text(
        json.dumps(
            {
                "head_sha": head,
                "base_head": held["base_head"],
                "tests_run": held["tests_required"],
                "verdict": "pass",
            }
        ),
        encoding="utf-8",
    )
    result = _run(
        monkeypatch,
        tmp_path,
        "merge",
        f"{REPO}#9744",
        "--head-sha",
        head,
        "--merged-tree-check",
        str(check),
    )
    assert json.loads(result.stdout)["gate_passes"] is True

    _commit(tmp_path / "source", (_SHARED,), "another merged change")
    _git(tmp_path / "clones" / "omnimarket", "fetch", "-q")

    result = _run(
        monkeypatch,
        tmp_path,
        "merge",
        f"{REPO}#9744",
        "--head-sha",
        head,
        "--merged-tree-check",
        str(check),
    )
    assert result.exit_code == scm_cli.EXIT_FAILED
    answer = json.loads(result.stdout)
    assert answer["gate_passes"] is False
    assert answer["reason"] == "merged_tree_superseded"
    assert answer["merge_sent"] is False
