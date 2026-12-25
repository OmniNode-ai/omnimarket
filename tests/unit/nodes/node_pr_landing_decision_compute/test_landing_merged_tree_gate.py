# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing decision checks a head against what merged into its base since it branched (OMN-21877).

A PR proven on its own head can still break the base together with a PR merged after it branched. When the
files the PR changes and the files merged into the base since the PR's merge-base share an affected area, the
PR merges only on a pass of the merged-tree check (the PR applied on the current base head) that ran the union
of both selections plus the declared whole-repo invariant tests. No shared area: decided as before.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.merged_tree_gate import (
    EnumMergedTreeVerdict,
    read_merged_tree_gate,
    shared_areas,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingBriefClass,
    EnumLandingLandSkipReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 9, 20, 30, 0, tzinfo=UTC)
PR = "OmniNode-ai/omnimarket#9100"
HEAD = "12e5044971c3cf2dd1160b14c35bd0d63c920578"
BASE = "9d078605085efa11174d663730f3b8311e42efce"
OLD_BASE = "3a1b5c7d9e0f2a4c6e8b0d2f4a6c8e0b2d4f6a8c"
MERGE_BASE = "7265930bafc673e66ced5bb67b9464bc460f1d77"
INVARIANT = "tests/test_handler_routing_boot_resolvable.py"
PR_FILES = ["src/omnimarket/nodes/node_alpha/contract.yaml"]
BASE_FILES = ["src/omnimarket/nodes/node_beta/contract.yaml"]
PR_TESTS = ["tests/nodes/node_alpha/test_a.py"]
BASE_TESTS = ["tests/nodes/node_beta/test_b.py"]
UNION = sorted({*PR_TESTS, *BASE_TESTS, INVARIANT})


def _tree(
    *,
    pr_files: list[str] = PR_FILES,
    base_files: list[str] = BASE_FILES,
    check: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "base_head": BASE,
        "merge_base": MERGE_BASE,
        "pr_files": pr_files,
        "base_files": base_files,
        "pr_tests": PR_TESTS,
        "base_tests": BASE_TESTS,
    }
    if check is not None:
        out["check"] = check
    return out


def _check(
    *,
    head: str = HEAD,
    base: str = BASE,
    verdict: str = "pass",
    tests: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "head_sha": head,
        "base_head": base,
        "tests_run": UNION if tests is None else tests,
        "verdict": verdict,
    }


def _facts(
    tree: dict[str, Any] | None, *, policy: dict[str, Any] | None = None
) -> ModelLandingFacts:
    row: dict[str, Any] = {
        "pr": PR,
        "head_sha": HEAD,
        "state": "open",
        "ci": "green",
        "merge_state": "clean",
        "created_at": "2026-12-09T19:00:00Z",
    }
    if tree is not None:
        row["merged_tree"] = tree
    facts: dict[str, Any] = {
        "tick": 5,
        "observed_at": NOW.isoformat(),
        "prs": [row],
        "state": {"last_tick": 4, "records": []},
    }
    if policy is not None:
        facts["policy"] = policy
    return ModelLandingFacts.model_validate(facts)


def _merges(facts: ModelLandingFacts) -> list[str]:
    return [
        a.head_sha or ""
        for a in decide_landing(facts).actions
        if a.kind is EnumLandingActionKind.MERGE and a.subject == PR
    ]


def _skip(facts: ModelLandingFacts) -> EnumLandingLandSkipReason | None:
    rows = [s for s in decide_landing(facts).land_skips if s.pr == PR]
    return rows[0].reason if rows else None


def test_no_shared_area_merges_as_before() -> None:
    tree = _tree(base_files=["docs/reference/notes.md"])
    facts = _facts(tree)
    assert _merges(facts) == [HEAD]
    assert _skip(facts) is None


def test_a_shared_area_without_a_check_holds_and_dispatches_the_check() -> None:
    facts = _facts(_tree())
    assert _merges(facts) == []
    assert _skip(facts) is EnumLandingLandSkipReason.MERGED_TREE_NEEDED
    dispatched = [
        a
        for a in decide_landing(facts).actions
        if a.brief is not None
        and a.brief.brief_class is EnumLandingBriefClass.MERGED_TREE
    ]
    assert len(dispatched) == 1


