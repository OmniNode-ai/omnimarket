# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the drain's per-lane stores are built from, and the one store they make (OMN-28167)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_host_drain_effect.adapters.bus_drain import (
    BusAdvertisementSource,
    SyncBus,
)
from omnimarket.nodes.node_host_drain_effect.overlay import (
    ModelHostDrainOverlay,
)
from omnimarket.nodes.node_host_drain_effect.protocols import ProtocolDrainStore


class ModelDrainLaneStoresRequest(BaseModel):
    """The overlay, the open bus of its own lane, and how the bus of a further lane is opened."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    overlay: ModelHostDrainOverlay
    environ: Mapping[str, str]
    bus: SyncBus
    open_bus: Callable[[ModelHostDrainOverlay, Mapping[str, str]], SyncBus]
    clock: Callable[[], datetime]


class ModelDrainLaneStores(BaseModel):
    """The store that writes and reads every lane, and the advertisements of the overlay's own lane."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    store: ProtocolDrainStore
    source: BusAdvertisementSource
