# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabUnitWaitEffect: the caller's wait for a place in a full lab, and the send (OMN-28708).

EFFECT: after each asking it reads the clock, hands the rules it is given the facts (node_lab_placement_compute,
operations ``unit_wait``, ``start_now_token`` and ``unit_ask_again``) and does what the answers say. It decides
nothing itself. A sent unit whose host says its place was taken is waited for again, under the first deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any

import click
from pydantic import JsonValue

from omnimarket.handlers.bus_connect.errors import LabRunBusError
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_lab_pool_place import ModelPlacement
from omnimarket.models.model_lab_start_now_token import (
    ModelNodeLabStartNowTokenRequest,
    ModelNodeLabStartNowTokenResult,
)
from omnimarket.models.model_lab_unit_ask_again import (
    ModelNodeLabUnitAskAgainRequest,
    ModelNodeLabUnitAskAgainResult,
)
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

from ..models import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from ..protocols.protocol_ungrouped_bus import require_ungrouped

if TYPE_CHECKING:
    from omnimarket.delegated_test_loop.lab_run_bus import (
        ProtocolBusMessage,
        ProtocolLabRunBus,
    )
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


def run_bus_command[T](command: Coroutine[Any, Any, T]) -> T:
    """Present a bus error using the command's usual error channel."""
    try:
        return asyncio.run(command)
    except LabRunBusError as exc:
        raise click.ClickException(f"bus: {exc}") from exc


def terminal_listener(
    pending: dict[uuid.UUID, asyncio.Future[tuple[str, dict[str, object]]]],
    topic: str,
) -> Callable[[ProtocolBusMessage], Awaitable[None]]:
    """Resolve only a pending command's first correlated terminal."""

    async def on_message(message: ProtocolBusMessage) -> None:
        try:
            raw = json.loads(message.value)
            if not isinstance(raw, dict):
                return
            parent = uuid.UUID(str(raw.get("parent_envelope_id")))
        except ValueError:
            return
        future = pending.get(parent)
        if future is not None and not future.done():
            future.set_result((topic, raw))

    return on_message


