# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabUnitWaitEffect: the caller's wait for a place in a full lab, before anything is sent (OMN-28708).

EFFECT: after each asking it reads the clock, hands the rule it is given the facts (node_lab_placement_compute,
operation ``unit_wait``) and does what the answer says. It decides nothing itself and sends no unit.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_lab_pool_place import ModelPlacement
from omnimarket.models.model_lab_unit_wait import (
    EnumLabUnitCeilingSource,
    EnumLabUnitWaitExit,
    EnumLabUnitWaitSay,
    EnumLabUnitWaitStep,
    ModelLabUnitHostReason,
    ModelLabUnitReading,
    ModelNodeLabUnitWaitRequest,
    ModelNodeLabUnitWaitResult,
)
from omnimarket.models.model_lab_unit_wait_setting import (
    ModelLabUnitPlaceOutcome,
    ModelLabUnitPlaceRequest,
    ModelLabUnitWaitSetting,
)

from ..models import EnumLabWorkUnitStatus, ModelLabWorkUnitReceipt
from ..protocols.protocol_ungrouped_bus import require_ungrouped

if TYPE_CHECKING:
    from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
    from omnimarket.lab_work.bus import LabWorkCaller

WAIT_SETTING_RECORD = "lab_unit_wait_limits"

#: The words of each thing the rule says is told.
_SAID = {
    EnumLabUnitWaitSay.ASKING_AGAIN: (
        "lab-work: the pool is full; asking again on newer advertisements"
    ),
    EnumLabUnitWaitSay.CAPPED: "lab-work: --wait-seconds cut to the stored ceiling",
    EnumLabUnitWaitSay.CEILING_ABSENT: "lab-work: not waiting: stored ceiling absent",
    EnumLabUnitWaitSay.CEILING_UNREAD: "lab-work: not waiting: stored ceiling unread",
    EnumLabUnitWaitSay.CEILING_NOT_USABLE: "lab-work: not waiting: stored ceiling unusable",
    EnumLabUnitWaitSay.NOT_ASKED: "lab-work: not waiting: not asked",
    EnumLabUnitWaitSay.WAITED: (
        "lab-work: waited {waited:.0f}s for a place; last reasons: {reason}"
    ),
    EnumLabUnitWaitSay.PLACEMENT: "{placement}",
}


class _HeardBus:
    """The caller's bus, telling after each message the caller has taken from a subscription."""

    def __init__(self, bus: ProtocolLabRunBus) -> None:
        self._bus = require_ungrouped(bus)
        self.heard = asyncio.Event()

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[..., Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        async def then_tell(message: object) -> None:
            await on_message(message)
            self.heard.set()

        return await self._bus.subscribe_ungrouped(topic, then_tell)

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> object:
        return await self._bus.publish(topic, key, value, headers)

    async def subscribe(self, *args: Any, **kwargs: Any) -> Any:
        return await self._bus.subscribe(*args, **kwargs)


class HandlerLabUnitWaitEffect:
    """Places a unit and, while the rule says so, stays subscribed and asks again."""

    _bus: _HeardBus | None = None
    _caller: LabWorkCaller | None = None
    _rule: Callable[[ModelNodeLabUnitWaitRequest], ModelNodeLabUnitWaitResult] | None
    _place: Callable[[], ModelPlacement] | None
    _echo: Callable[[str], None]

    def listen(self, bus: ProtocolLabRunBus) -> _HeardBus:
        """The bus to build the caller on."""
        self._bus = _HeardBus(bus)
        return self._bus

    def serving(
        self,
        caller: LabWorkCaller,
        rule: Callable[[ModelNodeLabUnitWaitRequest], ModelNodeLabUnitWaitResult],
        echo: Callable[[str], None],
        place: Callable[[], ModelPlacement],
    ) -> HandlerLabUnitWaitEffect:
        """``place`` judges ``caller``'s advertisements under the caller's own restrictions."""
        self._caller, self._rule, self._echo, self._place = caller, rule, echo, place
        return self

    async def handle(
        self, request: ModelLabUnitPlaceRequest
    ) -> ModelLabUnitPlaceOutcome:
        caller, bus = self._caller, self._bus
        if caller is None or bus is None or self._rule is None or self._place is None:
            raise RuntimeError("the wait needs its bus and what it serves")
        rule, echo, place = self._rule, self._echo, self._place
        placement = place()
        echo(placement.describe())
        seen: tuple[ModelLabUnitReading, ...] = ()
        reason = ""
        ceiling: JsonValue = None
        ceiling_source = EnumLabUnitCeilingSource.ABSENT
        ceiling_read = False
        deadline: float | None = None
        while True:
            result = rule(
                ModelNodeLabUnitWaitRequest(
                    wait_asked=request.wait_asked,
                    ceiling=ceiling,
                    ceiling_source=ceiling_source,
                    seen=seen,
                    heard=_readings(caller),
                    dry_run=request.dry_run,
                    placed=placement.placed,
                    refusal=placement.refusal.value if placement.refusal else "",
                    ceiling_read=ceiling_read,
                    previous_deadline=deadline,
                    now=time.monotonic(),
                    host_reasons=tuple(
                        ModelLabUnitHostReason(host_name=v.host_name, reason=v.reason)
                        for v in placement.verdicts
                    ),
                    need_tools=request.need_tools,
                    held_reason=reason,
                    hosts_unjudged=placement.refusal is not None
                    and placement.refusal.hosts_unjudged,
                )
            )
            answer = result.answer
            seen, reason, deadline = answer.seen, answer.told_reason, answer.deadline
            for said in answer.said:
                echo(
                    _SAID[said].format(
                        waited=answer.waited_seconds,
                        reason=reason,
                        placement=placement.describe(),
                    )
                )
            if answer.ends:
                return ModelLabUnitPlaceOutcome(
                    placement=placement, step=answer.step, exit_word=result.exit_word
                )
            if answer.step is EnumLabUnitWaitStep.READ_CEILING:
                ceiling, ceiling_source = _read_ceiling()
                ceiling_read = True
            elif answer.step is EnumLabUnitWaitStep.ASK_AGAIN:
                placement = place()
            else:
                bus.heard.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        bus.heard.wait(), timeout=answer.wait_seconds
                    )


