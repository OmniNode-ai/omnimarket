# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a run cost, or that nobody knows it (OMN-26688 AC17).

The final event of a cloud run states cost 0 for a run whose price nobody knows, for a
really free model, and for a run whose price only the price list knows. A saving counted
against that zero is the whole comparison price. ``HandlerRunSavingsCost`` answers the
one question behind it, for the savings record and for the delegation record.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal
from functools import partial
from typing import Any, Final, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.model_catalog import (
    live_model_price,
    models_dev_price_with_read_time,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    ModelByokProviderBackend,
    load_byok_plan_catalog,
    resolve_byok_backend_by_endpoint,
    resolve_byok_backend_by_id,
)
from omnimarket.models.delegation.delegation_attempt_lineage import endpoint_host
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumDelegationBackendKind,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    CounterfactualBuilder,
    ModelDelegateSkillSavingsProjection,
    ModelDelegateSkillTerminalProjection,
    ModelTaskDelegatedSavingsSource,
)
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.models.provider_price_lists import ModelPriceTable
from omnimarket.nodes.node_model_setup_effect.container.container_provider_price_lists import (
    PROVIDER_PRICE_LISTS,
)
from omnimarket.pricing import recompute_actual_cost_and_savings

logger = logging.getLogger(__name__)

#: The source of an unknown cost.
UNPRICED: Final = "no_cost_model"
FREE_LOCAL: Final = "free_local"
METERED: Final = "metered"
#: The tier that the harness-delegate skill writes into the attempts of its terminal.
HARNESS_TIER: Final = EnumDelegationBackendKind.HARNESS.value

_PER_1M = 1_000_000
#: The orchestrator rounds a cost to ten places. The same here, so that the rest of a
#: subtraction never reads as a cost.
_PLACES = Decimal("1e-10")


class PriceOfCall(Protocol):
    """The cost of one call on a customer's key by the price list, or None."""

    def __call__(
        self,
        *,
        backend_id: str | None,
        model_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        endpoint_url: str | None = None,
    ) -> float | None: ...


class ModelRunCall(BaseModel):
    """One call that a provider answered, as the run's final event states it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stated_usd: Decimal = Decimal(0)
    measured: bool | None = None
    tier: str = ""
    backend_id: str = ""
    endpoint_url: str = ""
    host: str = ""
    model: str = ""
    tokens: tuple[int, int] | None = None


class ModelRunSavingsCostRequest(BaseModel):
    """The calls of one run, each once."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    calls: tuple[ModelRunCall, ...]


