# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The receipt renderer and its byte-pinned terminal-event hash.

Exemplar: tests/nodes/node_plan_list/test_http_plans.py (typed answers); here at the pure seam.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from hashlib import sha256
from unittest.mock import patch
from uuid import UUID

import pytest
from omnibase_core.enums.enum_tier_cost_type import EnumTierCostType

from omnimarket.models.delegation.wire import (
    ModelDelegationConfig,
    ModelRoutingTier,
    ModelTierCost,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.workflow_receipt_render import (
    WorkflowReceiptNotTerminalError,
    decode_rule_evaluations,
    render_workflow_receipt,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_store import (
    ModelWorkflowRow,
)
from tests.nodes.node_workflow_gateway_effect.fakes import SKILL_TOPIC

pytestmark = pytest.mark.unit
SUBMITTED = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
FINISHED = datetime(2026, 11, 13, 12, 1, tzinfo=UTC)


def _row(**changes: object) -> ModelWorkflowRow:
    fields: dict[str, object] = {
        "workflow_id": UUID(int=1),
        "tenant_id": UUID(int=2),
        "workflow_type": "delegate-skill",
        "status": "completed",
        "envelope_id": UUID(int=3),
        "correlation_id": UUID(int=4),
        "command_topic": SKILL_TOPIC,
        "submitted_at": SUBMITTED,
        "updated_at": FINISHED,
        "terminal_model_used": "qwen",
        "terminal_total_tokens": 12,
        "terminal_latency_ms": 340,
        "result_content": "alive",
    }
    fields.update(changes)
    return ModelWorkflowRow.model_validate(fields)


def test_terminal_event_hash_is_the_pinned_five_field_shape() -> None:
    receipt = render_workflow_receipt(_row(), "ci-run-1")
    # Another repository's replay verifier mirrors exactly this key set; the test fails if it changes.
    pinned = {
        "correlation_id": str(UUID(int=4)),
        "status": "completed",
        "terminal_model_used": "qwen",
        "terminal_total_tokens": 12,
        "terminal_latency_ms": 340,
    }
    expected = sha256(
        json.dumps(pinned, sort_keys=True, default=str).encode()
    ).hexdigest()
    assert receipt.terminal_event_hash == expected
    assert receipt.verifier == "ci-run-1"
    assert receipt.completed_at == FINISHED
    assert receipt.event_count == 1
    assert len(receipt.projection_row_hash) == 64


def test_the_projection_hash_changes_with_the_row_and_not_with_the_verifier() -> None:
    base = render_workflow_receipt(_row(), "a")
    assert (
        render_workflow_receipt(_row(), "b").projection_row_hash
        == base.projection_row_hash
    )
    other = render_workflow_receipt(_row(result_content="different"), "a")
    assert other.projection_row_hash != base.projection_row_hash
    assert other.terminal_event_hash == base.terminal_event_hash  # result is not in it


def test_a_failed_row_carries_its_failure_attribution_and_rule_evidence() -> None:
    receipt = render_workflow_receipt(
        _row(
            status="failed",
            terminal_failure_class="refused",
            terminal_failure_code="ONEX_X",
            terminal_failure_reason="no key",
            terminal_remediation="register a key",
            terminal_rule_evaluations=json.dumps(
                [
                    {
                        "rule": "concise",
                        "enforcement": "blocking",
                        "passed": False,
                        "detail": "long",
                    }
                ]
            ),
        ),
        "r",
    )
    assert receipt.status == "failed"
    assert receipt.terminal_failure_code == "ONEX_X"
    assert [e.rule for e in receipt.rule_evaluations] == ["concise"]


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"status": "published"}, id="not-terminal"),
        pytest.param({"terminal_model_used": None}, id="null-model"),
        pytest.param({"terminal_total_tokens": None}, id="null-tokens"),
        pytest.param({"terminal_latency_ms": None}, id="null-latency"),
    ],
)
def test_a_non_terminal_or_incomplete_row_has_no_receipt(
    changes: dict[str, object],
) -> None:
    with pytest.raises(WorkflowReceiptNotTerminalError):
        render_workflow_receipt(_row(**changes), "r")


def test_a_blank_verifier_is_refused() -> None:
    with pytest.raises(ValueError, match="verifier"):
        render_workflow_receipt(_row(), "  ")


def test_a_completed_row_that_names_a_failure_is_refused() -> None:
    with pytest.raises(ValueError, match="completed"):
        render_workflow_receipt(_row(terminal_failure_code="X"), "r")


def test_rule_evaluation_decoding() -> None:
    assert decode_rule_evaluations(None) == ()
    with pytest.raises(TypeError):
        decode_rule_evaluations('{"not": "a list"}')


