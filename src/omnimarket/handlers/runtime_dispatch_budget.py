# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The wall-clock budget one runtime-hosted handler call must finish inside.

The runtime's Kafka bus awaits each subscriber callback for at most its dispatch deadline
(``consumer_dispatch_deadline_seconds`` on omnibase_infra's ``ModelKafkaEventBusConfig``). A
callback still running at the deadline is abandoned, not cancelled: its record is quarantined,
and the bus reports DEGRADED until the abandoned call has been out of its deadline for the
orphan grace window. A container healthcheck that fails on DEGRADED then fails, and a handler
that blocks past the deadline on every run keeps the runtime unhealthy for as long as it runs.

A handler that waits on remote work (a lab work unit, a bus call per ticket) therefore bounds
its whole wait by this budget, whatever the remote work's own timeout says. The deadline is
read from where omnibase_infra declares it, never restated here.

``RUNTIME_DISPATCH_START_WINDOW_SECONDS`` is how late, after a run starts, a handler may still
start one more bounded wait: a wait started inside the window and capped at the budget ends
before the deadline.
"""

from __future__ import annotations

from omnibase_infra.event_bus.models.config.model_kafka_event_bus_config import (
    ModelKafkaEventBusConfig,
)

_DEADLINE_DEFAULT = ModelKafkaEventBusConfig.model_fields[
    "consumer_dispatch_deadline_seconds"
].default
if not isinstance(_DEADLINE_DEFAULT, int | float):
    raise TypeError(
        "omnibase_infra declares no numeric default for "
        "consumer_dispatch_deadline_seconds; the runtime dispatch budget cannot be derived"
    )

#: The runtime's dispatch deadline, read from omnibase_infra's bus config.
RUNTIME_DISPATCH_DEADLINE_SECONDS: float = float(_DEADLINE_DEFAULT)
#: Headroom under the deadline for the work around the wait (opening a bus, publishing results).
RUNTIME_DISPATCH_MARGIN_SECONDS: float = RUNTIME_DISPATCH_DEADLINE_SECONDS * 0.1
#: The longest one bounded wait inside a runtime handler call may last.
RUNTIME_DISPATCH_BUDGET_SECONDS: float = (
    RUNTIME_DISPATCH_DEADLINE_SECONDS - RUNTIME_DISPATCH_MARGIN_SECONDS
)
#: How late in a run a further bounded wait may still start and end before the deadline.
RUNTIME_DISPATCH_START_WINDOW_SECONDS: float = RUNTIME_DISPATCH_MARGIN_SECONDS / 2

__all__ = [
    "RUNTIME_DISPATCH_BUDGET_SECONDS",
    "RUNTIME_DISPATCH_DEADLINE_SECONDS",
    "RUNTIME_DISPATCH_MARGIN_SECONDS",
    "RUNTIME_DISPATCH_START_WINDOW_SECONDS",
]
