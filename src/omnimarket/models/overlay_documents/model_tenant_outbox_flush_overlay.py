# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay document `node_tenant_outbox_flush_effect/overlay.yaml`: deployment values, none in code.

Nothing here has a default. The database address is never in the overlay (``dsn_secret`` is the logical name the secret
store resolves), and the broker address is never in it either: ``event_bus`` names the lane whose declared broker the
publisher dials.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.bus_binding.model_node_event_bus import ModelNodeEventBus

ConfigRoot = Annotated[str, Field(pattern=r"^/[A-Za-z0-9._/-]*$")]


class ModelOutboxDatabaseOverlay(BaseModel):
    """Where the identity database's DSN is found, and the pool's bounds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dsn_secret: str = Field(min_length=1)
    secret_resolver_config_path: str = Field(min_length=1)
    max_pool_size: int = Field(ge=1)
    query_timeout_seconds: float = Field(gt=0)


class ModelTenantOutboxFlushOverlay(BaseModel):
    """The whole overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    batch_limit: int = Field(ge=1, le=1000)
    database: ModelOutboxDatabaseOverlay
    event_bus: ModelNodeEventBus
    # The directory holding config/lab/ci_bus_lanes.yaml in the runtime that runs the node. A runtime that mounts the lane
    # declaration but exports no ONEX_WORKSPACE_CONFIG_ROOT cannot resolve the lane, and every publish then fails. The
    # overlay declares the mount; a root the environment already names wins.
    workspace_config_root: ConfigRoot | None = None


__all__: list[str] = ["ModelOutboxDatabaseOverlay", "ModelTenantOutboxFlushOverlay"]