class ModelRunSavingsCost(BaseModel):
    """The cost of the run, ``None`` when it is unknown, and how it is known.

    ``source`` is empty when every amount is the one that the event stated.
    ``earlier_unstated_usd`` is what the price list knows for the calls before the last
    one and the first event did not state. ``last_on_unnamed_key`` is True when the last
    call names no backend, its tier is declared free, and its address is one of a provider
    that bills a key.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cost_usd: Decimal | None
    source: str = ""
    earlier_unstated_usd: Decimal = Decimal(0)
    last_on_unnamed_key: bool = False


class HandlerRunSavingsCost:
    """Answers what a run cost, and builds its savings row from the answer."""

    def handle(self, request: ModelRunSavingsCostRequest) -> ModelRunSavingsCost:
        """The sum of the calls. One unknown call makes the whole run unknown."""
        return _sum(request.calls, price_list_price_of_call)

    def of_first_event(
        self,
        *,
        history: Iterable[object],
        tier: str,
        route: str | None,
        backend_id: str | None,
        endpoint_url: str | None,
        model: str,
        tokens: tuple[int, int],
        total_usd: object,
        final_usd: object,
        price_of_call: PriceOfCall | None = None,
    ) -> ModelRunSavingsCost:
        """The run of a ``delegation-completed`` event. ``final_usd`` is what its last
        call cost; an older event states only the total."""
        earlier = _earlier_calls(history)
        stated = _amount(final_usd)
        last = ModelRunCall(
            stated_usd=_rest(total_usd, earlier) if stated is None else stated,
            tier=tier,
            backend_id=route if route == OWN_MACHINE_ROUTE else backend_id or "",
            endpoint_url=endpoint_url or "",
            host=endpoint_host(endpoint_url or "") or "",
            model=model,
            tokens=tokens,
        )
        price = price_of_call or price_list_price_of_call
        run = _sum((*earlier, last), price)
        known = _sum(earlier, price).cost_usd
        if run.cost_usd is None or known is None:
            return run
        stated_before = sum((call.stated_usd for call in earlier), Decimal(0))
        return run.model_copy(
            update={
                "earlier_unstated_usd": (known - stated_before).quantize(_PLACES),
                "last_on_unnamed_key": bool(_providers_of_unnamed_key(last)),
            }
        )

    def of_second_event(
        self,
        event: ModelDelegateSkillTerminalProjection,
        *,
        price_of_call: PriceOfCall | None = None,
    ) -> ModelRunSavingsCost:
        """The run of a ``delegate-skill-completed`` event.

        When its attempts name no accepted call, a cost of 0 for the last one is unknown.
        An event of the old form, without attempts, keeps the cost that it states.
        """
        earlier = _earlier_calls(one.model_dump(mode="json") for one in event.attempts)
        deciding = next((one for one in event.attempts if _is_accepted(one)), None)
        measured = event.metrics.cost_measured
        if deciding is not None and deciding.usage_source is not None:
            measured = deciding.usage_source.value == "measured"
        elif event.attempts and deciding is None and measured is None:
            measured = False
        last = ModelRunCall(
            stated_usd=_rest(event.metrics.cost_usd, earlier),
            measured=measured,
            tier=deciding.tier if deciding else "",
            backend_id=deciding.backend_id if deciding else "",
            host=(deciding.host if deciding else None) or "",
            model=(deciding.model_id if deciding else "") or event.model_name or "",
            tokens=(event.metrics.input_tokens, event.metrics.output_tokens),
        )
        return _sum((*earlier, last), price_of_call or price_list_price_of_call)

    def row_of_first_event(
        self,
        payload: Mapping[str, object],
        *,
        counterfactual_builder: CounterfactualBuilder,
        baseline_model: str,
        price_of_call: PriceOfCall | None = None,
    ) -> ModelDelegateSkillSavingsProjection | None:
        """The savings row of a ``delegation-completed`` event, or None."""
        source = ModelTaskDelegatedSavingsSource.from_canonical_payload(
            payload, counterfactual_builder=counterfactual_builder
        )
        if source.premium_counterfactual is None:
            return None
        history = payload.get("escalation_history")
        run = self.of_first_event(
            history=history if isinstance(history, list | tuple) else (),
            tier=str(payload.get("cost_tier_name") or ""),
            route=str(payload.get("route") or ""),
            backend_id=str(payload.get("backend_id") or ""),
            endpoint_url=str(payload.get("endpoint_url") or ""),
            model=source.model_name,
            tokens=(
                _count(payload.get("prompt_tokens")),
                _count(payload.get("completion_tokens")),
            ),
            total_usd=source.cost_usd,
            final_usd=payload.get("final_attempt_cost"),
            price_of_call=price_of_call,
        )
        if run.cost_usd is None:
            return None
        return ModelDelegateSkillSavingsProjection.from_task_delegated_event(
            source.model_copy(update={"cost_usd": run.cost_usd}),
            baseline_model=baseline_model,
        )

    def row_of_second_event(
        self,
        event: ModelDelegateSkillTerminalProjection,
        *,
        baseline_model: str,
        harness_row: Callable[
            [ModelDelegateSkillTerminalProjection],
            ModelDelegateSkillSavingsProjection | None,
        ],
        price_of_call: PriceOfCall | None = None,
    ) -> ModelDelegateSkillSavingsProjection | None:
        """The savings row of a ``delegate-skill-completed`` event, or None.

        ``harness_row`` builds the row of an event that states no saving (OMN-21208).
        """
        row = ModelDelegateSkillSavingsProjection.from_terminal_event(
            event, baseline_model=baseline_model
        ) or harness_row(event)
        if row is None:
            return None
        cost = self.of_second_event(event, price_of_call=price_of_call).cost_usd
        if cost is None or cost >= row.cloud_cost_usd:
            return None
        if cost == row.local_cost_usd:
            return row
        return row.model_copy(
            update={"local_cost_usd": cost, "savings_usd": row.cloud_cost_usd - cost}
        )

    async def first_row_at_table(
        self,
        payload: Mapping[str, object],
        db_for: Callable[..., Any],
        *,
        counterfactual_builder: CounterfactualBuilder,
        baseline_model: str,
    ) -> ModelDelegateSkillSavingsProjection | None:
        """``row_of_first_event`` with the cloud's price table before every other price
        (OMN-26688 AC20)."""
        return await _at_table_prices(
            partial(
                self.row_of_first_event,
                payload,
                counterfactual_builder=counterfactual_builder,
                baseline_model=baseline_model,
            ),
            db_for,
        )

    async def second_row_at_table(
        self,
        event: ModelDelegateSkillTerminalProjection,
        db_for: Callable[..., Any],
        *,
        baseline_model: str,
        harness_row: Callable[
            [ModelDelegateSkillTerminalProjection],
            ModelDelegateSkillSavingsProjection | None,
        ],
    ) -> ModelDelegateSkillSavingsProjection | None:
        """``row_of_second_event`` in the same way."""
        return await _at_table_prices(
            partial(
                self.row_of_second_event,
                event,
                baseline_model=baseline_model,
                harness_row=harness_row,
            ),
            db_for,
        )


async def _at_table_prices(
    row_of_event: Callable[..., ModelDelegateSkillSavingsProjection | None],
    db_for: Callable[..., Any],
) -> ModelDelegateSkillSavingsProjection | None:
    table = await PROVIDER_PRICE_LISTS.prices_in_table(
        lambda price_of_call: row_of_event(price_of_call=price_of_call),
        db_for("provider_price_lists", operation="read"),
    )
    return row_of_event(price_of_call=partial(price_list_price_of_call, table=table))


def _sum(
    calls: Iterable[ModelRunCall], price_of_call: PriceOfCall
) -> ModelRunSavingsCost:
    answers = [_cost_of(call, price_of_call) for call in calls]
    total = Decimal(0)
    for cost, _ in answers:
        if cost is None:
            return ModelRunSavingsCost(cost_usd=None, source=UNPRICED)
        total += cost
    sources = sorted({source for _, source in answers if source})
    source = METERED if METERED in sources else "".join(sources[:1])
    return ModelRunSavingsCost(cost_usd=total.quantize(_PLACES), source=source)


def _is_accepted(attempt: ModelDelegateSkillAttemptRecord) -> bool:
    return attempt.quality_gate_passed or attempt.acceptance_decision == "accept"


def _earlier_calls(history: Iterable[object]) -> tuple[ModelRunCall, ...]:
    """The calls before the last one that may have cost something. The accepted call stands
    in the history a second time, at no cost on purpose, and is left out.

    A refused or empty answer names no status and no end word, but it has tokens or a cost.
    The second event has no tokens for its attempts. A call that it does not explain is kept
    without them, so that only a free tier or a free model makes it cost nothing.
    """
    calls: list[ModelRunCall] = []
    for entry in history:
        if not isinstance(entry, Mapping):
            continue
        if (
            entry.get("acceptance_decision") == "accept"
            or entry.get("quality_gate_passed") is True
        ):
            continue
        status = entry.get("http_status")
        cost = _amount(entry.get("cost_usd")) or Decimal(0)
        tier = str(entry.get("tier_name") or entry.get("tier") or "")
        source = entry.get("usage_source")
        measured = None if source is None else str(source) == "measured"
        answered = (
            (isinstance(status, int) and 200 <= status < 300)
            or entry.get("finish_reason")
            or cost > 0
            or _count(entry.get("prompt_tokens"))
            or _count(entry.get("completion_tokens"))
        )
        if not answered:
            if "prompt_tokens" in entry or isinstance(status, int) or measured:
                # No tokens, an error status, or a measured 0: it cost nothing.
                continue
            measured = None if tier else False
        calls.append(
            ModelRunCall(
                stated_usd=cost,
                measured=measured,
                tier=tier,
                backend_id=str(
                    entry.get("backend_ref") or entry.get("backend_id") or ""
                ),
                host=str(entry.get("host") or ""),
                model=str(entry.get("model_used") or entry.get("model_id") or ""),
                tokens=(
                    (
                        _count(entry.get("prompt_tokens")),
                        _count(entry.get("completion_tokens")),
                    )
                    if "prompt_tokens" in entry
                    else None
                ),
            )
        )
    return tuple(calls)


def _cost_of(
    call: ModelRunCall, price_of_call: PriceOfCall
) -> tuple[Decimal | None, str]:
    """One call's cost, None when nobody knows it, and what it is known by. The first
    rule that matches wins."""
    if call.stated_usd > 0:
        return call.stated_usd, ""
    if call.tier == HARNESS_TIER:
        # A harness run states its own 0, and its saving counts (OMN-21208).
        return Decimal(0), ""
    if call.measured is not None:
        return (Decimal(0) if call.measured else None), ""
    if call.backend_id == OWN_MACHINE_ROUTE:
        # The customer's own machine costs nothing at a provider.
        return Decimal(0), FREE_LOCAL
    if not call.tier:
        return Decimal(0), ""
    if (
        call.tier == TENANT_OVERLAY_TIER_NAME
        or resolve_byok_backend_by_id(call.backend_id) is not None
    ):
        # The provider bills the customer's key, whatever the tier is declared to cost.
        return _price_list_cost(call, price_of_call), METERED
    if providers := _providers_of_unnamed_key(call):
        # A free tier does not say that the provider is free.
        costs = {
            _price_list_cost(
                call.model_copy(
                    update={"backend_id": "", "endpoint_url": provider.endpoint_url}
                ),
                price_of_call,
            )
            for provider in providers
        }
        cost = costs.pop() if len(costs) == 1 else None
        return cost, FREE_LOCAL if cost == 0 else METERED
    prompt, completion = call.tokens or (0, 0)
    house = recompute_actual_cost_and_savings(
        tier_name=call.tier,
        prompt_tokens=prompt,
        completion_tokens=completion,
        premium_counterfactual=None,
    )
    source = house.cost_measurement_source
    if source == UNPRICED or (source == METERED and not prompt + completion):
        return None, source
    return Decimal(str(house.cash_cost_usd)), source


def _providers_of_unnamed_key(
    call: ModelRunCall,
) -> tuple[ModelByokProviderBackend, ...]:
    """Who can have billed a call that names no backend, in a tier that is declared free.

    An attempt has no address, only the host. More than one provider can stand there.
    """
    if not call.tier or _names_a_backend(call.backend_id):
        return ()
    tier = recompute_actual_cost_and_savings(
        tier_name=call.tier,
        prompt_tokens=0,
        completion_tokens=0,
        premium_counterfactual=None,
    )
    if tier.cost_measurement_source != FREE_LOCAL:
        return ()
    exact = resolve_byok_backend_by_endpoint(call.endpoint_url)
    if exact is not None:
        return (exact,)
    return tuple(
        row
        for row in load_byok_plan_catalog().values()
        if call.host
        and row.customer_routable
        and endpoint_host(row.endpoint_url) == call.host
    )


def _names_a_backend(backend_id: str) -> bool:
    """An older sender writes the id of the routing decision, a UUID, instead."""
    try:
        UUID(backend_id)
    except ValueError:
        return bool(backend_id)
    return False


def _price_list_cost(call: ModelRunCall, price_of_call: PriceOfCall) -> Decimal | None:
    """The cost of a call on a customer's key. Without tokens only a price of 0 is known."""

    def priced(prompt: int, completion: int) -> Decimal | None:
        cost = price_of_call(
            backend_id=call.backend_id or None,
            endpoint_url=call.endpoint_url or None,
            model_name=call.model,
            prompt_tokens=prompt,
            completion_tokens=completion,
        )
        return None if cost is None else Decimal(str(cost))

    if call.tokens is not None and any(call.tokens):
        return priced(*call.tokens)
    return None if priced(_PER_1M, _PER_1M) else priced(0, 0)