class _HeardBus:
    """The caller's bus, telling after each message the caller has taken from a subscription."""

    def __init__(self, bus: ProtocolLabRunBus) -> None:
        self._bus = require_ungrouped(bus)
        self.subscribe = self._bus.subscribe
        self.heard = asyncio.Event()
        #: The envelope id of the last command sent, and the topic each command's answer came on.
        self.last_sent = ""
        self.answered_on: dict[str, str] = {}

    @property
    def lane(self) -> str | None:
        return getattr(self._bus, "lane", None)

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[..., Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        async def then_tell(message: Any) -> None:
            parent = _field(message.value, "parent_envelope_id")
            if parent:
                self.answered_on[parent] = topic
            await on_message(message)
            self.heard.set()

        return await self._bus.subscribe_ungrouped(topic, then_tell)

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> object:
        self.last_sent = _field(value, "envelope_id")
        return await self._bus.publish(topic, key, value, headers)


class HandlerLabUnitWaitEffect:
    """Places a unit and, while the rule says so, stays subscribed and asks again."""

    _bus: _HeardBus | None = None
    _caller: LabWorkCaller | None = None
    _rule: Callable[[ModelNodeLabUnitWaitRequest], ModelNodeLabUnitWaitResult] | None
    _place: Callable[[], ModelPlacement] | None
    _echo: Callable[[str], None]
    _unit: Callable[..., ModelLabWorkUnitRequest] | None = None
    _token: Callable[
        [ModelNodeLabStartNowTokenRequest], ModelNodeLabStartNowTokenResult
    ]
    _again: Callable[[ModelNodeLabUnitAskAgainRequest], ModelNodeLabUnitAskAgainResult]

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
        *,
        unit: Callable[..., ModelLabWorkUnitRequest],
        token: Callable[
            [ModelNodeLabStartNowTokenRequest], ModelNodeLabStartNowTokenResult
        ],
        again: Callable[
            [ModelNodeLabUnitAskAgainRequest], ModelNodeLabUnitAskAgainResult
        ],
    ) -> HandlerLabUnitWaitEffect:
        """``place`` judges ``caller``'s advertisements under the caller's own restrictions; ``unit`` builds the
        request from a unit id, a target host and a token."""
        self._caller, self._rule, self._echo, self._place = caller, rule, echo, place
        self._unit, self._token, self._again = unit, token, again
        return self

    async def handle(
        self, request: ModelLabUnitPlaceRequest
    ) -> ModelLabUnitPlaceOutcome:
        caller, bus = self._caller, self._bus
        if caller is None or bus is None or self._rule is None or self._place is None:
            raise RuntimeError("the wait needs its bus and what it serves")
        rule, echo, place = self._rule, self._echo, self._place
        asked = request.wait_asked is not None and request.wait_asked > 0
        allowed = caller.begin_wait(asked)
        if asked and not allowed:
            request = request.model_copy(update={"wait_asked": None})
        placement = place()
        echo(placement.describe())
        seen: tuple[ModelLabUnitReading, ...] = ()
        reason = ""
        ceiling: JsonValue = None
        ceiling_source = EnumLabUnitCeilingSource.ABSENT
        ceiling_read = not allowed
        deadline: float | None = None
        first_refused: float | None = None
        taken: ModelLabWorkUnitReceipt | None = None
        sent_on: tuple[ModelLabUnitReading, ...] | None = None
        while True:
            placed = placement.placed and taken is None
            if not placed and first_refused is None:
                first_refused = time.monotonic()
            #: With no deadline yet, the rule is given the first refusal as now and what was seen at sending.
            fresh = deadline is None
            now = (
                first_refused
                if fresh and first_refused is not None
                else time.monotonic()
            )
            heard = sent_on if fresh and sent_on is not None else _readings(caller)
            result = rule(
                ModelNodeLabUnitWaitRequest(
                    wait_asked=request.wait_asked,
                    ceiling=ceiling,
                    ceiling_source=ceiling_source,
                    seen=seen,
                    heard=heard,
                    dry_run=request.dry_run,
                    placed=placed,
                    refusal="over_capacity"
                    if taken is not None
                    else placement.refusal.value
                    if placement.refusal
                    else "",
                    ceiling_read=ceiling_read,
                    previous_deadline=deadline,
                    now=now,
                    host_reasons=(
                        ModelLabUnitHostReason(
                            host_name=taken.host, reason=taken.detail
                        ),
                    )
                    if taken is not None
                    else tuple(
                        ModelLabUnitHostReason(host_name=v.host_name, reason=v.reason)
                        for v in placement.verdicts
                    ),
                    need_tools=request.need_tools,
                    held_reason=reason,
                    hosts_unjudged=taken is None
                    and placement.refusal is not None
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
            receipt = None
            if answer.step is EnumLabUnitWaitStep.SEND:
                sent_on = _readings(caller)
                receipt, ask_again = await self._send(request, placement)
                if ask_again:
                    taken = receipt
                    continue
            if answer.ends:
                return ModelLabUnitPlaceOutcome(
                    placement=placement,
                    step=answer.step,
                    exit_word=result.exit_word,
                    receipt=receipt,
                )
            if answer.step is EnumLabUnitWaitStep.READ_CEILING:
                ceiling, ceiling_source = _read_ceiling()
                ceiling_read = True
            elif answer.step is EnumLabUnitWaitStep.ASK_AGAIN:
                placement, taken = place(), None
            elif fresh and deadline is not None:
                continue  # judge the readings held now before waiting for another
            else:
                bus.heard.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        bus.heard.wait(), timeout=answer.wait_seconds
                    )

    async def _send(
        self, request: ModelLabUnitPlaceRequest, placement: ModelPlacement
    ) -> tuple[ModelLabWorkUnitReceipt, bool]:
        """Send one unit to the placed host; say whether the rule allows it to be asked for again."""
        caller, bus = self._caller, self._bus
        if caller is None or bus is None or self._unit is None:
            raise RuntimeError("the send needs its caller and its unit")
        chosen = max(
            (
                ad
                for ad in caller.advertisements()
                if ad.host_name == placement.host_name
            ),
            key=lambda ad: ad.advertised_at,
        )
        token = self._token(
            ModelNodeLabStartNowTokenRequest(
                wait_asked=request.wait_asked, host_tools=tuple(chosen.tools)
            )
        ).token
        unit = self._unit(
            work_unit_id=f"lw-{uuid.uuid4().hex[:16]}",
            target_host=placement.host_name,
            start_now=token,
        )
        self._echo(f"lab-work: sent {unit.work_unit_id} to {unit.target_host}")
        receipt = await caller.dispatch(unit)
        verdict = self._again(
            ModelNodeLabUnitAskAgainRequest(
                sent_start_now=token,
                on_completed_topic=bus.answered_on.get(bus.last_sent)
                == caller.topics.success,
                unit_sent=unit.work_unit_id,
                unit_answered=receipt.work_unit_id,
                host_sent=unit.target_host,
                target_answered=receipt.target_host,
                host_answered=receipt.host,
                status=receipt.status.value,
                refusal=receipt.refusal,
                exit_code=receipt.exit_code,
            )
        )
        return receipt, verdict.ask_again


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


def _field(value: bytes, name: str) -> str:
    """One text field of a bus envelope, empty when the message carries none."""
    try:
        raw = json.loads(value)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    found = raw.get(name) if isinstance(raw, dict) else None
    return found if isinstance(found, str) else ""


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
