# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A tenant read the dev runtime answers late is sent again once its responders are back (OMN-24874).

On h053 on 2026-12-09 every R8 and R9 tenant read was answered, but 18 of 44 savings reads took longer than 8 s and the
failed runs were the ones the runtime answered after the 60 s bound (60.6 s, 74 s, and 2867 s while its consumer was away).
The read changes nothing, so one that timed out is repeated after the responders report back.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest

from omnimarket.models.model_delegation_scenario_settings import (
    ModelScenarioTenantReadOverlay,
)
from omnimarket.models.model_tenant_read_bus import (
    EnumTenantReadKind,
    ModelTenantReadCommand,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.scm.model_scm_command import ModelScmBusReceipt
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers import (
    adapter_r8_bus_request,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.adapter_r8_bus_request import (
    READ_RETRIES,
    build_bus_request,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    CONTRACT_PATH,
    load_lane_settings,
)

pytestmark = pytest.mark.unit

TENANT = UUID("11111111-1111-1111-1111-111111111111")
OVERLAY = ModelScenarioTenantReadOverlay(
    bus="inmemory", bus_lane="dev", probe_tenant_id=TENANT, timeout_seconds=5.0
)


class _LateCaller:
    """A caller that times out for its first ``late`` calls, then answers; it records every correlation id it was given."""

    late = 1
    seen: list[UUID] = []

    def __init__(self, bus: object) -> None:
        self._bus = bus

    async def call_topics(
        self, *, topics: object, request: object, correlation_id: UUID, timeout_s: float
    ) -> ModelScmTerminal:
        type(self).seen.append(correlation_id)
        if len(type(self).seen) <= type(self).late:
            raise TimeoutError()
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=correlation_id,
                command_topic="c",
                command_envelope_id=uuid4(),
                terminal_topic="t",
            ),
            failed=False,
            payload={"body": {"total": 1}},
        )


@asynccontextmanager
async def _fake_open_bus(bus_opts: dict[str, object]) -> AsyncIterator[object]:
    yield object()


def _request(
    monkeypatch: pytest.MonkeyPatch, late: int, present: list[bool]
) -> tuple[object, list[float]]:
    _LateCaller.late = late
    _LateCaller.seen = []
    monkeypatch.setattr(adapter_r8_bus_request, "_open_bus", _fake_open_bus)
    monkeypatch.setattr(adapter_r8_bus_request, "ScmBusCaller", _LateCaller)
    settings = load_lane_settings(CONTRACT_PATH)
    assert settings.bus is not None
    slept: list[float] = []
    answers = iter(present)
    request = build_bus_request(
        OVERLAY,
        savings_node=settings.bus.savings_node,
        delegations_node=settings.bus.delegations_node,
        workspace_env="WS",
        environment={},
        responders_present=lambda: next(answers, True),
        sleep=slept.append,
    )
    command = ModelTenantReadCommand(
        correlation_id=uuid4(), kind=EnumTenantReadKind.SAVINGS, tenant_id=TENANT
    )
    return request(command, 1.0), slept


def test_a_read_answered_late_is_sent_again_under_a_new_correlation_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer, _ = _request(monkeypatch, late=1, present=[True])
    assert answer.completed  # type: ignore[attr-defined]
    assert answer.body == {"total": 1}  # type: ignore[attr-defined]
    assert len(set(_LateCaller.seen)) == 2


def test_the_repeat_waits_for_the_responders_to_be_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer, slept = _request(monkeypatch, late=1, present=[False, False, True])
    assert answer.completed  # type: ignore[attr-defined]
    assert len(slept) == 2


def test_a_responder_that_never_answers_still_ends_in_a_named_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The negative control: the retries are bounded and the final reason is the timeout's."""
    answer, _ = _request(monkeypatch, late=99, present=[])
    assert not answer.completed  # type: ignore[attr-defined]
    assert "no tenant read terminal: TimeoutError" in answer.reason  # type: ignore[attr-defined]
    assert len(_LateCaller.seen) == 1 + READ_RETRIES
