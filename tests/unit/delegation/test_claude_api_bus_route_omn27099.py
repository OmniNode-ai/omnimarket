# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deployed runtime reaches a declared Claude API backend by pin and by class of work (OMN-27099)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.enums.enum_delegation_traffic_class import (
    EnumDelegationTrafficClass,
)

from omnimarket.enums.enum_cost_basis import EnumCostBasis
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    ModelClaudeApiCreditsOverlay,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_pin_dispatch import (
    HarnessPinDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_claude_api_backend_call import (
    HandlerClaudeApiBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    HandlerHarnessDelegation,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from tests.unit.delegation.harness_support_omn26219 import AcceptAllGate, ListCostSink
from tests.unit.delegation.test_harness_execute_producer_omn26220 import LoopbackBus
from tests.unit.delegation.test_harness_pin_on_injected_port_omn19998 import (
    InjectedBusPort,
)

pytestmark = pytest.mark.unit

BACKEND = "example-backend"
WITHHELD = "an-invented-private-name"
OVERLAY = ModelDelegationRoutingOverlay.model_validate(
    {
        "schema_version": "delegation_routing_overlay.v1",
        "claude_api": {
            "backends": [
                {
                    "backend_id": BACKEND,
                    "model_name": "example-model",
                    "endpoint_url": "https://api.anthropic.com/v1/messages",
                    "tier": "frontier_api",
                    "timeout_ms": 600000,
                    "max_tokens": 16000,
                    "capabilities": ["code_generation"],
                    "keys": [{"key_ref": "llm.anthropic.api_key_9"}],
                }
            ]
        },
    }
)
CREDITS = ModelClaudeApiCreditsOverlay.model_validate(
    {
        "month_days": 30,
        "counter": {"connect_timeout_seconds": 1, "lock_timeout_ms": 1000},
        "accounts": {
            "one": {
                "monthly_usd": "30",
                "reserve_usd": "0",
                "cycle_anchor_at": "2026-01-01T00:00:00Z",
                "keys": [
                    {"key_ref": "llm.anthropic.api_key_1", "workspace_id": "wrkspc_1"}
                ],
            }
        },
        "prices": {
            "example-model": {
                "input_usd_per_million": "2",
                "output_usd_per_million": "10",
            }
        },
        "routes": {"code_review": BACKEND},
        "never_send": [WITHHELD],
    }
)


class Caller:
    """Stands in for the one model caller, whose own guard has its own tests."""

    def __init__(self, failure: str = "") -> None:
        self.failure = failure
        self.requests: list[ModelLlmDelegationCallRequest] = []

    def call_endpoint(
        self, request: ModelLlmDelegationCallRequest, endpoint_url: str
    ) -> ModelLlmDelegationCallResult:
        self.requests.append(request)
        if self.failure:
            return ModelLlmDelegationCallResult(
                request_id=request.request_id,
                success=False,
                endpoint_healthy=True,
                failure_class=EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED,
                error_message=self.failure,
            )
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            endpoint_healthy=True,
            content="the claude answer",
            tokens_in=1000,
            tokens_out=100,
            actual_cost_usd=Decimal("0.003"),
            cost_basis=EnumCostBasis.CLOUD_API_COST,
            served_model_id="example-model",
            http_status=200,
        )


class Bench:
    def __init__(self, caller: Caller | None = None, credits: Any = CREDITS) -> None:
        self.caller = caller or Caller()
        self.costs = ListCostSink()

        def read() -> ModelClaudeApiCreditsOverlay:
            if isinstance(credits, Exception):
                raise credits
            assert isinstance(credits, ModelClaudeApiCreditsOverlay)
            return credits

        call = HandlerClaudeApiBackendCall(
            gate=AcceptAllGate(),
            cost_sink=self.costs,
            call=self.caller,
            overlay=OVERLAY,
            credits=read,
        )
        handler = HandlerHarnessDelegation(claude_api=lambda **_: call)
        bus = LoopbackBus(handler.handle)
        self.inner = InjectedBusPort(bus)
        self.port = HarnessPinDispatchPort(
            inner=self.inner, event_bus=bus, harness_overlay=OVERLAY, credits=read
        )

    async def ask(self, task_type: str, **over: Any) -> dict[str, object]:
        fields: dict[str, Any] = {
            "prompt": "Review this invented change.",
            "task_type": task_type,
            "correlation_id": uuid4(),
            "wait": True,
            "execution_timeout_seconds": 30,
            "tenant_id": str(HOUSE_TENANT_UUID),
            "backend_id": None,
            "attribution": {"caller_lane": "an-invented-lane"},
            **over,
        }
        answer: dict[str, object] = await self.port.dispatch(**fields)
        return answer


async def test_a_pin_runs_on_the_accounts_keys_and_leaves_its_cost() -> None:
    bench = Bench()
    answer = await bench.ask("code_generation", backend_id=BACKEND)
    assert answer["content"] == "the claude answer"
    assert answer["provider"] == BACKEND
    assert bench.inner.calls == []
    sent = bench.caller.requests[0]
    assert sent.credential_refs == ("llm.anthropic.api_key_1",)
    assert sent.credential_workspace_ids == {"llm.anthropic.api_key_1": "wrkspc_1"}
    assert sent.inference_protocol == "anthropic_messages"
    assert bench.costs.records[0].cost_usd == Decimal("0.003")
    assert bench.costs.records[0].caller_lane == "an-invented-lane"


async def test_a_routed_class_is_answered_by_claude_first() -> None:
    bench = Bench()
    answer = await bench.ask("code_review")
    assert answer["content"] == "the claude answer"
    assert bench.inner.calls == []


async def test_when_every_account_is_full_the_ordinary_route_answers() -> None:
    limit = "claude_credit_limit: account one has 1.00 USD spent or reserved this day"
    bench = Bench(Caller(f"credentials_exhausted: slot 1 refused; {limit}"))
    routed = await bench.ask("code_review")
    assert routed["content"] == "generic path"
    assert bench.costs.records == []
    pinned = await bench.ask("code_generation", backend_id=BACKEND)
    assert pinned["status"] == "failed"
    assert limit in str(pinned["error_message"])


@pytest.mark.parametrize(
    "over",
    [
        {"task_type": "documentation"},
        {"tenant_id": None},
        {"tenant_id": "11111111-1111-4111-8111-111111111111"},
        {"wait": False},
        {"prompt": f"Review {WITHHELD.upper()} please."},
    ],
)
async def test_other_work_keeps_its_ordinary_route(over: dict[str, Any]) -> None:
    bench = Bench()
    answer = await bench.ask(**{"task_type": "code_review", **over})
    assert answer["content"] == "generic path"
    assert bench.caller.requests == []


async def test_a_check_of_the_ordinary_route_and_a_shaped_request_stay_on_it() -> None:
    from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_claude_backend_first import (
        claude_backend_first,
    )

    request = {
        "prompt": "p",
        "task_type": "code_review",
        "wait": True,
        "tenant_id": str(HOUSE_TENANT_UUID),
    }
    synthetic = SimpleNamespace(traffic_class=EnumDelegationTrafficClass.SYNTHETIC)
    assert claude_backend_first(request, OVERLAY, lambda: CREDITS) == BACKEND
    for extra in ({"provenance": synthetic}, {"system_prompt": "Answer in JSON."}):
        assert (
            claude_backend_first({**request, **extra}, OVERLAY, lambda: CREDITS) is None
        )


async def test_an_unreadable_setting_stops_claude_and_nothing_else() -> None:
    bench = Bench(credits=NodeOverlayError("no answer"))
    assert (await bench.ask("code_review"))["content"] == "generic path"
    pinned = await bench.ask("code_generation", backend_id=BACKEND)
    assert pinned["status"] == "failed"
    assert bench.caller.requests == []


async def test_a_withheld_prompt_is_refused_on_a_pin_too() -> None:
    bench = Bench()
    pinned = await bench.ask(
        "code_generation", backend_id=BACKEND, prompt=f"Explain {WITHHELD}."
    )
    assert pinned["status"] == "failed"
    assert bench.caller.requests == []