def test_receipt_names_the_answering_model_and_the_cost_of_the_tier() -> None:
    from omnimarket.pricing import compute_tier_cost_usd, resolve_tier_cost

    row = _row(
        terminal_route="local", terminal_provider="vllm", terminal_total_tokens=12
    )
    receipt = render_workflow_receipt(row, "ci-run-1")
    assert receipt.terminal_model_used == "qwen"
    expected = compute_tier_cost_usd(
        cost=resolve_tier_cost("local"), prompt_tokens=12, completion_tokens=0
    )
    assert receipt.cost_usd == expected.cash_cost_usd
    assert receipt.cost_measurement_source == expected.measurement_source
    assert receipt.cost_measurement_source != "no_cost_model"
    dumped = receipt.model_dump(mode="json")
    assert dumped["cost_usd"] == expected.cash_cost_usd


def test_receipt_names_the_tenants_own_machine_only_when_it_answered() -> None:
    own = {"terminal_route": "own-machine", "terminal_provider": "edge-1"}
    answered = render_workflow_receipt(_row(**own), "r").model_dump(mode="json")
    assert answered["answering_backend"] == "customer_local"
    assert answered["target_runtime_id"] == "edge-1"
    failed = _row(**own, status="failed", terminal_failure_reason="own-machine-offline")
    elsewhere = _row(terminal_route="local", terminal_provider="vllm")
    for row in (failed, elsewhere):
        dumped = render_workflow_receipt(row, "r").model_dump(mode="json")
        assert "answering_backend" not in dumped
        assert "target_runtime_id" not in dumped


def test_receipt_cost_is_unresolved_not_zero_when_the_route_has_no_cost_model() -> None:
    receipt = render_workflow_receipt(_row(terminal_route=None), "ci-run-1")
    assert receipt.cost_usd is None
    assert receipt.cost_measurement_source == "no_cost_model"


def test_cost_does_not_move_the_pinned_hashes() -> None:
    with_route = render_workflow_receipt(
        _row(terminal_route="local", terminal_provider="vllm"), "a"
    )
    without = render_workflow_receipt(_row(terminal_route=None), "a")
    assert with_route.terminal_event_hash == without.terminal_event_hash


@pytest.mark.parametrize(
    ("route", "cost_usd", "source"),
    [
        pytest.param("local-coder", 0.0, "free_local", id="one-local-tier"),
        pytest.param("local-heavy-reasoning", 0.0, "free_local", id="local-tier"),
        pytest.param("cloud-gemini-flash", 0.000024, "metered", id="one-metered-tier"),
    ],
)
def test_receipt_prices_a_backend_id_route_at_its_declaring_tiers_cost(
    route: str, cost_usd: float, source: str
) -> None:
    receipt = render_workflow_receipt(
        _row(terminal_route=route, terminal_provider="p"), "ci-run-1"
    )
    assert receipt.cost_measurement_source == source
    assert receipt.cost_usd == pytest.approx(cost_usd)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"terminal_route": "not-declared"}, id="no-tier-declares-it"),
        pytest.param({"terminal_route": "own-machine"}, id="own-machine"),
        pytest.param(
            {
                "terminal_route": "cloud-gemini-flash",
                "terminal_credential_source": "customer_key",
            },
            id="tenant-key",
        ),
    ],
)
def test_receipt_leaves_a_route_with_no_platform_price_unpriced(
    changes: dict[str, object],
) -> None:
    receipt = render_workflow_receipt(
        _row(terminal_provider="p", **changes), "ci-run-1"
    )
    assert receipt.cost_usd is None
    assert receipt.cost_measurement_source == "no_cost_model"


def _tier(name: str, cost: ModelTierCost | None) -> ModelRoutingTier:
    # No models: a rung with no declared window is left out of the parsed ladder.
    return ModelRoutingTier(name=name, models=(), cost=cost)


_FREE = ModelTierCost(cost_type=EnumTierCostType.FREE_LOCAL)
_METERED = ModelTierCost(cost_type=EnumTierCostType.METERED, rate_per_1k_usd=1.0)


@pytest.mark.parametrize(
    ("second", "source"),
    [
        pytest.param(_FREE, "free_local", id="agree"),
        pytest.param(_METERED, "no_cost_model", id="disagree"),
        pytest.param(None, "no_cost_model", id="one-tier-unpriced"),
    ],
)
def test_receipt_cost_of_a_backend_two_tiers_declare(
    second: ModelTierCost | None, source: str
) -> None:
    registry = ModelDelegationConfig(tiers=(_tier("a", _FREE), _tier("b", second)))
    with (
        patch("omnimarket.pricing._load_routing_config", return_value=registry),
        patch(
            "omnimarket.nodes.node_workflow_gateway_effect.handlers."
            "workflow_receipt_render._load_backend_tiers",
            return_value={"shared": ("a", "b")},
        ),
    ):
        receipt = render_workflow_receipt(
            _row(terminal_route="shared", terminal_provider="p"), "ci-run-1"
        )
    assert receipt.cost_measurement_source == source
    assert (receipt.cost_usd is None) == (source == "no_cost_model")
