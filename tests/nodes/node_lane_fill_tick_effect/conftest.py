# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue door reads the lane queue plan reads the umbrella ticket set from its one setting; these tests set it in the environment."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers import (
    handler_floor_backfill as _floor_handler_module,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers import (
    handler_open_change_backfill as _open_change_module,
)


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ONEX_UMBRELLA_TICKETS", "OMN-17427,OMN-19998,OMN-20655,OMN-22478"
    )


@pytest.fixture(autouse=True)
def _queue_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that gives no settings store gets a stored limit; one that gives a store reads it."""
    real = runtime_lane_queue_fill.read_queue_limits

    def read(
        overlay_id: str, environ: Mapping[str, str], store: Any = None
    ) -> ModelLaneQueueLimits:
        if store is None:
            return ModelLaneQueueLimits(max_parallel=20)
        return real(overlay_id, environ, store=store)

    monkeypatch.setattr(runtime_lane_queue_fill, "read_queue_limits", read)


@pytest.fixture(autouse=True)
def _kept_off_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch load_store_setting so no present test asks a store for kept-off tickets."""
    # Imported here, so that these tests can still be collected on a tree without the record.
    from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
        ModelFloorKeptOff,
    )

    for reader in (_floor_handler_module, _open_change_module):
        monkeypatch.setattr(
            reader,
            "load_store_setting",
            lambda *_args, **_kwargs: ModelFloorKeptOff(),
        )
