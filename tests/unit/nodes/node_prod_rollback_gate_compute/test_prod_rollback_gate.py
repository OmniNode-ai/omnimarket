# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Branch coverage for the pure prod-rollback gate.

One test per return point, because the point of the typed outcome is that a
consumer can branch on it without parsing English -- a branch whose outcome is
wrong is indistinguishable from a correct one until something downstream acts on
the wrong token. The allowed case is asserted both ways round: that it allows,
and that every refusal carries no usable target, since `allowed` and
`rollback_target_digest` disagreeing is the failure that would let a consumer
ignoring `allowed` dispatch a refused rollback.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.enums.enum_runtime_lane import EnumRuntimeLane

from omnimarket.events.runtime_deployment import (
    EnumProdHealth,
    ModelProdHealthFact,
    ModelProdPromotionGrant,
)
from omnimarket.nodes.node_prod_rollback_gate_compute.handlers.handler_prod_rollback_gate import (
    HandlerProdRollbackGate,
    evaluate_gate,
)
from omnimarket.nodes.node_prod_rollback_gate_compute.models.model_prod_rollback_gate import (
    EnumProdRollbackOutcome,
    ModelProdRollbackGateCommand,
    ModelProdRollbackGateDecision,
)

NOW = datetime(2026, 12, 30, 18, 0, 0, tzinfo=UTC)
SERVING = "sha256:1111111111111111111111111111111111111111111111111111111111111111"
TARGET = "sha256:2222222222222222222222222222222222222222222222222222222222222222"
BATCH = "batch-42"
APPROVER = "jonah"
DISPATCHER = "jake"


def _grant(**overrides: object) -> ModelProdPromotionGrant:
    """A valid second grant for the rollback target, overridable per test.

    Built as a typed instance then overridden with ``model_copy``, so the
    keyword names are checked against the model instead of being splatted from
    an untyped dict. A test that misspells a field fails here, not silently.
    """
    base = ModelProdPromotionGrant(
        grant_id="grant-rollback-1",
        approved_lane=EnumRuntimeLane.PROD,
        approved_image_digest=TARGET,
        approved_promotion_batch_id=BATCH,
        approved_by=APPROVER,
        created_at=NOW - timedelta(minutes=10),
        expires_at=NOW + timedelta(hours=1),
    )
    if not overrides:
        return base
    unknown = set(overrides) - set(type(base).model_fields)
    assert not unknown, f"not fields of ModelProdPromotionGrant: {sorted(unknown)}"
    return base.model_copy(update=dict(overrides))


def _command(**overrides: object) -> ModelProdRollbackGateCommand:
    """A command that passes every check, overridable per test."""
    base: dict[str, object] = {
        "runtime_lane": EnumRuntimeLane.PROD,
        "deploy_has_run": True,
        "serving_image_digest": SERVING,
        "rollback_target_digest": TARGET,
        "serving_digest_pinned": True,
        "rollback_target_pinned": True,
        "promotion_batch_id": BATCH,
        "rollback_grant": _grant(),
        "requested_by": DISPATCHER,
        "evaluated_at": NOW,
        "correlation_id": uuid4(),
    }
    base.update(overrides)
    unknown = set(base) - set(ModelProdRollbackGateCommand.model_fields)
    assert not unknown, f"not fields of ModelProdRollbackGateCommand: {sorted(unknown)}"
    return ModelProdRollbackGateCommand.model_validate(base)


def test_allows_a_fully_authorized_rollback() -> None:
    decision = evaluate_gate(_command())
    assert decision.allowed is True
    assert decision.outcome is EnumProdRollbackOutcome.ALLOWED
    assert decision.rollback_target_digest == TARGET
    assert decision.serving_image_digest == SERVING
    assert decision.grant_id == "grant-rollback-1"


def test_non_prod_lane_is_not_gated() -> None:
    decision = evaluate_gate(
        _command(runtime_lane=EnumRuntimeLane.DEV, rollback_grant=None)
    )
    assert decision.allowed is True
    assert decision.outcome is EnumProdRollbackOutcome.ALLOWED_LANE_NOT_GATED
    assert decision.rollback_target_digest == TARGET


def test_prod_requires_a_deterministic_evaluated_at() -> None:
    # A missing stamp is a caller bug, not a refusal: the compute owns no clock
    # and must not silently substitute one.
    with pytest.raises(ValueError, match="deterministic evaluated_at"):
        evaluate_gate(_command(evaluated_at=None))


