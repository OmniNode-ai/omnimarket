# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation the gateway delivered names its authenticated principal as the caller lane (OMN-23331).

The first real defect scan of the dev lane read 1389 of 2797 ``delegation_events`` rows with no ``caller_lane``. About 600 of
them are the delegation check probe's liveness runs (prompt "Reply with exactly the word: alive. Automated C14 delegation
check.", task class ``document``, no session, no ticket). They arrive over the workflow gateway, whose delegate-skill payload
schema allows exactly ``prompt``, ``task_type``, ``source`` and ``max_tokens`` and forwards only those keys, so a gateway caller
cannot name a lane in ``metadata`` and the terminal had none to fold into the row. The gateway stamps the verified principal on
the envelope (``source_tenant_principal_id``); the handler now takes the lane from there when the request names none.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.core.model_envelope_metadata import ModelEnvelopeMetadata
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.models.delegation.delegation_caller_lane import caller_lane_refusal
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    ProtocolDelegationDispatchPort,
)

pytestmark = pytest.mark.unit

PRINCIPAL = "8f0c1a52-6d1e-4f7e-9d0b-2a5b7c3e9f10"
RECORDED_PROMPT = "Reply with exactly the word: alive. Automated C14 delegation check."


class _RaisingDispatchPort:
    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        raise RuntimeError("provider unreachable")


def _handler() -> HandlerDelegateSkill:
    return HandlerDelegateSkill(
        dispatch_port=cast(ProtocolDelegationDispatchPort, _RaisingDispatchPort())
    )


def _gateway_request(correlation_id: UUID) -> ModelDelegateSkillRequest:
    """The recorded unattributed run as the gateway forwards it: four payload keys and the correlation."""
    return ModelDelegateSkillRequest.model_validate(
        {
            "prompt": RECORDED_PROMPT,
            "task_type": "document",
            "source": "external-client",
            "max_tokens": 512,
            "correlation_id": str(correlation_id),
        }
    )


def _delivery(correlation_id: UUID, tags: dict[str, str]) -> ModelEventEnvelope[object]:
    return ModelEventEnvelope[object](
        payload={},
        correlation_id=correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
        source_tool="omn23331-test",
        metadata=ModelEnvelopeMetadata(tags=tags),
    )


async def test_gateway_delivered_run_carries_the_principal_as_its_lane() -> None:
    correlation_id = uuid4()
    delivery = _delivery(correlation_id, {"source_tenant_principal_id": PRINCIPAL})
    with bind_dispatch_envelope(delivery):
        terminal = await _handler().handle(_gateway_request(correlation_id))
    lane = terminal.caller_lane
    assert lane is not None
    assert PRINCIPAL in lane
    assert caller_lane_refusal(lane) is None


async def test_a_lane_the_request_names_wins_over_the_principal() -> None:
    correlation_id = uuid4()
    request = _gateway_request(correlation_id).model_copy(
        update={"metadata": {"caller_lane": "q-own-lane"}}
    )
    delivery = _delivery(correlation_id, {"source_tenant_principal_id": PRINCIPAL})
    with bind_dispatch_envelope(delivery):
        terminal = await _handler().handle(request)
    assert terminal.caller_lane == "q-own-lane"


async def test_no_delivery_and_no_principal_leave_the_lane_absent() -> None:
    correlation_id = uuid4()
    request = _gateway_request(correlation_id)
    assert (await _handler().handle(request)).caller_lane is None
    with bind_dispatch_envelope(_delivery(correlation_id, {})):
        assert (await _handler().handle(request)).caller_lane is None


async def test_a_principal_that_is_not_a_lane_token_is_not_guessed_into_one() -> None:
    correlation_id = uuid4()
    delivery = _delivery(
        correlation_id, {"source_tenant_principal_id": "has space|pipe"}
    )
    with bind_dispatch_envelope(delivery):
        terminal = await _handler().handle(_gateway_request(correlation_id))
    assert terminal.caller_lane is None
