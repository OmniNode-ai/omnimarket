# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The container one ready-limit pass runs from: the live ports and the handler (OMN-27100)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime

from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.models.model_pr_landing_ledger_hold import (
    ModelPrLandingLedgerHold,
)
from omnimarket.nodes.node_landing_ready_limit_effect.adapters.ready_limit_adapters import (
    BusReadyTickets,
    BusReadyWriter,
    LedgerReadyHolds,
    StoreReadySettings,
    WatcherReadyChanges,
    bus_call,
)
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.handler_landing_ready_limit import (
    HandlerLandingReadyLimit,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    READY_LIMIT_PORTS,
    ProtocolReadyLimitPorts,
    ProtocolReadyTickets,
    ProtocolReadyWriter,
)


class LiveReadyLimitPorts:
    """This host's settings store, PR watcher state and ledger reader, and its bus lane."""

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = environ

    def now(self) -> datetime:
        return datetime.now(UTC)

    def settings(self) -> ModelLandingPriority:
        return StoreReadySettings(self._environ).read()

    def changes(
        self, repositories: Collection[str], *, now: datetime, max_age_seconds: int
    ) -> Mapping[str, tuple[ModelReadyChange, ...]]:
        return WatcherReadyChanges().read(
            repositories, now=now, max_age_seconds=max_age_seconds
        )

    def holds(self, *, window_hours: int) -> tuple[ModelPrLandingLedgerHold, ...]:
        return LedgerReadyHolds(SubprocessLedgerRowsReader(self._environ)).read(
            window_hours=window_hours
        )

    def tickets(self, settings: ModelLandingPriority) -> ProtocolReadyTickets:
        return BusReadyTickets(
            settings,
            call=bus_call(
                lane=settings.bus_lane,
                timeout_s=settings.bus_timeout_seconds,
                environ=self._environ,
            ),
        )

    def writer(self, settings: ModelLandingPriority) -> ProtocolReadyWriter:
        return BusReadyWriter(
            settings,
            call=bus_call(
                lane=settings.bus_lane,
                timeout_s=settings.bus_timeout_seconds,
                environ=self._environ,
            ),
        )


def build_container(
    ports: ProtocolReadyLimitPorts,
) -> ModelONEXContainer:
    container = ModelONEXContainer()
    registry = container.service_registry
    run_coro_sync(
        registry.register_instance(interface=READY_LIMIT_PORTS, instance=ports)
    )
    run_coro_sync(
        registry.register_instance(
            interface=HandlerLandingReadyLimit,
            instance=HandlerLandingReadyLimit(container),
        )
    )
    return container


__all__ = ["LiveReadyLimitPorts", "build_container"]