def test_a_promotion_that_never_deployed_is_an_abort_not_a_rollback() -> None:
    decision = evaluate_gate(_command(deploy_has_run=False))
    assert decision.allowed is False
    assert decision.outcome is EnumProdRollbackOutcome.NOT_A_ROLLBACK_DEPLOY_NEVER_RAN
    assert "abort path" in decision.reason


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            {"serving_image_digest": None},
            EnumProdRollbackOutcome.MISSING_SERVING_DIGEST,
        ),
        (
            {"serving_image_digest": "   "},
            EnumProdRollbackOutcome.MISSING_SERVING_DIGEST,
        ),
        (
            {"rollback_target_digest": None},
            EnumProdRollbackOutcome.MISSING_ROLLBACK_TARGET,
        ),
        (
            {"rollback_target_digest": SERVING, "rollback_grant": None},
            EnumProdRollbackOutcome.TARGET_EQUALS_SERVING,
        ),
        (
            {"serving_digest_pinned": False},
            EnumProdRollbackOutcome.SERVING_DIGEST_NOT_PINNED,
        ),
        (
            {"rollback_target_pinned": False},
            EnumProdRollbackOutcome.ROLLBACK_TARGET_NOT_PINNED,
        ),
    ],
)
def test_target_refusals(
    overrides: dict[str, object], expected: EnumProdRollbackOutcome
) -> None:
    decision = evaluate_gate(_command(**overrides))
    assert decision.allowed is False
    assert decision.outcome is expected


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"rollback_grant": None}, EnumProdRollbackOutcome.MISSING_ROLLBACK_GRANT),
        (
            {"rollback_grant": _grant(consumed_at=NOW - timedelta(minutes=1))},
            EnumProdRollbackOutcome.CONSUMED_ROLLBACK_GRANT,
        ),
        (
            {"rollback_grant": _grant(expires_at=NOW - timedelta(minutes=1))},
            EnumProdRollbackOutcome.EXPIRED_ROLLBACK_GRANT,
        ),
        (
            # Expiry is inclusive: a grant expiring exactly at evaluation is spent.
            {"rollback_grant": _grant(expires_at=NOW)},
            EnumProdRollbackOutcome.EXPIRED_ROLLBACK_GRANT,
        ),
        (
            {"rollback_grant": _grant(approved_lane=EnumRuntimeLane.STABILITY_TEST)},
            EnumProdRollbackOutcome.GRANT_LANE_MISMATCH,
        ),
        (
            # A grant naming the SERVING digest authorizes the promotion being
            # undone; it must not authorize its own reversal.
            {"rollback_grant": _grant(approved_image_digest=SERVING)},
            EnumProdRollbackOutcome.GRANT_TARGET_MISMATCH,
        ),
        (
            {"rollback_grant": _grant(approved_promotion_batch_id="batch-other")},
            EnumProdRollbackOutcome.GRANT_BATCH_MISMATCH,
        ),
    ],
)
def test_grant_refusals(
    overrides: dict[str, object], expected: EnumProdRollbackOutcome
) -> None:
    decision = evaluate_gate(_command(**overrides))
    assert decision.allowed is False
    assert decision.outcome is expected


def test_dual_control_refuses_the_approver_dispatching_their_own_grant() -> None:
    decision = evaluate_gate(_command(requested_by=APPROVER))
    assert decision.allowed is False
    assert decision.outcome is EnumProdRollbackOutcome.GRANT_SELF_DISPATCHED
    assert "two people" in decision.reason


def test_dual_control_is_case_and_whitespace_insensitive() -> None:
    # "Jonah " and "jonah" are one person; a comparison that missed it would let
    # the same human hold both halves by typing their name differently.
    decision = evaluate_gate(_command(requested_by="  Jonah "))
    assert decision.allowed is False
    assert decision.outcome is EnumProdRollbackOutcome.GRANT_SELF_DISPATCHED


def test_a_missing_dispatcher_identity_fails_closed() -> None:
    decision = evaluate_gate(_command(requested_by=None))
    assert decision.allowed is False
    assert decision.outcome is EnumProdRollbackOutcome.GRANT_SELF_DISPATCHED


def test_batch_is_only_checked_when_the_command_names_one() -> None:
    decision = evaluate_gate(_command(promotion_batch_id=None))
    assert decision.allowed is True
    assert decision.outcome is EnumProdRollbackOutcome.ALLOWED


