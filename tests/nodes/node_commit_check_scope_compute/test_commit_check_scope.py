# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which files a commit is checked on (OMN-28372).

``fixtures/recorded_merges.json`` holds five recorded merges as file lists. Their answers were read from git's
combined diff (``git diff-tree --cc``), not decided by a model. Every list keeps its count and set relations; a
path outside a public repository's answer is replaced by a numbered name.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_commit_check_scope_compute as node_package
from omnimarket.nodes.node_commit_check_scope_compute.handlers.handler_commit_check_scope import (
    CommitCheckScope,
)
from omnimarket.nodes.node_commit_check_scope_compute.models.model_commit_check_scope import (
    ModelCommitCheckScopeRequest,
    ModelCommitCheckScopeResult,
)

pytestmark = pytest.mark.unit

_FIXTURE = Path(__file__).parent / "fixtures" / "recorded_merges.json"
_RECORDED: list[dict[str, object]] = json.loads(_FIXTURE.read_text())

Decision = Callable[[ModelCommitCheckScopeRequest], ModelCommitCheckScopeResult]


def _case(
    name: str,
    files: list[str],
    reason: str,
    *,
    merge_parent: str | None = None,
    staged: tuple[str, ...] = (),
    differs: tuple[str, ...] = (),
    changed: tuple[str, ...] = (),
    untracked: tuple[str, ...] = (),
) -> dict[str, object]:
    return {
        "name": name,
        "request": {
            "merge_parent": merge_parent,
            "staged": list(staged),
            "differs_from_merge_parent": list(differs),
            "changed": list(changed),
            "untracked": list(untracked),
        },
        "expected": {"files": files, "reason": reason},
    }


# One or more cases written by hand for each of the four written rules.
_RULE_CASES = [
    _case(
        "rule1-merge-keeps-files-differing-from-both-parents",
        ["edited.py", "resolved.py"],
        "merge",
        merge_parent="abc123",
        staged=("resolved.py", "brought_in.py", "edited.py"),
        differs=("resolved.py", "edited.py", "resolved.py"),
        changed=("brought_in.py",),
        untracked=("scratch.py",),
    ),
    _case(
        "rule1-merge-with-nothing-differing-is-still-merge",
        [],
        "merge",
        merge_parent="abc123",
        staged=("brought_in.py",),
    ),
    _case(
        "rule2-staged-only",
        ["a.py", "b.py"],
        "staged",
        staged=("b.py", "a.py", "b.py"),
        changed=("c.py",),
        untracked=("d.py",),
    ),
    _case(
        "rule3-changed-and-untracked",
        ["changed.py", "new.py"],
        "working_tree",
        changed=("changed.py",),
        untracked=("new.py", "changed.py"),
    ),
    _case("rule3-untracked-only", ["new.py"], "working_tree", untracked=("new.py",)),
    _case("rule3-nothing", [], "nothing"),
    _case(
        "rule4-unstaged-name-ignored-in-a-merge",
        ["a.py"],
        "merge",
        merge_parent="abc123",
        staged=("a.py",),
        differs=("a.py", "not_staged.py"),
    ),
    _case(
        "rule4-differs-list-ignored-without-a-merge",
        ["a.py"],
        "staged",
        staged=("a.py",),
        differs=("not_staged.py",),
    ),
]


def _refused(decision: Decision, cases: list[dict[str, object]]) -> list[object]:
    """Names of the cases a decision gets wrong."""
    wrong: list[object] = []
    for case in cases:
        request = ModelCommitCheckScopeRequest.model_validate(case["request"])
        result = decision(request)
        if result.model_dump(mode="json") != case["expected"]:
            wrong.append(case["name"])
    return wrong


def _real(request: ModelCommitCheckScopeRequest) -> ModelCommitCheckScopeResult:
    return CommitCheckScope().handle(request)


def test_recorded_merges_and_rule_cases_get_their_answer() -> None:
    assert [case["name"] for case in _RECORDED] == [
        "market-941-against-5",
        "infra-219-against-1",
        "market-45-against-0",
        "plugin-38-against-0",
        "plugin-3-against-0",
    ]
    assert _refused(_real, _RECORDED + _RULE_CASES) == []


def _keeps_every_staged_file(
    request: ModelCommitCheckScopeRequest,
) -> ModelCommitCheckScopeResult:
    if request.merge_parent is not None:
        return ModelCommitCheckScopeResult(
            files=sorted(set(request.staged)), reason="merge"
        )
    return _real(request)


def _drops_a_file_edited_during_the_merge(
    request: ModelCommitCheckScopeRequest,
) -> ModelCommitCheckScopeResult:
    answer = _real(request)
    if answer.reason == "merge":
        return ModelCommitCheckScopeResult(files=answer.files[1:], reason="merge")
    return answer


def _ignores_untracked_files(
    request: ModelCommitCheckScopeRequest,
) -> ModelCommitCheckScopeResult:
    return _real(request.model_copy(update={"untracked": []}))


@pytest.mark.parametrize(
    "planted",
    [
        _keeps_every_staged_file,
        _drops_a_file_edited_during_the_merge,
        _ignores_untracked_files,
    ],
)
def test_planted_wrong_decision_is_refused(planted: Decision) -> None:
    assert _refused(planted, _RECORDED + _RULE_CASES)


def test_contract_publishes_the_completed_event() -> None:
    contract = yaml.safe_load(
        (Path(node_package.__file__).parent / "contract.yaml").read_text()
    )
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.commit-check-scope-completed.v1"
    ]
