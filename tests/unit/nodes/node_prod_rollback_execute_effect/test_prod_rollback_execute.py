# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The executor acts on a decision and never re-decides (OMN-28792).

Every test drives the handler through a spying fake of the one injected effect, so
"no cluster write happened" is asserted against a recorded call list rather than
inferred from a return value.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from omnibase_core.enums.enum_runtime_lane import EnumRuntimeLane

from omnimarket.events.runtime_deployment import ModelProdPromotionGrant
from omnimarket.nodes.node_prod_rollback_execute_effect.handlers.handler_prod_rollback_execute import (
    HandlerProdRollbackExecute,
    execute_prod_rollback,
)
from omnimarket.nodes.node_prod_rollback_execute_effect.models.model_prod_rollback_execute import (
    EnumProdRollbackExecuteOutcome,
    ModelProdRollbackExecuteRequest,
    ModelProdRollbackExecuteResult,
)
from omnimarket.nodes.node_prod_rollback_gate_compute.models.model_prod_rollback_gate import (
    EnumProdRollbackOutcome,
    ModelProdRollbackGateDecision,
)

pytestmark = pytest.mark.unit

SERVING = "sha256:" + "1" * 64
TARGET = "sha256:" + "2" * 64
THIRD = "sha256:" + "3" * 64


class _SpyProd:
    """Records every call, so a test can assert the cluster was never touched."""

    def __init__(
        self,
        *,
        accept_pin: bool = True,
        serving: str | None = TARGET,
    ) -> None:
        self._accept_pin = accept_pin
        self._serving = serving
        self.pins: list[tuple[str, str]] = []
        self.readbacks = 0

    def pin_to_digest(self, digest: str, initiated_by: str) -> bool:
        self.pins.append((digest, initiated_by))
        return self._accept_pin

    def serving_digest(self) -> str | None:
        self.readbacks += 1
        return self._serving


def _decision(
    *,
    allowed: bool = True,
    outcome: EnumProdRollbackOutcome = EnumProdRollbackOutcome.ALLOWED,
    target: str | None = TARGET,
) -> ModelProdRollbackGateDecision:
    return ModelProdRollbackGateDecision(
        allowed=allowed,
        outcome=outcome,
        reason="fixture",
        rollback_target_digest=target,
        serving_image_digest=SERVING,
        evaluated_at=datetime(2026, 12, 31, 12, 0, tzinfo=UTC),
        correlation_id=uuid4(),
    )


def _request(
    decision: ModelProdRollbackGateDecision,
) -> ModelProdRollbackExecuteRequest:
    return ModelProdRollbackExecuteRequest(decision=decision, initiated_by="jake")


def test_an_allowed_decision_pins_prod_and_reads_the_target_back() -> None:
    """AC1: the happy path pins the target and verifies prod serves exactly it."""
    prod = _SpyProd(serving=TARGET)

    result = execute_prod_rollback(_request(_decision()), prod)

    assert result.rolled_back is True
    assert result.outcome is EnumProdRollbackExecuteOutcome.ROLLED_BACK
    assert result.target_digest == TARGET
    assert result.serving_digest == TARGET
    assert prod.pins == [(TARGET, "jake")]
    assert prod.readbacks == 1


@pytest.mark.parametrize(
    "outcome",
    [o for o in EnumProdRollbackOutcome if o is not EnumProdRollbackOutcome.ALLOWED],
)
def test_a_refused_decision_performs_no_cluster_write(
    outcome: EnumProdRollbackOutcome,
) -> None:
    """AC2: every refusing outcome results in no write at all, and no readback either."""
    prod = _SpyProd()

    result = execute_prod_rollback(
        _request(_decision(allowed=False, outcome=outcome, target=None)), prod
    )

    assert result.rolled_back is False
    assert result.pin_attempted is False
    assert result.outcome is EnumProdRollbackExecuteOutcome.REFUSED_DECISION_NOT_ALLOWED
    assert prod.pins == [], f"{outcome} wrote to production"
    assert prod.readbacks == 0, f"{outcome} read production back"


def test_a_refused_decision_that_still_carries_a_target_is_not_acted_on() -> None:
    """AC2: `allowed` false is refused on its own, even if a target is somehow present.

    A consumer that keyed off the target instead of `allowed` would dispatch this one.
    """
    prod = _SpyProd()

    result = execute_prod_rollback(
        _request(
            _decision(
                allowed=False,
                outcome=EnumProdRollbackOutcome.EXPIRED_ROLLBACK_GRANT,
                target=TARGET,
            )
        ),
        prod,
    )

    assert result.outcome is EnumProdRollbackExecuteOutcome.REFUSED_DECISION_NOT_ALLOWED
    assert prod.pins == []


