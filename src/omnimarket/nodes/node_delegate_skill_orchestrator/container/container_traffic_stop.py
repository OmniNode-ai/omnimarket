# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolTrafficStop`` in this process."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Final

from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from omnibase_infra.handlers import handler_work_ledger_query

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_traffic_stop import (
    HandlerTrafficStop,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_traffic_stop import (
    ModelTrafficStopConfig,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.protocols.protocol_traffic_stop import (
    ProtocolTrafficStop,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_work_ledger_reader_effect.adapters.bus_session_point_read import (
        ProtocolBusQueryClient,
    )


@dataclass(frozen=True, slots=True)
class ContainerTrafficStop:
    declared: ModelTrafficStopConfig
    clock: Callable[[], datetime] = field(default=partial(datetime.now, UTC))
    client_factory: Callable[[], ProtocolBusQueryClient] = field(
        default=lambda: handler_work_ledger_query.HandlerWorkLedgerQuery(
            ModelKafkaEventBusConfig.default()
        )
    )


TRAFFIC_STOP: Final[ProtocolTrafficStop] = HandlerTrafficStop(
    ContainerTrafficStop(
        declared=ModelTrafficStopConfig.model_validate(
            load_packaged_contract_section(
                "node_delegate_skill_orchestrator", "delegation_traffic_stop"
            )
        )
    )
)
