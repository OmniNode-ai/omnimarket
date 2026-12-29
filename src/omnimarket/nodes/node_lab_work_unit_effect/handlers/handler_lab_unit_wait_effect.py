# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabUnitWaitEffect: the caller's wait for a place in a full lab, before anything is sent (OMN-28708).

EFFECT: it reads the clock, the settings store and the advertisements the caller heard, and does what the rule it is
given says (node_lab_placement_compute, operation ``unit_wait``). It decides nothing itself and sends no unit.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_lab_pool_place import ModelPlacement
from omnimarket.models.model_lab_unit_wait import (
    EnumLabUnitWaitStep,
    ModelLabUnitReading,
    ModelNodeLabUnitWaitRequest,
    ModelNodeLabUnitWaitResult,
)
from omnimarket.models.model_lab_unit_wait_setting import (
    ModelLabUnitPlaceRequest,
    ModelLabUnitWaitSetting,
)

from ..models import EnumLabWorkUnitStatus, ModelLabWorkUnitReceipt
from ..protocols.protocol_ungrouped_bus import require_ungrouped

if TYPE_CHECKING:
    from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
    from omnimarket.lab_work.bus import LabWorkCaller

WAIT_SETTING_RECORD = "lab_unit_wait_limits"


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

    async def handle(self, request: ModelLabUnitPlaceRequest) -> ModelPlacement:
        caller, bus = self._caller, self._bus
        if caller is None or bus is None or self._rule is None or self._place is None:
            raise RuntimeError("the wait needs its bus and what it serves")
        rule, echo, place = self._rule, self._echo, self._place
        first = placement = place()
        echo(placement.describe())
        seen = _readings(caller)
        ceiling: int | None = None
        ceiling_read = False
        unread = ""
        deadline: float | None = None
        started = 0.0
        while True:
            now = time.monotonic()
            verdict = rule(
                ModelNodeLabUnitWaitRequest(
                    wait_asked=request.wait_asked,
                    ceiling=ceiling,
                    seen=seen,
                    heard=_readings(caller),
                    dry_run=request.dry_run,
                    placed=placement.placed,
                    refusal=placement.refusal.value if placement.refusal else "",
                    ceiling_read=ceiling_read,
                    previous_deadline=deadline,
                    now=now,
                )
            ).next_step
            if deadline is None and verdict.deadline is not None:
                started = now
                echo("lab-work: the pool is full; asking again on newer advertisements")
            deadline = verdict.deadline
            if verdict.capped:
                echo("lab-work: --wait-seconds cut to the stored ceiling")
            if verdict.step is EnumLabUnitWaitStep.READ_CEILING:
                ceiling, unread = _read_ceiling()
                ceiling_read = True
            elif (
                verdict.step is EnumLabUnitWaitStep.KEEP_WAITING
                and deadline is not None
            ):
                bus.heard.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(bus.heard.wait(), timeout=deadline - now)
            elif verdict.step is EnumLabUnitWaitStep.ASK_AGAIN:
                seen = _readings(caller)
                placement = place()
            else:
                break
        if verdict.step is EnumLabUnitWaitStep.NOT_WAITING:
            why = unread or f"--wait-seconds {request.wait_asked}, stored {ceiling}"
            echo(f"lab-work: not waiting: {why}")
        elif verdict.step is EnumLabUnitWaitStep.GIVE_UP:
            echo(
                f"lab-work: waited {time.monotonic() - started:.0f}s for a place; "
                f"last reasons: {_last_reasons(placement, request.need_tools)}"
            )
        elif placement is not first:
            echo(placement.describe())
        return placement


def refused_exit(
    placement: ModelPlacement,
    err: Callable[[str], None],
    no_host: int,
    no_advertisement: int,
) -> int:
    """Say that nothing is run and give the command's exit code for the refusal."""
    err("lab-work: no pool host can take this unit; not running it anywhere")
    if placement.refusal and placement.refusal.hosts_unjudged:
        return no_advertisement
    return no_host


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


def _read_ceiling() -> tuple[int | None, str]:
    """The stored ceiling, or None and why it could not be read."""
    try:
        store, _ = declared_source.resolve_declared_or_lane_store(WAIT_SETTING_RECORD)
        setting = load_store_setting(
            WAIT_SETTING_RECORD, ModelLabUnitWaitSetting, store=store
        )
    except NodeOverlayError as exc:
        return None, str(exc)
    return setting.lab_unit_longest_wait_seconds, ""


def _last_reasons(placement: ModelPlacement, need_tools: tuple[str, ...]) -> str:
    """Each host's last reason, without the words the caller gave as needs."""
    reasons = []
    for verdict in placement.verdicts:
        reason = verdict.reason
        for word in need_tools:
            reason = reason.replace(repr(word), "'<needed>'")
        reasons.append(f"{verdict.host_name}: {reason}")
    return "; ".join(reasons)
