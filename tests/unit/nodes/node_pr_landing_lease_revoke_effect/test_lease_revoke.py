# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lease revoke node (OMN-27683): the landing controller's eight pre-decision revocations as one node.

The recorded controller ticks 16464 to 16763 hold no outcome row for a revocation: the controller writes a revoked lease
id into its state, and the worker-failures and push-failed journals. Each case below is one revocation kind, built from the
controller code that performs it (the log rows are not readable on the host that ran this test), with the worker files and
process table the controller read, and the revoked lease ids the controller would write. Controls: a live lease, a lease
that wrote a result and a lease past its deadline are never revoked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

from omnimarket.models.pr_landing_lease_revoke import (
    ModelRevokeFiles,
    ModelRevokeLease,
    ModelRevokeProbe,
    ModelRevokeRequest,
    ModelRevokeResult,
)
from omnimarket.nodes.node_pr_landing_lease_revoke_effect.handlers.handler_pr_landing_lease_revoke import (
    HandlerPrLandingLeaseRevoke,
    InMemoryLeaseRevokeWriter,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
NOW = "2026-12-14T06:00:00Z"
BEFORE_DEADLINE = "2026-12-14T07:00:00Z"
PASSED_DEADLINE = "2026-12-14T05:00:00Z"
DISPATCH = "a" * 40
MOVED = "b" * 40


def _lease(lid: int, **kw: Any) -> ModelRevokeLease:
    base: dict[str, Any] = {
        "lease_id": lid,
        "pr": "OmniNode-ai/omnibase_infra#4929",
        "dispatch_head": DISPATCH,
        "deadline_at": BEFORE_DEADLINE,
        "engine": "claude_opus",
    }
    return ModelRevokeLease(**{**base, **kw})


def _run(
    leases: list[ModelRevokeLease],
    *,
    dead: list[int],
    files: dict[int, dict[str, Any]] | None = None,
    results: list[dict[str, Any]] | None = None,
    heads: dict[str, str] | None = None,
    out_of_scope: dict[str, str] | None = None,
    excused: list[str] | None = None,
) -> tuple[ModelRevokeResult, InMemoryLeaseRevokeWriter]:
    writer = InMemoryLeaseRevokeWriter()
    request = ModelRevokeRequest(
        correlation_id="c-1",
        now=NOW,
        leases=leases,
        probes=[
            ModelRevokeProbe(
                lease_id=le.lease_id,
                group_alive=le.lease_id not in dead,
                tagged_alive=False,
            )
            for le in leases
        ],
        files=[ModelRevokeFiles(lease_id=lid, **f) for lid, f in (files or {}).items()],
        results=results or [],
        exact_heads=heads or {},
        out_of_scope=out_of_scope or {},
        excused=excused or [],
    )
    container = MagicMock()
    container.get_service.return_value = writer
    return HandlerPrLandingLeaseRevoke(container).handle(request), writer


def test_revoke_limit_exit() -> None:
    """revoke_limit_exits: a dead Claude lease that ended on a usage limit, no result, is revoked."""
    out, writer = _run([_lease(961)], dead=[961], files={961: {"limit_exit": True}})
    assert out.revoked_lease_ids == [961]
    assert out.rows[0].kind == "lease_revoke"
    assert out.rows[0].outcome == "revoked"
    assert out.rows[0].cause == "limit_exit"
    assert writer.revoked == [961]


def test_revoke_push_failed_json() -> None:
    """revoke_push_failures: a dead lease with the worker's push_failed.json and no verified fix."""
    out, _ = _run(
        [_lease(2377, pr="OmniNode-ai/omnibase_core#1875")],
        dead=[2377],
        files={
            2377: {
                "push_failed": {"stage": "pre-push", "output": "hook refused"},
            }
        },
    )
    assert out.revoked_lease_ids == [2377]
    assert out.rows[0].cause == "push_failed"
    assert out.push_failed_rows[0]["cause"] == "push_failed.json"
    assert out.push_failed_rows[0]["lease_id"] == 2377


def test_revoke_push_failed_head_unchanged_on_remote() -> None:
    """revoke_push_failures: a fix_submitted result whose PR is still at the dispatch head on GitHub."""
    out, _ = _run(
        [_lease(7467, pr="OmniNode-ai/omniclaude#2739")],
        dead=[7467],
        results=[{"lease_id": 7467, "kind": "fix_submitted", "head_sha": MOVED}],
        heads={"omniclaude#2739": DISPATCH},
    )
    assert out.revoked_lease_ids == [7467]
    assert out.push_failed_rows[0]["cause"] == "head_unchanged_on_remote"
    assert 7467 not in [r["lease_id"] for r in out.kept_results]


def test_push_failed_waits_when_the_exact_head_is_unread() -> None:
    """The snapshot may trail a push: with no exact head the result is withheld, never judged."""
    out, _ = _run(
        [_lease(7468, pr="OmniNode-ai/omniclaude#2740")],
        dead=[7468],
        results=[{"lease_id": 7468, "kind": "fix_submitted", "head_sha": MOVED}],
        files={7468: {"valid_result": True, "result_file": {"kind": "fix_submitted"}}},
        heads={},
    )
    assert out.revoked_lease_ids == []
    assert out.kept_results == []


def test_retire_judge_review() -> None:
    """retire_judge_reviews: a lease whose brief is a judge review is revoked, its result discarded."""
    out, _ = _run(
        [_lease(3001)],
        dead=[],
        files={3001: {"judge_review": True}},
        results=[{"lease_id": 3001, "kind": "fix_submitted", "head_sha": MOVED}],
    )
    assert out.revoked_lease_ids == [3001]
    assert out.rows[0].cause == "judge_review"
    assert out.kept_results == []


def test_revoke_out_of_scope_and_excused() -> None:
    """revoke_out_of_scope: a repository ruled out loses its open leases; an excused PR keeps its lease."""
    leases = [
        _lease(4001, pr="OmniNode-ai/scoped_repo#9"),
        _lease(4002, pr="OmniNode-ai/scoped_repo#10"),
        _lease(4003, pr="cause:OmniNode-ai/scoped_repo:sig"),
        _lease(4004, pr="OmniNode-ai/omnimarket#1"),
    ]
    out, _ = _run(
        leases,
        dead=[],
        out_of_scope={"scoped_repo": "out of scope"},
        excused=["scoped_repo#10"],
    )
    assert out.revoked_lease_ids == [4001, 4003]
    assert {r.cause for r in out.rows} == {"out_of_scope"}


@pytest.mark.parametrize(
    ("kind", "extra"),
    [
        ("waiting_ci", {}),
        ("blocked", {"reason": "nothing_to_fix: green"}),
        (
            "blocked",
            {"reason": "x", "delegation_reason": "route-refused:bash-hook-parse-error"},
        ),
        ("blocked", {"reason": "lab_capacity_unavailable"}),
    ],
)
def test_revoke_no_attempt_result(kind: str, extra: dict[str, Any]) -> None:
    """revoke_no_attempt_results: a dead PR lease whose worker made no attempt is revoked and journalled."""
    raw = {"kind": kind, **extra}
    out, _ = _run(
        [_lease(5001)],
        dead=[5001],
        files={5001: {"result_file": raw}},
        results=[{"lease_id": 5001, "kind": kind, "head_sha": DISPATCH}],
    )
    assert out.revoked_lease_ids == [5001]
    assert out.rows[0].cause == "no_attempt_result"
    assert out.worker_failure_rows[0]["kind"] == "no_attempt_result"
    assert out.kept_results == []


def test_no_attempt_of_a_live_lease_is_withheld_not_revoked() -> None:
    out, _ = _run(
        [_lease(5002)],
        dead=[],
        files={5002: {"result_file": {"kind": "waiting_ci"}}},
        results=[{"lease_id": 5002, "kind": "waiting_ci", "head_sha": DISPATCH}],
    )
    assert out.revoked_lease_ids == []
    assert out.kept_results == []


def test_record_worker_no_result_revokes_before_the_deadline() -> None:
    """record_worker_no_results: a dead lease with no result file is journalled, and revoked before its deadline."""
    out, _ = _run([_lease(6001)], dead=[6001])
    assert out.revoked_lease_ids == [6001]
    assert out.worker_failure_rows[0]["kind"] == "no_result_file"
    assert out.worker_failure_rows[0]["lease_id"] == 6001


def test_revoke_no_result_exit_of_a_cause_lease() -> None:
    """revoke_no_result_exits: a cause lease with no result, ended before its deadline, is revoked."""
    out, _ = _run(
        [_lease(6002, pr="cause:OmniNode-ai/omnibase_infra:sig")],
        dead=[6002],
        files={6002: {"no_result_diagnostic": True}},
    )
    assert out.revoked_lease_ids == [6002]
    assert out.rows[0].cause == "no_result_exit"
    assert out.worker_failure_rows == []


def test_revoke_moved_head_timeout() -> None:
    """revoke_moved_head_timeouts: a lease that ran to its deadline while its PR left the dispatch head."""
    out, _ = _run(
        [_lease(7371, deadline_at=PASSED_DEADLINE)],
        dead=[7371],
        files={7371: {"no_result_diagnostic": True}},
        heads={"omnibase_infra#4929": MOVED},
    )
    assert out.revoked_lease_ids == [7371]
    assert out.rows[0].cause == "moved_head_timeout"


def test_controls_are_never_revoked() -> None:
    """A timed-out lease at the same head, a live lease and a lease with a result recorded keep their lease."""
    out, writer = _run(
        [
            _lease(8001, deadline_at=PASSED_DEADLINE),
            _lease(8002),
            _lease(8003, result_recorded_at=NOW),
            _lease(8004, deadline_at=PASSED_DEADLINE, pr="cause:OmniNode-ai/x:sig"),
        ],
        dead=[8001, 8003, 8004],
        files={
            8001: {"no_result_diagnostic": True},
            8003: {"limit_exit": True},
            8004: {"no_result_diagnostic": True},
        },
        heads={"omnibase_infra#4929": DISPATCH},
    )
    assert out.revoked_lease_ids == []
    assert writer.revoked == []
    assert out.rows == []


def test_the_revoked_ids_are_written_once_each_in_order() -> None:
    out, writer = _run(
        [_lease(2), _lease(1)],
        dead=[1, 2],
        files={1: {"limit_exit": True}, 2: {"limit_exit": True}},
    )
    assert out.revoked_lease_ids == [1, 2]
    assert writer.revoked == [1, 2]


def test_the_landing_workflow_names_the_node_as_a_step_with_its_own_command_topic() -> (
    None
):
    workflow = yaml.safe_load(
        (
            REPO / "src/omnimarket/contracts/landing_workflow/landing_workflow.v1.yaml"
        ).read_text(encoding="utf-8")
    )
    steps = [
        s
        for s in workflow["steps"]
        if s["node"] == "node_pr_landing_lease_revoke_effect"
    ]
    assert len(steps) == 1
    contract = (
        REPO / "src/omnimarket/nodes/node_pr_landing_lease_revoke_effect/contract.yaml"
    ).read_text(encoding="utf-8")
    assert steps[0]["command_topic"] in contract


def test_the_inventory_row_reads_ported_with_the_node_name() -> None:
    inventory = yaml.safe_load(
        (REPO / "docs/reference/landing_controller_act_inventory.yaml").read_text(
            encoding="utf-8"
        )
    )
    row = next(r for r in inventory["rows"] if r["kind"] == "lease_revoke")
    assert row["status"] == "ported"
    assert "node_pr_landing_lease_revoke_effect" in row["nodes"]


def test_the_contract_declares_the_completed_event_as_its_terminal_event() -> None:
    contract = yaml.safe_load(
        (
            REPO
            / "src/omnimarket/nodes/node_pr_landing_lease_revoke_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    completed = "onex.evt.omnimarket.pr-landing-lease-revoke-completed.v1"
    assert contract["terminal_event"] == completed
    assert contract["event_bus"]["publish_topics"] == [completed]