def test_a_passing_check_on_the_head_and_current_base_merges() -> None:
    facts = _facts(_tree(check=_check()))
    assert _merges(facts) == [HEAD]


def test_a_failing_check_holds_with_its_own_reason() -> None:
    facts = _facts(_tree(check=_check(verdict="fail")))
    assert _merges(facts) == []
    assert _skip(facts) is EnumLandingLandSkipReason.MERGED_TREE_FAILED


def test_a_pass_on_an_older_base_head_does_not_count() -> None:
    facts = _facts(_tree(check=_check(base=OLD_BASE)))
    assert _merges(facts) == []
    assert _skip(facts) is EnumLandingLandSkipReason.MERGED_TREE_SUPERSEDED


def test_a_pass_that_skipped_the_invariant_tests_does_not_count() -> None:
    facts = _facts(_tree(check=_check(tests=[*PR_TESTS, *BASE_TESTS])))
    assert _merges(facts) == []
    assert _skip(facts) is EnumLandingLandSkipReason.MERGED_TREE_INCOMPLETE


def test_the_invariant_tests_come_from_the_policy() -> None:
    policy = {"whole_repo_invariant_tests": ["tests/test_other_invariant.py"]}
    facts = _facts(_tree(check=_check()), policy=policy)
    assert _skip(facts) is EnumLandingLandSkipReason.MERGED_TREE_INCOMPLETE


def test_a_pr_with_no_fact_is_decided_as_before_unless_the_policy_expects_one() -> None:
    assert _merges(_facts(None)) == [HEAD]
    expecting = _facts(None, policy={"merged_tree_read_expected": True})
    assert _merges(expecting) == []
    assert _skip(expecting) is EnumLandingLandSkipReason.MERGED_TREE_UNREAD


@pytest.mark.parametrize(
    ("pr_files", "base_files", "area"),
    [
        (
            ["src/omnimarket/nodes/node_a/handlers/h.py"],
            ["src/omnimarket/nodes/node_a/models/m.py"],
            "node:node_a",
        ),
        (
            ["src/omnimarket/nodes/node_a/contract.yaml"],
            ["src/omnimarket/nodes/node_b/contract.yaml"],
            "contracts",
        ),
        (
            ["src/omnimarket/events/topics.py"],
            ["src/omnimarket/events/topics.py"],
            "topics",
        ),
        (["pyproject.toml"], ["pyproject.toml"], "registry"),
        (
            ["src/omnimarket/handlers/routing/x.py"],
            ["src/omnimarket/nodes/node_b/handlers/handler_routing.py"],
            "handler_routing",
        ),
        (
            ["src/omnimarket/models/a.py"],
            ["src/omnimarket/models/b.py"],
            "module:models",
        ),
    ],
)
def test_shared_areas_names_the_overlap(
    pr_files: list[str], base_files: list[str], area: str
) -> None:
    assert area in shared_areas(tuple(pr_files), tuple(base_files), (), ())


def test_unrelated_files_share_no_area() -> None:
    assert (
        shared_areas(
            ("src/omnimarket/nodes/node_a/handlers/h.py",),
            ("src/omnimarket/nodes/node_b/handlers/h.py", "docs/x.md"),
            (),
            (),
        )
        == ()
    )


def test_a_test_both_selections_map_into_is_a_shared_area() -> None:
    assert shared_areas(
        ("src/omnimarket/nodes/node_a/handlers/h.py",),
        ("src/omnimarket/nodes/node_b/handlers/h.py",),
        ("tests/test_x.py",),
        ("tests/test_x.py",),
    ) == ("test:tests/test_x.py",)


def test_the_reading_carries_the_ledger_row() -> None:
    facts = _facts(_tree(check=_check()))
    reading = read_merged_tree_gate(facts.prs[0], facts.policy)
    assert reading is not None
    assert reading.verdict is EnumMergedTreeVerdict.PASS
    assert f"base_head={BASE}" in reading.ledger_row
    assert "verdict=pass" in reading.ledger_row
    assert INVARIANT in reading.ledger_row
    assert reading.tests_required == tuple(UNION)
