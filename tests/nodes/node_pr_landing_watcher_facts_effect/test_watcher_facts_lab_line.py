# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The watcher facts mapper reads the newest Lab line into the lab_line fact (OMN-26736)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
import yaml

from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    load_head_lab_line_rule,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    HandlerPrLandingWatcherFacts,
    InMemoryLandingFactsSink,
    map_watcher_state,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_errors import (
    WatcherFactsSourceError,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_ports import (
    InMemoryWatcherStateSource,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    ModelWatcherFactsRequest,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts_overlay import (
    ModelWatcherFactsOverlay,
)

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_pr_landing_watcher_facts_effect"
)
STAMP = "2026-11-20T14:00:00Z"
HEAD = "9" * 40
OLD = "1" * 40
KEY = "OmniNode-ai/omnimarket#9"


def _overlay() -> ModelWatcherFactsOverlay:
    raw = yaml.safe_load(
        (NODE / "watcher_facts.overlay.example.yaml").read_text(encoding="utf-8")
    )
    raw["repositories"] = ["omnimarket"]
    return ModelWatcherFactsOverlay.model_validate(raw)


def _state(body: str) -> dict[str, object]:
    return {
        "last_tick": STAMP,
        "branches": {"omnimarket@dev": {"sha": "b" * 40}},
        "prs": {
            "omnimarket#9": {
                "facts": {
                    "repo": "omnimarket",
                    "number": 9,
                    "state": "OPEN",
                    "draft": False,
                    "head_sha": HEAD,
                    "base": "dev",
                    "node_id": "PR_9",
                    "created_at": "2026-11-19T00:00:00Z",
                    "body": body,
                },
                "ci": {
                    "sha": HEAD,
                    "verdict": "GREEN",
                    "runs": [["lint", "completed", "success", STAMP]],
                },
                "review": {"merge_state": "CLEAN"},
                "queued": False,
            }
        },
    }


REQ = {"omnimarket:dev": ["lint"]}


def _kinds(state: dict[str, object], lab: dict[str, list[str]] | None) -> list[str]:
    facts = map_watcher_state(
        state, _overlay(), REQ, lab, lab_rule=load_head_lab_line_rule()
    )
    return [a.kind.value for a in decide_landing(facts).actions]


def test_body_lab_line_naming_an_older_head_with_comments_read_is_not_merged() -> None:
    state = _state(f"Lab: host h1, head={OLD}, ran tests, passed")
    facts = map_watcher_state(
        state, _overlay(), REQ, {KEY: []}, lab_rule=load_head_lab_line_rule()
    )
    assert facts.prs[0].lab_line is not None
    assert facts.prs[0].lab_line.named_head == OLD
    assert "merge" not in _kinds(state, {KEY: []})


def test_a_newer_comment_lab_line_naming_the_head_wins_over_the_body() -> None:
    state = _state(f"Lab: host h1, head={OLD}, passed")
    comments = {KEY: [f"Lab: head={HEAD} host h1 passed"]}
    facts = map_watcher_state(
        state, _overlay(), REQ, comments, lab_rule=load_head_lab_line_rule()
    )
    assert facts.prs[0].lab_line is not None
    assert facts.prs[0].lab_line.named_head == HEAD
    assert "merge" in _kinds(state, comments)


def test_body_lab_line_naming_the_head_merges_with_comments_unread() -> None:
    state = _state(f"Lab: host h1, head={HEAD}, passed")
    assert "merge" in _kinds(state, None)


def test_older_head_with_comments_unread_leaves_the_fact_unread_not_asserted() -> None:
    state = _state(f"Lab: host h1, head={OLD}, passed")
    facts = map_watcher_state(
        state, _overlay(), REQ, lab_rule=load_head_lab_line_rule()
    )
    assert facts.prs[0].lab_line is None


def test_no_lab_line_anywhere_with_comments_read_is_needs_proof() -> None:
    state = _state("just a body")
    facts = map_watcher_state(
        state, _overlay(), REQ, {KEY: ["unrelated"]}, lab_rule=load_head_lab_line_rule()
    )
    assert facts.prs[0].lab_line is not None
    assert facts.prs[0].lab_line.named_head is None


@pytest.mark.parametrize(
    "observed", ["observed=not yet green", "observed=3 failed", "observed=pending"]
)
@pytest.mark.parametrize("comments_read", [False, True])
def test_ac7_a_lab_line_at_the_head_with_no_pass_is_not_counted(
    observed: str, comments_read: bool
) -> None:
    state = _state(f"Lab: host h1, head={HEAD}, exit 0, {observed}")
    lab: dict[str, list[str]] | None = {KEY: []} if comments_read else None
    facts = map_watcher_state(
        state, _overlay(), REQ, lab, lab_rule=load_head_lab_line_rule()
    )
    assert facts.prs[0].lab_line is not None
    assert facts.prs[0].lab_line.named_head is None
    assert "merge" not in _kinds(state, lab)


@pytest.mark.parametrize("comments_read", [False, True])
def test_ac7_control_a_passing_lab_line_at_the_head_is_counted(
    comments_read: bool,
) -> None:
    state = _state(f"Lab: host h1, head={HEAD}, exit 0, 12 passed, 0 failed")
    lab: dict[str, list[str]] | None = {KEY: []} if comments_read else None
    assert "merge" in _kinds(state, lab)


@pytest.mark.parametrize(
    ("observed", "counted"),
    [("exit 0; exit_code=1", False), ("exit 0; 3 failed at the merge base", True)],
)
def test_lab_line_head_failure_is_read_by_the_rule_the_pass_is_handed(
    observed: str, counted: bool
) -> None:
    """The one pass of the node writes its facts with the rule it was handed."""
    sink = InMemoryLandingFactsSink()
    HandlerPrLandingWatcherFacts(
        overlay=_overlay(),
        state_source=InMemoryWatcherStateSource(
            _state(f"Lab: host h1, head={HEAD}, {observed}")
        ),
        sink=sink,
        now=lambda: datetime(2026, 11, 20, 14, 0, tzinfo=UTC),
        required_contexts=REQ,
        lab_rule=load_head_lab_line_rule(),
    ).handle(ModelWatcherFactsRequest(correlation_id=UUID(int=1)))
    lab_line = sink.written[0].prs[0].lab_line
    assert (lab_line is not None and lab_line.named_head == HEAD) is counted


@pytest.mark.parametrize("comments", [None, {KEY: []}], ids=["unread", "read"])
def test_lab_line_head_failure_mapping_refuses_without_the_rule(
    comments: dict[str, list[str]] | None,
) -> None:
    """Without the rule the mapping must not fall back to the one that lacks the head check."""
    state = _state(f"Lab: host h1, head={HEAD}, exit 0; exit_code=1")
    with pytest.raises(WatcherFactsSourceError, match="lab_rule"):
        map_watcher_state(state, _overlay(), REQ, comments)
