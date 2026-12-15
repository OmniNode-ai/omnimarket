# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_pr_landing_worker_lease_effect (OMN-27680): contract topic in, one typed row out."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_pr_landing_worker_lease_effect.handlers.handler_worker_lease import (
    HandlerWorkerLease,
)
from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelWorkerLeaseRequest,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_pr_landing_worker_lease_effect/contract.yaml"
)


def test_golden_chain_command_topic_to_one_row_per_action() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.pr-landing-worker-lease-requested.v1"
    ]
    head = "a" * 40
    result = HandlerWorkerLease().handle(
        ModelWorkerLeaseRequest(
            operation="dispatch_worker",
            tick=16466,
            subject="acme/widget#7",
            head_sha=head,
            lease_id=1,
            live_head="b" * 40,
        )
    )
    assert (result.row.kind, result.row.outcome) == ("dispatch_worker", "head-moved")


def test_golden_chain_unwired_starter_is_spawn_failed_not_a_started_process() -> None:
    result = HandlerWorkerLease().handle(
        ModelWorkerLeaseRequest(
            operation="dispatch_worker",
            tick=16466,
            subject="acme/widget#7",
            head_sha="a" * 40,
            lease_id=1,
        )
    )
    assert result.row.outcome == "spawn-failed"
