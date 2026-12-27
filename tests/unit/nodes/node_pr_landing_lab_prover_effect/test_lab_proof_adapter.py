# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A proof request reaches the lab work node and its receipt reaches the row's topic."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.models.pr_landing_lab_proof import (
    EnumPrLandingLabProofOutcome,
    ModelPrLandingLabProofPlacementOverlay,
    ModelPrLandingLabProofRequested,
    ModelPrLandingLabProofResult,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_proof_placement import (
    HandlerPrLandingLabProofPlacement,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_proof_receipt import (
    HandlerPrLandingLabProofReceipt,
)

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
HEAD = "a" * 40
NODES = Path(__file__).resolve().parents[4] / "src/omnimarket/nodes"


def _request() -> ModelPrLandingLabProofRequested:
    return ModelPrLandingLabProofRequested(
        correlation_id=uuid4(),
        repository=REPO,
        pr_number=42,
        head_sha=HEAD,
        requested_at=datetime(2026, 9, 27, tzinfo=UTC),
    )


def _placed() -> ModelLabWorkUnitRequest:
    unit = HandlerPrLandingLabProofPlacement(
        overlay=ModelPrLandingLabProofPlacementOverlay(
            target_host="lab-1", argv=("uv", "run", "pytest")
        )
    ).handle(_request())
    assert isinstance(unit, ModelLabWorkUnitRequest)
    return unit


def _receipt(**over: object) -> ModelLabWorkUnitReceipt:
    unit = _placed()
    fields: dict[str, object] = {
        "work_unit_id": unit.work_unit_id,
        "target_host": unit.target_host,
        "host": "lab-1",
        "repo": unit.repo,
        "commit_sha": unit.commit_sha,
        "lane": unit.lane,
        "status": EnumLabWorkUnitStatus.COMPLETED,
        "exit_code": 0,
    }
    fields.update(over)
    return ModelLabWorkUnitReceipt.model_validate(fields)


def test_request_reaches_the_lab_at_the_exact_head() -> None:
    unit = _placed()
    assert (unit.repo, unit.commit_sha, unit.target_host) == (REPO, HEAD, "lab-1")
    assert unit.argv == ["uv", "run", "pytest"]


@pytest.mark.parametrize(
    ("over", "outcome"),
    [
        ({}, EnumPrLandingLabProofOutcome.PASSED),
        ({"exit_code": 1}, EnumPrLandingLabProofOutcome.FAILED),
        (
            {"status": EnumLabWorkUnitStatus.REFUSED, "exit_code": None},
            EnumPrLandingLabProofOutcome.NOT_RUN,
        ),
    ],
)
def test_request_reaches_the_lab_and_the_result_names_the_pull_request(
    over: dict[str, object], outcome: EnumPrLandingLabProofOutcome
) -> None:
    result = HandlerPrLandingLabProofReceipt().handle(_receipt(**over))
    assert result is not None
    assert (result.repository, result.pr_number, result.head_sha) == (REPO, 42, HEAD)
    assert result.outcome is outcome


@pytest.mark.parametrize("over", [{"lane": "another-lane"}, {"commit_sha": "b" * 40}])
def test_request_reaches_the_lab_only_its_own_receipt_is_read(
    over: dict[str, object],
) -> None:
    assert HandlerPrLandingLabProofReceipt().handle(_receipt(**over)) is None


def test_request_reaches_the_lab_or_says_it_did_not() -> None:
    result = HandlerPrLandingLabProofPlacement(
        overlay=ModelPrLandingLabProofPlacementOverlay()
    ).handle(_request())
    assert isinstance(result, ModelPrLandingLabProofResult)
    assert result.outcome is EnumPrLandingLabProofOutcome.NOT_RUN


def test_request_reaches_the_lab_over_declared_topics() -> None:
    def bus(node: str) -> tuple[set[str], set[str]]:
        contract = yaml.safe_load((NODES / node / "contract.yaml").read_text())
        block = contract["event_bus"]
        return set(block["subscribe_topics"]), set(block.get("publish_topics", []))

    hears, says = bus("node_pr_landing_lab_prover_effect")
    lander_hears, lander_says = bus("node_pr_landing_orchestrator")
    assert lander_says & hears == {
        "onex.cmd.omnimarket.pr-landing-lab-proof-requested.v1"
    }
    assert says & lander_hears == {"onex.evt.omnimarket.pr-landing-lab-proof-result.v1"}
    lab = yaml.safe_load(
        (NODES / "node_lab_work_unit_effect/contract.yaml").read_text()
    )
    assert lab["runtime_dispatch"]["command_topic"] in says
