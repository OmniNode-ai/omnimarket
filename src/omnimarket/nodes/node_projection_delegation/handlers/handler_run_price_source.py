# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the recorded cost of a local run came from, worked out from its calls (OMN-26688 AC3).

A stored cost counts as spend only when something names its price source. The local store
keeps that name and the time the price was read, in two columns the shared store does not
have. A source is named only for the whole cost: a run with one paid call that nobody could
price stays unknown, so a part of its cost is never shown as all of it.

A price list prices the model that was asked. When the provider answers with another model
and states no charge, nothing prices that answer. The column then says so, because a missing
source alone leaves a cost on a model of the built-in list standing as spend.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_cost_source import EnumCostSource
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.priced_spend import (
    OTHER_MODEL_ANSWERED,
    _free_run,
    _served_free_model,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

logger = logging.getLogger(__name__)

#: The charge the provider stated in its answer, which replaces the calculated cost.
_PROVIDER_REPORTED: Final = "provider_reported"
#: What a call names when the declared price of a test arm priced it: nobody's price list.
_TEST_ARM: Final = "delegation_routing_overlay"
_JOIN: Final = " + "
#: A model name with a release date behind it: ``-20251001``, ``-2025-10-01``, ``@20251001``.
_DATED: Final = re.compile(r"(.+)[-@](20\d{6}|20\d{2}-\d{2}-\d{2})")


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

    #: The model that the provider named in its answer, else the one that was asked.
    model_id: str
    asked_model_id: str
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
        return self.backend == self.model_id and _free_run(
            {"cost_tier_name": self.tier}
        )

    def asked_model_answered(self) -> bool:
        """The answer names the model that was asked, so the asked model's price is its price.

        Letter case does not count, nor a vendor in front of only one of the two names, nor
        a release date behind the name in the answer. Any other difference is a doubt, and
        then this is False: two vendors, two dates, a date that only the asked name has, or
        a number that may be a version.
        """
        asked, served = (
            name.strip().casefold() for name in (self.asked_model_id, self.model_id)
        )
        names = [served]
        dated = _DATED.fullmatch(served)
        if dated is not None:
            try:
                date.fromisoformat(dated[2])
            except ValueError:
                pass
            else:
                names.append(dated[1])
        return any(
            name == asked or name.endswith(f"/{asked}") or asked.endswith(f"/{name}")
            for name in names
        )

    def costs_what_another_model_costs(self) -> bool:
        """The cost was worked out at the asked model's price, and another one answered.

        A house route is left out. A route that could not be classified is a doubt. A 0
        counts when a price list was asked: it is the asked model's "free", or the answer
        names no tokens. A 0 without a list is no price, and one on a ":free" name is that
        model's own.
        """
        no_price = self.result.actual_cost_usd == 0 and (
            not self.result.price_source or _served_free_model(self.model_id)
        )
        return (
            self.backend != self.model_id
            and not no_price
            and self.result.cost_source is not EnumCostSource.REPORTED
            and not self.asked_model_answered()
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
    """The two columns of the local store. Both empty: nothing names the whole cost.

    ``other_model_answered`` is no source: it says that the cost is no price of the run.
    """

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
        never the record of the run. What the names of the models say is kept.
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
            note = (
                OTHER_MODEL_ANSWERED
                if any(self.cost_is_unknown(call) for call in calls)
                else None
            )
            return ModelRunPriceSource(price_source=note).model_dump()

    def cost_is_unknown(self, call: object) -> bool:
        """The call's cost is the price of another model than the one that answered.

        When that cannot be told, it is a doubt, and then the cost is unknown too.
        """
        try:
            return ModelRunCall.model_validate(call).costs_what_another_model_costs()
        except Exception:
            logger.warning(
                "could not tell which model a call's cost belongs to; it is unknown",
                exc_info=True,
            )
            return True

    def usage_source(self, call: Any, db: object) -> EnumUsageSource:
        """What the local usage table says about the cost of one call.

        The shared store keeps what the call itself says, and so does the record that
        goes to the platform.
        """
        if isinstance(db, SqliteDatabaseAdapter) and self.cost_is_unknown(call):
            return EnumUsageSource.UNKNOWN
        source: EnumUsageSource = call.result.cost_usage_source
        return source

    def run_cost(self, cost: Decimal, calls: Sequence[object], db: object) -> float:
        """The run's cost for the local table of single calls, which keeps a 0 as empty."""
        if isinstance(db, SqliteDatabaseAdapter) and any(
            map(self.cost_is_unknown, calls)
        ):
            return 0.0
        return float(cost)

    def recorded_as_measured(self, calls: Sequence[Any], result: Any) -> bool:
        """What the record for the platform says about the run's cost: one call is enough."""
        return any(
            call.cost_usage_source is EnumUsageSource.MEASURED
            for call in [c.result for c in calls] or [result]
        )

    async def receipt_of(
        self,
        run: Awaitable[dict[str, object]],
        calls: Sequence[Any],
        progress: Any,
    ) -> dict[str, object]:
        """The run's result, with its attempts as the receipt reads them.

        A run that is cut off has no result; its receipt is built from the attempts that
        the dispatch kept in ``progress``, so those are marked too.
        """
        try:
            result = await run
        finally:
            if progress is not None:
                progress.attempts[:] = self.receipt(progress.attempts, calls)
        attempts = result.get("attempts")
        if not isinstance(attempts, list):
            return result
        return {**result, "attempts": self.receipt(attempts, calls)}

    def receipt(
        self, attempts: Sequence[dict[str, object]], calls: Sequence[Any]
    ) -> list[dict[str, object]]:
        """The run's attempts as its receipt reads them: no unknown cost is called measured.

        The amounts stay. These are copies, because the record for the platform is built
        from the same attempts and does not change. An attempt names its route and the model
        that answered; when no attempt names both, every one on that route is a doubt.
        """
        doubtful: set[int] = set()
        try:
            for call in filter(self.cost_is_unknown, calls):
                route = [
                    index
                    for index, attempt in enumerate(attempts)
                    if call.backend in (None, attempt.get("backend_id"))
                ]
                named = [
                    i for i in route if attempts[i].get("model_id") == call.model_id
                ]
                doubtful.update(named or route)
        except Exception:
            # The answer is paid: an error here costs the receipt its cost, not the answer.
            logger.warning("could not tell which attempts have a cost", exc_info=True)
            doubtful.update(range(len(attempts)))
        return [
            {
                **attempt,
                "usage_source": EnumUsageSource.UNKNOWN.value,
                OTHER_MODEL_ANSWERED: True,
            }
            if index in doubtful
            else attempt
            for index, attempt in enumerate(attempts)
        ]

    def handle(self, request: ModelRunPriceSourceRequest) -> ModelRunPriceSource:
        if any(call.costs_what_another_model_costs() for call in request.calls):
            return ModelRunPriceSource(price_source=OTHER_MODEL_ANSWERED)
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