def unsent_exit(
    outcome: ModelLabUnitPlaceOutcome,
    err: Callable[[str], None],
    no_host: int,
    no_advertisement: int,
) -> int:
    """Give the command's exit code for the rule's word on a unit that is not sent."""
    codes = {
        EnumLabUnitWaitExit.SHOWN: 0,
        EnumLabUnitWaitExit.GAVE_UP: no_host,
        EnumLabUnitWaitExit.NOTHING_JUDGED: no_advertisement,
        EnumLabUnitWaitExit.REFUSED: no_host,
    }
    if outcome.exit_word is not EnumLabUnitWaitExit.SHOWN:
        err("lab-work: no pool host can take this unit; not running it anywhere")
    return codes[outcome.exit_word]


def report_receipt(
    receipt: ModelLabWorkUnitReceipt,
    out: Callable[[str], None],
    err: Callable[[str], None],
    not_run: int,
) -> int:
    """Print the receipt of a sent unit and give the command's exit code."""
    if receipt.output_tail:
        out(receipt.output_tail)
    err(json.dumps(receipt.model_dump(mode="json", exclude={"output_tail"})))
    if (
        receipt.status is EnumLabWorkUnitStatus.COMPLETED
        and receipt.exit_code is not None
    ):
        return receipt.exit_code
    return not_run


def _readings(caller: LabWorkCaller) -> tuple[ModelLabUnitReading, ...]:
    return tuple(
        ModelLabUnitReading(host_name=ad.host_name, advertised_at=ad.advertised_at)
        for ad in caller.advertisements()
    )


def _read_ceiling() -> tuple[JsonValue, EnumLabUnitCeilingSource]:
    """Report field presence and the raw JSON value, or a failed read."""
    try:
        store, _ = declared_source.resolve_declared_or_lane_store(WAIT_SETTING_RECORD)
        setting = load_store_setting(
            WAIT_SETTING_RECORD,
            ModelLabUnitWaitSetting,
            store=store,
            default=ModelLabUnitWaitSetting(),
        )
    except NodeOverlayError:
        return None, EnumLabUnitCeilingSource.UNREAD
    if "lab_unit_longest_wait_seconds" not in setting.model_fields_set:
        return None, EnumLabUnitCeilingSource.ABSENT
    return setting.lab_unit_longest_wait_seconds, EnumLabUnitCeilingSource.VALUE
