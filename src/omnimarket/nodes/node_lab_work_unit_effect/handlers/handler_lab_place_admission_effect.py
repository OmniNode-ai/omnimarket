# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabPlaceAdmissionEffect: the host's answer at arrival to a unit that asks to start at once (OMN-28708).

EFFECT: it wraps the pool host's bus. Each command addressed to this host is judged before it is queued, by the
rule it is given (node_lab_placement_compute, operation ``place_admission``); it decides nothing itself. A unit that
is passed on holds a place until the host's worker leaves it (``release``). A ``start_now`` unit that is not run is
answered at once with a refused receipt. The verdict of a command id is kept for the life of the process, and the
process puts its own token into every advertisement it publishes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import event_type_for
from omnimarket.handlers.lab_bus_subscribe import subscribe_with_offset
from omnimarket.models.model_lab_place_admission import (
    EnumLabPlaceKept,
    EnumLabPlaceVerdict,
    ModelNodeLabPlaceAdmissionRequest,
    ModelNodeLabPlaceAdmissionResult,
)
from omnimarket.models.model_lab_place_arrival import (
    ModelLabPlaceArrivalRequest,
    ModelLabPlaceArrivalResult,
)
from omnimarket.models.model_lab_work_unit import LabUnitRefusal
from omnimarket.protocols.protocol_lab_work_handlers import (
    ProtocolUnitHolder,
    ProtocolWorkHandler,
)

from ..models import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)

if TYPE_CHECKING:
    from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
    from omnimarket.protocols.protocol_lab_work_handlers import ProtocolLabWorkTopics

logger = logging.getLogger(__name__)

#: The pseudo tool word of an advertisement that carries the host process's token.
START_NOW_PREFIX = "start-now:"
BUS_LANE_PREFIX = "bus-lane:"

_KEPT_AFTER = {
    EnumLabPlaceVerdict.PASS: EnumLabPlaceKept.PASSED,
    EnumLabPlaceVerdict.REFUSE_TAKEN: EnumLabPlaceKept.REFUSED_TAKEN,
    EnumLabPlaceVerdict.REFUSE_UNKNOWN: EnumLabPlaceKept.REFUSED_UNKNOWN,
}
_REFUSALS: dict[EnumLabPlaceKept, LabUnitRefusal] = {
    EnumLabPlaceKept.REFUSED_TAKEN: "place_taken",
    EnumLabPlaceKept.REFUSED_UNKNOWN: "unknown_before_restart",
}


class _AdmittingBus:
    """The host's bus: commands pass the gate on their way to the queue, advertisements carry its token."""

    def __init__(
        self, bus: ProtocolLabRunBus, gate: HandlerLabPlaceAdmissionEffect
    ) -> None:
        self._bus = bus
        self._gate = gate

    @property
    def lane(self) -> str | None:
        return getattr(self._bus, "lane", None)

    async def subscribe(
        self,
        topic: str,
        node_identity: Any = None,
        on_message: Callable[[Any], Awaitable[None]] | None = None,
        *,
        group_id: str | None = None,
        auto_offset_reset: str = "latest",
    ) -> Callable[[], Awaitable[None]]:
        if on_message is None or group_id is None:
            raise ValueError("a host subscription names its reader and its group")

        async def arrive(message: Any) -> None:
            await self._gate.arrive(message, on_message)

        return await subscribe_with_offset(
            self._bus,
            topic,
            arrive if topic == self._gate.command_topic else on_message,
            group_id,
            auto_offset_reset,
        )

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> object:
        if topic != self._gate.capacity_topic:
            return await self._bus.publish(topic, key, value, headers)
        envelope = json.loads(value)
        payload = envelope["payload"]
        words = [
            w
            for w in payload["tools"]
            if not w.startswith((START_NOW_PREFIX, BUS_LANE_PREFIX))
        ]
        if self.lane is not None:
            words.append(BUS_LANE_PREFIX + self.lane)
        payload["tools"] = sorted([*words, START_NOW_PREFIX + self._gate.token])
        sent = await self._bus.publish(
            topic, key, json.dumps(envelope).encode("utf-8"), headers
        )
        self._gate.published(payload["max_units"], payload["capacity_refusal"])
        return sent

    def release(self, message: object) -> None:
        self._gate.release(message)

    async def aged(
        self, message: object, raw: dict[str, object], work_unit_id: str
    ) -> bool:
        return await self._gate.aged(message, raw, work_unit_id)