def price_list_price_of_call(
    *,
    backend_id: str | None,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    endpoint_url: str | None = None,
    table: ModelPriceTable | None = None,
) -> float | None:
    """The cloud's price table, the provider's own kept list, then the fixed price, as the
    delegation record asks. One INFO line names the source and the time of its list."""
    backend = (
        resolve_byok_backend_by_id(backend_id)
        if backend_id
        else resolve_byok_backend_by_endpoint(endpoint_url)
        if endpoint_url
        else None
    )
    if backend is None:
        return None
    found = live_model_price(
        backend.backend_id,
        backend.endpoint_url,
        model_name,
        models_dev_price=models_dev_price_with_read_time,
        table=table,
    )
    if found is None:
        return None
    (price_in, price_out), price_source, price_read_at = found
    logger.info(
        "Saving priced: backend_id=%s model=%s price_source=%s price_read_at=%s",
        backend.backend_id,
        model_name,
        price_source,
        price_read_at,
    )
    return float((prompt_tokens * price_in + completion_tokens * price_out) / _PER_1M)


def _rest(total_usd: object, earlier: tuple[ModelRunCall, ...]) -> Decimal:
    """What the last call cost: the total without the earlier calls, never below 0."""
    spent = sum((call.stated_usd for call in earlier), Decimal(0))
    rest = ((_amount(total_usd) or Decimal(0)) - spent).quantize(_PLACES)
    return max(rest, Decimal(0))


def _amount(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    amount = Decimal(str(value))
    return amount if amount.is_finite() and amount >= 0 else None


def _count(value: object) -> int:
    return value if isinstance(value, int) and value > 0 else 0


__all__ = [
    "HandlerRunSavingsCost",
    "ModelRunCall",
    "ModelRunSavingsCost",
    "ModelRunSavingsCostRequest",
    "price_list_price_of_call",
]
