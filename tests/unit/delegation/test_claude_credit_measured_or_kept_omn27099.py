# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a cost the reply itself measured replaces a Claude call's reservation (OMN-27099).

A cost is stated in three places: the counter's settlement, the caller's receipt and the
completed event. Every case here looks at all three, because a price that is right in one
and wrong in another is still a wrong price.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest

from omnimarket.enums.enum_cost_basis import EnumCostBasis
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers import answer_parts
from omnimarket.handlers.node_overlay_reader import NodeOverlayNotFoundError
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    ModelClaudeApiCreditsOverlay,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.claude_credit_guard import (
    ClaudeCreditGuard,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_claude_api_backend_call import (
    HandlerClaudeApiBackendCall,
)
from tests.unit.delegation.harness_support_omn26219 import (
    AcceptAllGate,
    ListCostSink,
    call_request,
)
from tests.unit.delegation.test_claude_credit_guard_omn27099 import (
    A1,
    B1,
    MODEL,
    PRICE,
    URL,
    Bench,
    document,
)

pytestmark = pytest.mark.unit

BACKEND = "example-backend"
CHAT_URL = "https://api.anthropic.com/v1/chat/completions"
#: 1000 tokens in at 2 USD and 1000 out at 10 USD a million.
MEASURED = Decimal("0.012")
GOOD_USAGE = {"input_tokens": 1000, "output_tokens": 1000}


class Events:
    """Keeps what the handler publishes."""

    def __init__(self) -> None:
        self.payloads: list[Any] = []

    def publish(self, _topic: str, payload: Any) -> None:
        self.payloads.append(payload)

    def completed(self) -> Any:
        (event,) = [p for p in self.payloads if hasattr(p, "selected_model")]
        return event


class Seen(NamedTuple):
    """The three places of one call."""

    settlement: str
    receipt_usd: Decimal | None
    event_basis: EnumCostBasis
    event_usd: Decimal


class Planted(Bench):
    """The guard's bench, answering with a planted reply."""

    reply: dict[str, Any]

    def body(self, **over: Any) -> dict[str, Any]:
        whole = {
            "model": MODEL,
            "content": [{"type": "text", "text": "answered"}],
            "stop_reason": "end_turn",
            "usage": GOOD_USAGE,
            **over,
        }
        return {name: value for name, value in whole.items() if value is not None}

    def _post(
        self, *, endpoint_url: str, extra_headers: dict[str, str], **sent: Any
    ) -> transport.ModelTransportResponse:
        if self.status != 200:
            return super()._post(endpoint_url=endpoint_url, extra_headers=extra_headers)
        with self._lock:
            self.sent.append("one post")
        return transport.ModelTransportResponse(
            status_code=200, json_body=self.reply, latency_ms=9
        )

    def handler(self) -> effect.HandlerLlmDelegationCall:
        return effect.HandlerLlmDelegationCall(
            credit_guard=ClaudeCreditGuard(credits=self.read, admission=self.admission)
        )

    async def receipt(self) -> Any:
        """The cost record of a pinned delegation, on the same reply."""
        costs = ListCostSink()
        overlay = ModelDelegationRoutingOverlay.model_validate(
            {
                "schema_version": "delegation_routing_overlay.v1",
                "claude_api": {
                    "backends": [
                        {
                            "backend_id": BACKEND,
                            "model_name": MODEL,
                            "endpoint_url": URL,
                            "tier": "frontier_api",
                            "timeout_ms": 600000,
                            "max_tokens": 16000,
                            "capabilities": ["code_generation"],
                            "keys": [{"key_ref": A1}],
                        }
                    ]
                },
            }
        )
        call = HandlerClaudeApiBackendCall(
            gate=AcceptAllGate(),
            cost_sink=costs,
            call=self.handler(),
            overlay=overlay,
            credits=self.read,
        )
        await call.handle(call_request(pinned_backend_id=BACKEND))
        return costs.records[0]

    def ask(self, **over: Any) -> tuple[Any, Events]:
        events = Events()
        fields: dict[str, Any] = {
            "request_id": "r1",
            "correlation_id": "c1",
            "causation_id": "c1",
            "model_id": MODEL,
            "endpoint_ref": URL,
            "prompt": "an invented question",
            "prompt_hash": "h",
            "task_type": "reasoning",
            "timeout_seconds": 30.0,
            "max_tokens": 16_000,
            "model_tier": "claude",
            "provider": BACKEND,
            "temperature": 1.0,
            "inference_protocol": "anthropic_messages",
            "secret_ref": A1,
            **over,
        }
        result = self.handler()(
            ModelLlmDelegationCallRequest(**fields), event_publisher=events
        )
        return result, events

    async def three_places(self, **over: Any) -> Seen:
        result, events = self.ask(**over)
        assert result.success
        (settlement,) = [status for _, status in self.held()]
        event = events.completed()
        record = await self.receipt()
        return Seen(
            settlement, record.cost_usd, event.cost_basis, event.actual_cost_usd
        )


#: The whole reservation stays, and no price is stated anywhere.
KEPT = Seen("started", None, EnumCostBasis.UNKNOWN, Decimal(0))


@pytest.fixture
def planted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Planted:
    bench = Planted(monkeypatch, tmp_path / "budget.db")
    bench.reply = bench.body()
    return bench


async def test_a_measured_answer_has_one_price_in_all_three_places(
    planted: Planted,
) -> None:
    seen = await planted.three_places()
    assert seen == Seen("settled", MEASURED, EnumCostBasis.CLOUD_API_COST, MEASURED)


@pytest.mark.parametrize("served", ["example-model-other", None, "", 7])
async def test_an_answer_from_another_or_no_named_model_keeps_the_reservation(
    planted: Planted, served: Any
) -> None:
    planted.reply = planted.body(model=served)
    assert await planted.three_places() == KEPT


@pytest.mark.parametrize(
    "usage",
    [
        {"output_tokens": 1000},
        {"input_tokens": 1000},
        {"input_tokens": None, "output_tokens": 1000},
        {"input_tokens": 0, "output_tokens": 1000},
        {},
        "no object",
    ],
)
async def test_an_answer_without_both_counts_keeps_the_reservation(
    planted: Planted, usage: Any
) -> None:
    planted.reply = planted.body(usage=usage)
    assert await planted.three_places() == KEPT


@pytest.mark.parametrize("count", ["1000", True, 1000.0, -1000, [1000]])
@pytest.mark.parametrize(
    "field",
    [
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    ],
)
async def test_a_malformed_count_is_unknown_and_not_zero(
    planted: Planted, field: str, count: Any
) -> None:
    planted.reply = planted.body(usage={**GOOD_USAGE, field: count})
    assert await planted.three_places() == KEPT


async def test_a_malformed_cache_split_is_unknown(planted: Planted) -> None:
    planted.reply = planted.body(
        usage={
            **GOOD_USAGE,
            "cache_creation_input_tokens": 10,
            "cache_creation": {"ephemeral_1h_input_tokens": "10"},
        }
    )
    assert await planted.three_places() == KEPT


@pytest.mark.parametrize(
    ("usage", "status"),
    [
        ({"cache_creation_input_tokens": 100}, "started"),
        (
            {
                "cache_creation_input_tokens": 100,
                "cache_creation": {"ephemeral_5m_input_tokens": 60},
            },
            "started",
        ),
        (
            {
                "cache_creation_input_tokens": 100,
                "cache_creation": {"ephemeral_1h_input_tokens": 100},
            },
            "settled",
        ),
    ],
)
def test_a_one_hour_cache_write_is_never_priced_as_a_five_minute_one(
    planted: Planted, usage: dict[str, Any], status: str
) -> None:
    planted.reply = planted.body(usage={**GOOD_USAGE, **usage})
    result, _ = planted.ask(
        prompt="",
        messages=[
            {"role": "user", "blocks": [{"text": "invented", "cache_ttl": "1h"}]}
        ],
    )
    assert result.success
    assert [s for _, s in planted.held()] == [status]


async def test_an_answer_at_the_dearer_us_only_price_keeps_the_reservation(
    planted: Planted,
) -> None:
    """A workspace can default to it, so the request does not show it."""
    planted.reply = planted.body(usage={**GOOD_USAGE, "inference_geo": "us"})
    assert await planted.three_places() == KEPT


def test_the_reservation_covers_the_dearer_us_only_price(planted: Planted) -> None:
    planted.status = 500
    planted.ask(max_tokens=40_000)
    (kept,) = planted.state().reservations.values()
    assert kept.maximum_usd >= Decimal("0.40") * Decimal("1.1")


@pytest.mark.parametrize(
    ("status", "left"),
    [
        (400, "released"),
        (413, "released"),
        (529, "released"),
        (408, "started"),
        (499, "started"),
        (504, "started"),
    ],
)
def test_only_a_refusal_the_provider_documents_is_free(
    planted: Planted, status: int, left: str
) -> None:
    planted.status = status
    assert not planted.ask()[0].success
    assert [s for _, s in planted.held()] == [left]


@pytest.mark.parametrize(
    "broken",
    [
        httpx.ReadTimeout("late"),
        httpx.RemoteProtocolError("the answer was cut off"),
        RuntimeError("curl LLM call failed (rc=28)"),
    ],
)
def test_a_call_cut_off_after_it_left_keeps_the_reservation(
    planted: Planted, monkeypatch: pytest.MonkeyPatch, broken: Exception
) -> None:
    def cut(**_: Any) -> None:
        raise broken

    monkeypatch.setattr(transport, "post_chat_completion", cut)
    result, events = planted.ask()
    assert not result.success
    assert events.payloads == []
    assert planted.held() == [("one", "started")]


def test_a_retry_after_an_error_is_a_reservation_of_its_own(planted: Planted) -> None:
    """The first send has an unknown cost; the second one's answer does not settle it."""
    planted.status = 500
    planted.ask()
    planted.status = 200
    planted.ask()
    assert sorted(s for _, s in planted.held()) == ["settled", "started"]


def test_an_answer_read_in_parts_is_never_posted_twice_in_one_reservation(
    planted: Planted, monkeypatch: pytest.MonkeyPatch
) -> None:
    heard: list[Any] = []

    def post(**kwargs: Any) -> transport.ModelTransportResponse:
        heard.append(answer_parts.listener.get())
        if heard[-1] is not None:
            raise answer_parts.PartsRefusedError("a server error, cost unknown")
        return planted._post(**kwargs)

    monkeypatch.setattr(transport, "post_chat_completion", post)
    token = answer_parts.listener.set(lambda _: None)
    try:
        planted.ask()
    finally:
        answer_parts.listener.reset(token)
    assert heard == [None]


def test_a_call_that_sends_several_requests_is_not_one_reservation(
    planted: Planted, tmp_path: Path
) -> None:
    result, _ = planted.ask(
        inference_protocol="openai_chat",
        endpoint_ref=CHAT_URL,
        file_tools_root=str(tmp_path),
    )
    assert result.failure_class is EnumDelegationFailureClass.PRICING_UNKNOWN
    assert planted.sent == []


def _then_gone(first: ModelClaudeApiCreditsOverlay) -> Callable[[], Any]:
    """The setting is there for the first read and gone for every later one."""
    reads = iter([first])

    def read() -> ModelClaudeApiCreditsOverlay:
        for credits in reads:
            return credits
        raise NodeOverlayNotFoundError("gone", overlay_id="claude_api_credits")

    return read


def test_a_setting_that_goes_away_before_the_send_refuses_an_ordered_call(
    planted: Planted, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(planted, "read", _then_gone(planted.read()))
    result, events = planted.ask(secret_ref=None, credential_refs=(A1, B1))
    assert not result.success
    assert planted.sent == []
    assert events.payloads == []


async def test_a_price_changed_during_the_call_is_the_admitted_one_everywhere(
    planted: Planted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend call reads the setting first, the guard later: one price counts."""
    cheap = {"input_usd_per_million": "1", "output_usd_per_million": "1"}
    reads: list[str] = []

    def read() -> ModelClaudeApiCreditsOverlay:
        reads.append("read")
        price = cheap if len(reads) == 1 else PRICE
        return ModelClaudeApiCreditsOverlay.model_validate(
            document(prices={MODEL: price})
        )

    monkeypatch.setattr(planted, "read", read)
    record = await planted.receipt()
    assert len(reads) > 1
    assert planted.state().settled_usd["one"] == MEASURED
    assert record.cost_usd == MEASURED