class HandlerLabPlaceAdmissionEffect:
    """Judges each arriving command before it is queued and holds the places taken."""

    def __init__(self) -> None:
        self.token = uuid.uuid4().hex
        self.command_topic = ""
        self.capacity_topic = ""
        self._success_topic = ""
        self._host = ""
        self._max_units = 0
        self._bus: ProtocolLabRunBus | None = None
        self._max_age = 0
        self._now: Callable[[], datetime] | None = None
        self._rule: (
            Callable[
                [ModelNodeLabPlaceAdmissionRequest], ModelNodeLabPlaceAdmissionResult
            ]
            | None
        ) = None
        self._published: tuple[int, str] | None = None
        self._kept: dict[str, EnumLabPlaceKept] = {}
        self._places: set[int] = set()
        self._work: ProtocolWorkHandler | None = None
        #: The held marks of the queued units, by queued message (OMN-28805).
        self._marks: dict[int, AbstractContextManager[None]] = {}
        #: The passed ``start_now`` units by queued message, for the age limit.
        self._waiting: dict[int, tuple[str, str, ModelLabWorkUnitRequest]] = {}

    def serving(
        self,
        rule: Callable[
            [ModelNodeLabPlaceAdmissionRequest], ModelNodeLabPlaceAdmissionResult
        ],
        work: ProtocolWorkHandler,
        max_units: int,
    ) -> HandlerLabPlaceAdmissionEffect:
        self._rule, self._host, self._max_units = rule, work.host_name, max_units
        self._work = work
        return self

    def judging(
        self,
        topics: ProtocolLabWorkTopics,
        max_command_age_seconds: int,
        now: Callable[[], datetime],
    ) -> HandlerLabPlaceAdmissionEffect:
        """The host's topics, its age limit for a queued command and its clock."""
        self.command_topic, self.capacity_topic = topics.command, topics.capacity
        self._success_topic = topics.success
        self._max_age, self._now = max_command_age_seconds, now
        return self

    def listen(self, bus: ProtocolLabRunBus) -> _AdmittingBus:
        """The bus to build the host on."""
        self._bus = bus
        return _AdmittingBus(bus, self)

    def handle(
        self, request: ModelLabPlaceArrivalRequest
    ) -> ModelLabPlaceArrivalResult:
        """Judge one command and record the verdict; no await, so two arrivals never see one free place."""
        if self._rule is None:
            raise RuntimeError("the gate needs its rule")
        kept = self._kept.get(request.command_id, EnumLabPlaceKept.NONE)
        max_units, refusal = self._published or (0, "")
        verdict = self._rule(
            ModelNodeLabPlaceAdmissionRequest(
                asks_start_now=request.start_now is not None,
                kept=kept,
                token_is_this_process=request.start_now == self.token,
                places_taken=len(self._places),
                max_units=self._max_units,
                published=self._published is not None,
                published_max_units=max_units,
                published_refusal=refusal,
            )
        ).verdict
        kept_after = _KEPT_AFTER.get(verdict, kept)
        if verdict is EnumLabPlaceVerdict.PASS:
            self._places.add(request.message_key)
        if request.start_now is not None and request.command_id:
            self._kept[request.command_id] = kept_after
        return ModelLabPlaceArrivalResult(
            verdict=verdict,
            refusal=_REFUSALS.get(kept_after)
            if request.start_now is not None
            else None,
        )

    async def arrive(
        self, message: Any, on_message: Callable[..., Awaitable[None]]
    ) -> None:
        envelope = _envelope(message.value)
        payload = envelope.get("payload", envelope) if envelope is not None else None
        if isinstance(payload, dict) and payload.get("target_host") != self._host:
            await on_message(message)  # another host's unit: not judged, not counted
            return
        try:
            unit = ModelLabWorkUnitRequest.model_validate(payload)
        except ValidationError:
            unit = None
        command_id = str((envelope or {}).get("envelope_id") or "")
        correlation_id = str((envelope or {}).get("correlation_id") or "")
        answer = self.handle(
            ModelLabPlaceArrivalRequest(
                command_id=command_id,
                start_now=unit.start_now if unit else None,
                message_key=id(message),
            )
        )
        if answer.verdict is EnumLabPlaceVerdict.PASS:
            try:
                if unit is not None and unit.start_now is not None:
                    self._waiting[id(message)] = (command_id, correlation_id, unit)
                # The worker releases the mark after publishing the receipt.
                if unit is not None and isinstance(self._work, ProtocolUnitHolder):
                    mark = self._work.holding(unit.work_unit_id)
                    mark.__enter__()
                    self._marks[id(message)] = mark
                await on_message(message)
            except (Exception, asyncio.CancelledError):
                # No worker took ownership. A redelivery can claim the place again.
                self.release(message)
                if unit is not None and unit.start_now is not None:
                    self._kept.pop(command_id, None)
                raise
        elif answer.refusal is not None and unit is not None:
            await self._refuse(command_id, correlation_id, unit, answer.refusal)

    def published(self, max_units: int, capacity_refusal: str) -> None:
        """The newest advertisement this process has published."""
        self._published = (max_units, capacity_refusal)

    def release(self, message: object) -> None:
        """The worker is done with ``message``: its place is free."""
        self._places.discard(id(message))
        self._waiting.pop(id(message), None)
        mark = self._marks.pop(id(message), None)
        if mark is not None:
            mark.__exit__(None, None, None)

    async def aged(
        self, message: object, raw: dict[str, object], work_unit_id: str
    ) -> bool:
        """Whether the queued command is too old to start. A passed ``start_now`` unit that is was refused, and is
        told so; an ordinary one is not answered."""
        age = self._age(raw)
        if age is None or age <= self._max_age:
            return False
        logger.warning(
            "lab-work host %s: unit %s is %ds old (limit %ds), not run",
            self._host,
            work_unit_id,
            int(age),
            self._max_age,
        )
        waiting = self._waiting.get(id(message))
        if waiting is not None:
            command_id, correlation_id, unit = waiting
            self._kept[command_id] = EnumLabPlaceKept.REFUSED_TAKEN
            await self._refuse(command_id, correlation_id, unit, "place_taken")
        return True

    def _age(self, raw: dict[str, object]) -> float | None:
        stamp = raw.get("envelope_timestamp")
        if not isinstance(stamp, str) or self._now is None:
            return None
        try:
            sent = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return None
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=UTC)
        return float((self._now() - sent).total_seconds())

    async def _refuse(
        self,
        command_id: str,
        correlation_id: str,
        unit: ModelLabWorkUnitRequest,
        refusal: LabUnitRefusal,
    ) -> None:
        if self._bus is None:
            raise RuntimeError("the gate needs its bus")
        receipt = ModelLabWorkUnitReceipt(
            work_unit_id=unit.work_unit_id,
            target_host=unit.target_host,
            host=self._host,
            repo=unit.repo,
            commit_sha=unit.commit_sha,
            lane=unit.lane,
            kind=unit.kind,
            status=EnumLabWorkUnitStatus.REFUSED,
            refusal=refusal,
            detail=f"not started: {refusal}",
        )
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=receipt.model_dump(mode="json"),
            correlation_id=_uuid(correlation_id) or uuid.uuid4(),
            parent_envelope_id=_uuid(command_id),
            event_type=event_type_for(self._success_topic),
        )
        await self._bus.publish(
            self._success_topic,
            unit.work_unit_id.encode("utf-8"),
            json.dumps(envelope.model_dump(mode="json")).encode("utf-8"),
        )


def _envelope(value: bytes) -> dict[str, Any] | None:
    try:
        raw = json.loads(value)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


__all__ = ["START_NOW_PREFIX", "HandlerLabPlaceAdmissionEffect"]
