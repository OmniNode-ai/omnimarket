# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabLaneBusEffect: the opened lab bus together with the lane it was resolved for (OMN-28708)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from pydantic import ValidationError

from omnimarket.handlers.bus_connect.errors import LabRunBusError
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_lab_lane_bus import (
    ModelLabLaneBusRequest,
    ModelLabLaneBusResult,
)
from omnimarket.models.model_lab_notice_uses import (
    ModelLabNotice,
    ModelLabNoticeUsesRequest,
    ModelLabNoticeUsesResult,
)

if TYPE_CHECKING:
    from omnibase_infra.cli.model_delegate_lane_selection import (
        ModelDelegateLaneSelection,
    )

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus


class ProtocolOpenedLane(ProtocolLabRunBus, Protocol):
    """Readers see only the resolved lane."""

    @property
    def lane(self) -> str | None: ...


class HandlerLabLaneBusEffect:
    """Bind the resolved lane once, retaining the concrete transport."""

    @staticmethod
    def target(
        target: ModelDelegateLaneSelection | None, explicit: str | None
    ) -> tuple[str, Path | None, str | None]:
        bootstrap = target.bootstrap_servers if target is not None else explicit
        if not bootstrap:
            raise LabRunBusError("no broker address was resolved")
        if target is None:
            return bootstrap, None, None
        return bootstrap, target.declared_in, target.lane

    @staticmethod
    def principal(login: str | None) -> str:
        if not login:
            raise LabRunBusError(
                "this lane resolves no broker login: the writer identity is the broker principal"
            )
        return login

    @staticmethod
    def carrying(bus: ProtocolLabRunBus, lane: str | None) -> ProtocolOpenedLane:
        """Bind the resolved lane on the opened transport; the opener writes it once."""
        vars(bus)["lane"] = lane
        return cast(ProtocolOpenedLane, bus)

    @staticmethod
    def terminal(
        value: bytes,
        topic: str,
        pending: dict[uuid.UUID, asyncio.Future[tuple[str, dict[str, object]]]],
        parse_id: Callable[[object], uuid.UUID | None],
    ) -> None:
        try:
            raw = json.loads(value)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        parent = parse_id(raw.get("parent_envelope_id"))
        future = pending.get(parent) if parent else None
        if future is not None and not future.done():
            future.set_result((topic, raw))

    def handle(self, request: ModelLabLaneBusRequest) -> ModelLabLaneBusResult:
        return ModelLabLaneBusResult(lane=request.lane)

    @staticmethod
    def heard(value: bytes) -> list[ModelHostCapacityAdvertisement]:
        """Read the capacity payload or its event envelope; an unreadable one carries none."""
        try:
            raw = json.loads(value)
            ad = ModelHostCapacityAdvertisement.model_validate(raw.get("payload", raw))
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValidationError,
            AttributeError,
        ):
            return []
        return [ad]

    @staticmethod
    def notice_uses(
        decide: Callable[[ModelLabNoticeUsesRequest], ModelLabNoticeUsesResult],
        lane: str | None,
        asked: bool,
        notices: list[ModelHostCapacityAdvertisement],
    ) -> ModelLabNoticeUsesResult:
        """Project raw notices in arrival order and return the whole decision."""
        request = ModelLabNoticeUsesRequest(
            own_lane=lane,
            wait_asked=asked,
            notices=tuple(
                ModelLabNotice(host=ad.host_name, tools=tuple(ad.tools))
                for ad in notices
            ),
        )
        return decide(request)

    @classmethod
    def selected(
        cls,
        decide: Callable[[ModelLabNoticeUsesRequest], ModelLabNoticeUsesResult],
        lane: str | None,
        asked: bool,
        notices: list[ModelHostCapacityAdvertisement],
    ) -> list[ModelHostCapacityAdvertisement]:
        flags = cls.notice_uses(decide, lane, asked, notices).notice_uses.uses
        return [ad for ad, use in zip(notices, flags, strict=True) if use]
