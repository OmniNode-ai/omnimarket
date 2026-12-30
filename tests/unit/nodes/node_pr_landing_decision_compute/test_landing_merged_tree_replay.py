# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replay of two pull requests that each pass alone and fail together (OMN-21877).

A throwaway repository holds one whole-repo invariant (no topic is declared twice). Pull request A and pull request B
each declare a different-file copy of the same topic: each head passes the invariant on its own base, and the merge of
both breaks it. The landing decision holds B once A merged into the base, runs the check on the merged tree, and a red
check keeps B out; the control is a B that declares a different topic, which merges.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_pr_landing_decision_compute.adapters.merged_tree_check import (
    collect_merged_tree_fact,
    run_merged_tree_check,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingLandSkipReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)

pytestmark = pytest.mark.unit

INVARIANT = "tests/test_no_duplicate_topic.py"
PR = "OmniNode-ai/omnimarket#9200"
NOW = datetime(2026, 12, 9, 20, 30, 0, tzinfo=UTC)

INVARIANT_SRC = """
from pathlib import Path


def test_no_topic_declared_twice() -> None:
    seen: list[str] = []
    for f in sorted(Path("src/omnimarket/nodes").glob("*/contract.yaml")):
        seen += [ln.split(":", 1)[1].strip() for ln in f.read_text().splitlines() if ln.startswith("topic:")]
    assert len(seen) == len(set(seen)), seen
"""


def _g(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _commit(repo: Path, rel: str, text: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _g(repo, "add", "-A")
    _g(repo, "commit", "-m", f"add {rel}")
    return _g(repo, "rev-parse", "HEAD")


def _run_tests(tree: Path, tests: Any) -> bool:
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode == 0


def _select(files: tuple[str, ...]) -> tuple[str, ...]:
    return ("tests/test_a.py",) if files else ()


def _world(tmp_path: Path, b_topic: str) -> tuple[Path, str, str]:
    """Base with the invariant; A merged into the base; B branched before A. Returns repo, B head, base head."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _g(repo, "init", "-b", "dev")
    _commit(repo, INVARIANT, INVARIANT_SRC)
    _commit(repo, "tests/test_a.py", "def test_a() -> None:\n    assert True\n")
    _g(repo, "switch", "-c", "pr-a")
    a_head = _commit(
        repo, "src/omnimarket/nodes/node_a/contract.yaml", "topic: onex.evt.shared.v1\n"
    )
    _g(repo, "switch", "dev")
    _g(repo, "switch", "-c", "pr-b")
    b_head = _commit(
        repo, "src/omnimarket/nodes/node_b/contract.yaml", f"topic: {b_topic}\n"
    )
    _g(repo, "switch", "dev")
    _g(repo, "merge", "--no-ff", "--no-edit", a_head)
    return repo, b_head, _g(repo, "rev-parse", "dev")


def _facts(fact: dict[str, Any], head: str) -> ModelLandingFacts:
    row = {
        "pr": PR,
        "head_sha": head,
        "state": "open",
        "ci": "green",
        "merge_state": "clean",
        "created_at": "2026-12-09T19:00:00Z",
        "merged_tree": fact,
    }
    return ModelLandingFacts.model_validate(
        {
            "tick": 5,
            "observed_at": NOW.isoformat(),
            "prs": [row],
            "state": {"last_tick": 4, "records": []},
            "policy": {"whole_repo_invariant_tests": [INVARIANT]},
        }
    )


def _merged(facts: ModelLandingFacts) -> bool:
    return any(
        a.kind is EnumLandingActionKind.MERGE for a in decide_landing(facts).actions
    )


def _reason(facts: ModelLandingFacts) -> EnumLandingLandSkipReason | None:
    rows = decide_landing(facts).land_skips
    return rows[0].reason if rows else None


def test_two_prs_that_each_pass_alone_fail_together(tmp_path: Path) -> None:
    repo, b_head, base_head = _world(tmp_path, "onex.evt.shared.v1")
    fact = collect_merged_tree_fact(repo, "dev", b_head, _select)
    # B alone passes the invariant on the base it branched from (merge-base).
    alone = run_merged_tree_check(
        repo, fact.merge_base, b_head, [INVARIANT], _run_tests
    )
    assert alone.verdict == "pass"
    # The decision sees the shared area and holds B until the merged tree is checked.
    held = _facts(fact.model_dump(mode="json"), b_head)
    assert not _merged(held)
    assert _reason(held) is EnumLandingLandSkipReason.MERGED_TREE_NEEDED
    # The merged tree: B on the current base head, both selections plus the invariant.
    check = run_merged_tree_check(
        repo,
        base_head,
        b_head,
        [*fact.pr_tests, *fact.base_tests, INVARIANT],
        _run_tests,
    )
    assert check.verdict == "fail"
    red = _facts(
        {**fact.model_dump(mode="json"), "check": check.model_dump(mode="json")}, b_head
    )
    assert not _merged(red)
    assert _reason(red) is EnumLandingLandSkipReason.MERGED_TREE_FAILED


def test_the_control_pair_that_does_not_collide_merges(tmp_path: Path) -> None:
    repo, b_head, base_head = _world(tmp_path, "onex.evt.other.v1")
    fact = collect_merged_tree_fact(repo, "dev", b_head, _select)
    check = run_merged_tree_check(
        repo,
        base_head,
        b_head,
        [*fact.pr_tests, *fact.base_tests, INVARIANT],
        _run_tests,
    )
    assert check.verdict == "pass"
    green = _facts(
        {**fact.model_dump(mode="json"), "check": check.model_dump(mode="json")}, b_head
    )
    assert _merged(green)