@pytest.mark.parametrize(
    "health",
    [EnumProdHealth.HEALTHY, EnumProdHealth.UNHEALTHY, EnumProdHealth.UNKNOWN],
)
def test_probed_health_is_recorded_and_gates_nothing(
    health: EnumProdHealth,
) -> None:
    # A rollback is what you do BECAUSE prod is unhealthy, so health must not
    # gate it in either direction; it rides along for the audit row.
    fact = ModelProdHealthFact(
        health=health, probed_at=NOW, source="https://prod.invalid/healthz"
    )
    decision = evaluate_gate(_command(prod_health=fact))
    assert decision.allowed is True
    assert decision.prod_health == fact


def test_every_refusal_carries_no_usable_target() -> None:
    refusals: list[ModelProdRollbackGateDecision] = [
        evaluate_gate(_command(deploy_has_run=False)),
        evaluate_gate(_command(serving_image_digest=None)),
        evaluate_gate(_command(rollback_target_digest=None)),
        evaluate_gate(_command(serving_digest_pinned=False)),
        evaluate_gate(_command(rollback_target_pinned=False)),
        evaluate_gate(_command(rollback_grant=None)),
        evaluate_gate(_command(requested_by=APPROVER)),
    ]
    for decision in refusals:
        assert decision.allowed is False, decision.outcome
        assert decision.rollback_target_digest is None, decision.outcome
        assert decision.outcome is not EnumProdRollbackOutcome.ALLOWED


def test_the_decision_is_deterministic_on_the_same_facts() -> None:
    command = _command()
    assert evaluate_gate(command) == evaluate_gate(command)


@pytest.mark.asyncio
async def test_handler_defb_dispatch_returns_the_decision_directly() -> None:
    decision = await HandlerProdRollbackGate().handle(_command())
    assert isinstance(decision, ModelProdRollbackGateDecision)
    assert decision.allowed is True


class TestContractSurface:
    """The contract declares a pure in-process gate with no bus surface.

    An earlier draft gave this node a command topic and an event topic. Nothing
    published the one and nothing consumed the other, so the topic graph gate
    refused both as dangling, and the invented topics dragged in broker grants
    for traffic that never flows. The gate is called in process; OMN-28792 adds
    topics when it adds the publisher and subscriber that make them real. This
    pins that, so a topic cannot reappear without a consumer.
    """

    @staticmethod
    def _contract() -> dict[str, object]:
        import yaml

        path = (
            Path(__file__).resolve().parents[4]
            / "src"
            / "omnimarket"
            / "nodes"
            / "node_prod_rollback_gate_compute"
            / "contract.yaml"
        )
        loaded = yaml.safe_load(path.read_text())
        assert isinstance(loaded, dict)
        return loaded

    def test_the_gate_declares_no_bus_surface(self) -> None:
        contract = self._contract()

        # The bus block is stated EMPTY, not left out: local_invocation_check reads
        # these keys, and an absent block cannot be told apart from an oversight.
        assert contract["event_bus"] == {
            "subscribe_topics": [],
            "publish_topics": [],
        }
        assert "terminal_event" not in contract
        assert contract["metadata"]["transport_type"] == "local"
        assert contract["descriptor"]["runtime_profiles"] == []
        assert contract["runtime_dispatch"]["addressable"] is False

    def test_the_contract_says_how_the_gate_is_run(self) -> None:
        contract = self._contract()
        dispatch = contract["runtime_dispatch"]
        assert isinstance(dispatch, dict)

        # TRIGGER-CHECK is satisfied by on_demand, not by a topic subscription.
        on_demand = dispatch["on_demand"]
        assert isinstance(on_demand, dict)
        assert "node_prod_rollback_gate_compute" in on_demand["command"]
        assert on_demand["owner"].strip()

    def test_the_declared_models_are_the_gate_s_own(self) -> None:
        contract = self._contract()
        own = "omnimarket.nodes.node_prod_rollback_gate_compute.models.model_prod_rollback_gate"

        assert contract["input_model"]["module"] == own
        assert contract["input_model"]["name"] == "ModelProdRollbackGateCommand"
        assert contract["output_model"]["module"] == own
        assert contract["output_model"]["name"] == "ModelProdRollbackGateDecision"


def test_the_node_is_registered_as_an_onex_node_entry_point() -> None:
    """AC6. The runtime finds this node only through its entry point.

    The sweep being clean and the metadata scope passing are both true of a
    tree WITHOUT this node, so neither distinguishes it being registered from
    it being absent. This names it.
    """
    from importlib.metadata import entry_points

    registered = {entry.name for entry in entry_points(group="onex.nodes")}

    assert "node_prod_rollback_gate_compute" in registered
    assert (
        entry_points(group="onex.nodes")["node_prod_rollback_gate_compute"].value
        == "omnimarket.nodes.node_prod_rollback_gate_compute"
    )
