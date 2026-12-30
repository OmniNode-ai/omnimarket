# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the recorded cost of a local run came from, worked out from its calls (OMN-26688 AC3).

A stored cost counts as spend only when something names its price source. The local store
keeps that name and the time the price was read, in two columns the shared store does not
have. A source is named only for the whole cost: a run with one paid call that nobody could
price stays unknown, so a part of its cost is never shown as all of it.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from decimal import Decimal
from typing import Final

from omnibase_core.enums.enum_tier_cost_type import EnumTierCostType
from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_cost_source import EnumCostSource
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.pricing import resolve_tier_cost

logger = logging.getLogger(__name__)

#: The charge the provider stated in its answer, which replaces the calculated cost.
_PROVIDER_REPORTED: Final = "provider_reported"
#: What a call names when the declared price of a test arm priced it: nobody's price list.
_TEST_ARM: Final = "delegation_routing_overlay"
_JOIN: Final = " + "


class ModelCallPrice(BaseModel):
    """What one call cost and who priced it, read off the call's own result."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    actual_cost_usd: Decimal
    cost_source: EnumCostSource
    price_source: str | None
    price_read_at: str | None
    tokens_in: int
    tokens_out: int


class ModelRunCall(BaseModel):
    """One call of the run: the route it took and its price."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    model_id: str
    #: The saved key's route, the model itself for a house route, None when unknown.
    backend: str | None
    tier: str
    result: ModelCallPrice

    def on_saved_key(self) -> bool:
        return self.backend is not None and self.backend != self.model_id

    def needs_no_source(self) -> bool:
        """It used nothing, or it cost nothing on a house route declared free or local.

        A saved key can run in a tier that is declared free for the house. A 0 there is a
        call with no known price, so it is not excused.
        """
        price = self.result
        if price.actual_cost_usd != 0:
            return False
        if price.tokens_in == 0 and price.tokens_out == 0:
            return True
        tier = resolve_tier_cost(self.tier)
        return (
            self.backend == self.model_id
            and tier is not None
            and tier.cost_type is EnumTierCostType.FREE_LOCAL
        )

    def source(self) -> tuple[str, str | None] | None:
        """The price source and when it was read, or None when none that counts priced it.

        A reported charge has no read time: the call's own is that of the price it replaced.
        """
        if not self.on_saved_key():
            return None
        if self.result.cost_source is EnumCostSource.REPORTED:
            return _PROVIDER_REPORTED, None
        named = self.result.price_source
        if not named or named == _TEST_ARM:
            return None
        return named, self.result.price_read_at


class ModelRunPriceSourceRequest(BaseModel):
    """A run that the in-process dispatch is about to store, and the calls it made."""

    model_config = ConfigDict(frozen=True)

    calls: tuple[ModelRunCall, ...]
    terminal: ModelDelegateSkillTerminalProjection


class ModelRunPriceSource(BaseModel):
    """The two columns of the local store. Both empty: nothing names the whole cost."""

    model_config = ConfigDict(frozen=True)

    price_source: str | None = None
    price_read_at: str | None = None


class HandlerRunPriceSource:
    """Names one source for the run's whole cost, or none."""

    def columns(
        self, calls: Sequence[object], terminal: ModelDelegateSkillTerminalProjection
    ) -> dict[str, object]:
        """The two columns for the dispatch's own calls, as the projection writes them.

        The provider has answered and is paid by now, so an error here costs the source and
        never the record of the run.
        """
        try:
            request = ModelRunPriceSourceRequest.model_validate(
                {"calls": calls, "terminal": terminal}
            )
            return self.handle(request).model_dump()
        except Exception:
            logger.warning(
                "could not tell where the cost of run %s came from; it is stored "
                "without a price source",
                terminal.correlation_id,
                exc_info=True,
            )
            return ModelRunPriceSource().model_dump()

    def handle(self, request: ModelRunPriceSourceRequest) -> ModelRunPriceSource:
        run = request.terminal
        # A split task keeps the cost of its parts and not where each price came from,
        # so its calls are not all known here.
        split = any(attempt.split_id is not None for attempt in run.attempts)
        paid = [call for call in request.calls if not call.needs_no_source()]
        found = [call.source() for call in paid]
        named = [source for source in found if source is not None]
        # The terminal states a float, so the calls' exact sum is compared as one.
        cost = float(sum(call.result.actual_cost_usd for call in paid))
        whole = cost > 0 and cost == float(run.metrics.cost_usd)
        if split or not whole or len(named) != len(found):
            return ModelRunPriceSource()
        names = dict.fromkeys(part for name, _ in named for part in name.split(_JOIN))
        return ModelRunPriceSource(
            price_source=_JOIN.join(names),
            price_read_at=min((read for _, read in named if read), default=None),
        )


__all__ = [
    "HandlerRunPriceSource",
    "ModelRunCall",
    "ModelRunPriceSource",
    "ModelRunPriceSourceRequest",
]
