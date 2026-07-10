# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Golden-chain test for node_user_correction_observer_effect (OMN-12846).

Drives the observer handler end-to-end: a typed ``ModelUserCorrectionEvent``
payload in -> the same typed fact out, republished on the contract-declared
topic. The handler accepts a single typed payload and returns a single typed
result (no envelope in, no wrapper out); the runtime resolves and publishes
on the contract-declared ``event_bus.publish_topics`` topic generically.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_core.enums.enum_correction_failure_axis import EnumCorrectionFailureAxis
from omnibase_core.enums.enum_user_correction_category import EnumUserCorrectionCategory

from omnimarket.intelligence.events import ModelUserCorrectionEvent
from omnimarket.nodes.node_user_correction_observer_effect.handler_user_correction_observer import (
    HandlerUserCorrectionObserver,
)

_VALID_HASH = "sha256:" + "c" * 64
_VALID_FACTOR_HASH = "sha256:" + "d" * 64

_CONTRACT_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_user_correction_observer_effect"
    / "contract.yaml"
)


def _make_correction(
    *,
    failure_axis: EnumCorrectionFailureAxis = (
        EnumCorrectionFailureAxis.MISUNDERSTANDING
    ),
    correlation_id: object | None = None,
) -> ModelUserCorrectionEvent:
    return ModelUserCorrectionEvent(
        session_id="sess-golden",
        correlation_id=correlation_id or uuid4(),
        category=EnumUserCorrectionCategory.CONSTRAINT_VIOLATION,
        failure_axis=failure_axis,
        context_pack_hash=_VALID_HASH,
        factor_subset_hash=_VALID_FACTOR_HASH,
        emitted_at=datetime.now(UTC),
    )


@pytest.mark.unit
async def test_golden_chain_republishes_correction_on_contract_topic() -> None:
    """A correction payload yields the same typed fact, ready for contract-topic publish."""
    correlation_id = uuid4()
    correction = _make_correction(correlation_id=correlation_id)

    handler = HandlerUserCorrectionObserver()
    fact = await handler.handle(correction)

    assert isinstance(fact, ModelUserCorrectionEvent)
    assert fact.correlation_id == correlation_id
    assert fact.category is EnumUserCorrectionCategory.CONSTRAINT_VIOLATION
    assert fact.failure_axis is EnumCorrectionFailureAxis.MISUNDERSTANDING
    assert fact.counts_toward_context_failure is True

    # The handler resolves the publish topic from contract-sourced config —
    # confirms the contract remains the source of truth for the topic literal.
    contract = yaml.safe_load(_CONTRACT_PATH.read_text())
    expected_topic = contract["event_bus"]["publish_topics"][0]
    assert handler.publish_topic == expected_topic


@pytest.mark.unit
async def test_golden_chain_new_information_axis_excluded_from_context_failure() -> (
    None
):
    """A NEW_INFORMATION-axis correction round-trips with the failure flag cleared."""
    correction = _make_correction(
        failure_axis=EnumCorrectionFailureAxis.NEW_INFORMATION
    )

    handler = HandlerUserCorrectionObserver()
    fact = await handler.handle(correction)

    assert isinstance(fact, ModelUserCorrectionEvent)
    assert fact.failure_axis is EnumCorrectionFailureAxis.NEW_INFORMATION
    assert fact.counts_toward_context_failure is False