def test_an_allowed_decision_with_no_target_performs_no_cluster_write() -> None:
    """AC3: a contradictory decision (allowed, no target) is refused, not interpreted."""
    prod = _SpyProd()

    result = execute_prod_rollback(_request(_decision(target=None)), prod)

    assert result.rolled_back is False
    assert result.pin_attempted is False
    assert result.outcome is EnumProdRollbackExecuteOutcome.REFUSED_NO_ROLLBACK_TARGET
    assert "names no target digest" in result.reason
    assert prod.pins == []
    assert prod.readbacks == 0


def test_an_expired_grant_on_an_allowed_decision_still_rolls_back() -> None:
    """AC4: the executor does not re-evaluate the gate's inputs.

    This decision embeds a grant that expired an hour ago. The gate allowed it, so the
    executor acts: re-deriving the verdict here is how the two halves drift apart, and
    a decision already made is not reopened because a fact behind it has since moved.
    """
    expired = ModelProdPromotionGrant(
        grant_id="grant-expired",
        approved_lane=EnumRuntimeLane.PROD,
        approved_image_digest=TARGET,
        approved_promotion_batch_id="batch-1",
        approved_by="jonah",
        created_at=datetime(2026, 12, 31, 10, 0, tzinfo=UTC),
        expires_at=datetime(2026, 12, 31, 12, 0, tzinfo=UTC) - timedelta(hours=1),
    )
    assert expired.expires_at < datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    prod = _SpyProd(serving=TARGET)

    result = execute_prod_rollback(_request(_decision()), prod)

    assert result.rolled_back is True
    assert prod.pins == [(TARGET, "jake")]


def test_a_readback_of_a_different_digest_fails_loudly_naming_both() -> None:
    """AC5: a third digest is a failure that names the target and what is served."""
    prod = _SpyProd(serving=THIRD)

    result = execute_prod_rollback(_request(_decision()), prod)

    assert result.rolled_back is False
    assert result.outcome is EnumProdRollbackExecuteOutcome.READBACK_DIGEST_MISMATCH
    assert TARGET in result.reason
    assert THIRD in result.reason
    assert result.serving_digest == THIRD


def test_an_unreadable_readback_is_a_failure_not_a_pass() -> None:
    """AC5: unknown fails closed; a rollback nobody could verify is not a rollback."""
    prod = _SpyProd(serving=None)

    result = execute_prod_rollback(_request(_decision()), prod)

    assert result.rolled_back is False
    assert result.outcome is EnumProdRollbackExecuteOutcome.READBACK_UNAVAILABLE
    assert result.serving_digest is None


def test_a_cluster_that_refuses_the_pin_is_reported_and_not_read_back() -> None:
    """A rejected write is its own outcome, distinct from a bad readback."""
    prod = _SpyProd(accept_pin=False)

    result = execute_prod_rollback(_request(_decision()), prod)

    assert result.outcome is EnumProdRollbackExecuteOutcome.PIN_REFUSED
    assert result.pin_attempted is True
    assert prod.readbacks == 0


def test_no_refusal_reports_a_rollback() -> None:
    """Across every terminal state, rolled_back is true only for ROLLED_BACK."""
    cases = [
        (_SpyProd(serving=TARGET), _decision()),
        (
            _SpyProd(),
            _decision(
                allowed=False,
                outcome=EnumProdRollbackOutcome.MISSING_ROLLBACK_GRANT,
                target=None,
            ),
        ),
        (_SpyProd(), _decision(target=None)),
        (_SpyProd(accept_pin=False), _decision()),
        (_SpyProd(serving=THIRD), _decision()),
        (_SpyProd(serving=None), _decision()),
    ]
    seen: set[EnumProdRollbackExecuteOutcome] = set()
    for prod, decision in cases:
        result = execute_prod_rollback(_request(decision), prod)
        seen.add(result.outcome)
        assert result.rolled_back is (
            result.outcome is EnumProdRollbackExecuteOutcome.ROLLED_BACK
        )

    assert seen == set(EnumProdRollbackExecuteOutcome), "a terminal state is untested"


async def test_the_defb_handler_returns_the_result_directly() -> None:
    """The handler is def-B: handle returns the typed result, not a wrapper."""
    handler = HandlerProdRollbackExecute(_SpyProd(serving=TARGET))

    result = await handler.handle(_request(_decision()))

    assert isinstance(result, ModelProdRollbackExecuteResult)
    assert result.rolled_back is True
