# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding site of the in-process row store and reducer the landing orchestrator runs on when none is injected (OMN-21695, OMN-23600).

The handler never constructs the store itself: it takes the one this module binds.
"""

from __future__ import annotations

from pydantic import SecretStr

from omnimarket.config.settings import get_settings
from omnimarket.handlers.floor_fill_state_store_postgres import (
    PostgresFloorStateStore,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
)
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_window_store_names,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
    HandlerPrLandingGoalBinding,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.ports import (
    ProtocolPrLandingArmGate,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers.handler_pr_landing_reducer import (
    HandlerPrLandingReducer,
)

# Holds nothing between calls: it asks the settings store each time (OMN-28612).
STORED_GOAL_BINDING = HandlerPrLandingGoalBinding(store=None)


def bind_row_store() -> InMemoryPrLandingRowStore:
    """Bind a fresh in-process row store."""
    return InMemoryPrLandingRowStore()


def bind_reducer() -> HandlerPrLandingReducer:
    """Bind the pure node_pr_landing_reducer handler; the orchestrator handler never builds it itself (OMN-23600)."""
    return HandlerPrLandingReducer()


def bind_window_store(setting: ModelPrLandingWindowSetting) -> PostgresFloorStateStore:
    """Bind the window's conditional store to the table the contract names (OMN-28609)."""
    schema, table = load_window_store_names()
    dsn = get_settings().omnibase_infra_db_url.get_secret_value().strip()
    if not dsn:
        raise ValueError("the window store is not configured")
    return PostgresFloorStateStore.from_values(
        dsn=SecretStr(dsn),
        schema_name=schema,
        table_name=table,
        connect_timeout_seconds=setting.store_connect_timeout_seconds,
    )


def bind_arm_gate() -> ProtocolPrLandingArmGate:
    """Bind the pure arm gate for revalidation of recovered dispatches."""
    return HandlerPrArmGate()
