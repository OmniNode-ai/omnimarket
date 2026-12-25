# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI wiring of the db-standby condition (OMN-28366): verbs ``db-standby`` and ``db-standby-probe``.

Exit 0 OK, 2 ALARM (or a delivery that failed), 3 INDETERMINATE.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from omnimarket.nodes.node_lab_alarm.adapters.db_standby_adapters import (
    InMemoryDbPrimaryReader,
    InMemoryDbStandbySettings,
    PostgresDbPrimaryReader,
    StoreDbStandbySettings,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.adapters.runtime_adapters import FileGrowthStreaks
from omnimarket.nodes.node_lab_alarm.handlers.handler_db_standby import (
    HandlerDbStandby,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_db_standby import (
    EnumDbStandbyOutcome,
    ModelDbStandbyCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolDbPrimaryReader,
    ProtocolDbStandbySettingsSource,
    ProtocolGrowthStreakStore,
)

_EXIT: dict[EnumDbStandbyOutcome, int] = {
    EnumDbStandbyOutcome.OK: 0,
    EnumDbStandbyOutcome.ALARM: 2,
    EnumDbStandbyOutcome.INDETERMINATE: 3,
}


class ModelDbStandbyPorts(NamedTuple):
    """The three things the condition reads and writes through."""

    settings_source: ProtocolDbStandbySettingsSource
    reader: ProtocolDbPrimaryReader
    streaks: Callable[[Path], ProtocolGrowthStreakStore]


def _inmemory_ports() -> ModelDbStandbyPorts:
    return ModelDbStandbyPorts(
        InMemoryDbStandbySettings(),
        InMemoryDbPrimaryReader(),
        lambda _path: InMemoryGrowthStreaks(),
    )


def _runtime_ports() -> ModelDbStandbyPorts:
    return ModelDbStandbyPorts(
        StoreDbStandbySettings(),
        PostgresDbPrimaryReader(),
        lambda path: FileGrowthStreaks(Path(path)),
    )


_PORT_BUILDERS: dict[str, Callable[[], ModelDbStandbyPorts]] = {
    "inmemory": _inmemory_ports,
    "runtime": _runtime_ports,
    "runtime_admin": _runtime_ports,
}


def db_standby_ports(
    overlay: ModelLabAlarmOverlay,
) -> ModelDbStandbyPorts:
    """The store and the primary on the runtime backends, unread fixtures in memory."""
    return _PORT_BUILDERS[overlay.bus.backend]()


def run_db_standby(
    verb: str,
    *,
    ports: ModelDbStandbyPorts,
    delivery: ProtocolAlarmDelivery | None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One db-standby tick."""
    handler = HandlerDbStandby(
        settings_source=ports.settings_source,
        reader=ports.reader,
        streaks=ports.streaks,
        delivery=delivery,
    )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelDbStandbyCommand(
            correlation_id=f"lab-alarm-db-standby-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in events_for(result, load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"DB-STANDBY outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"READ {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _EXIT[EnumDbStandbyOutcome.ALARM]
    return _EXIT[result.outcome]


__all__ = ["ModelDbStandbyPorts", "db_standby_ports", "run_db_standby"]
