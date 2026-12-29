# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue door reads the umbrella ticket set from its one setting; these tests set it in the environment."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementLook,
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
def _resend_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """queue-place reads each line's newest TERMINAL from the ledger store; here the store holds none (OMN-28304)."""
    monkeypatch.setattr(
        runtime_lane_queue_fill,
        "resend_reader",
        lambda *_: None,
        raising=False,
    )


@pytest.fixture(autouse=True)
def _placement_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    """The placement check answers clear; test_intake_placement_parity turns this off."""

    def clear(
        config: Any,
        queue: Any,
        env: Any,
        now: Any,
        lines: Mapping[str, str],
        limits_store: Any = None,
    ) -> tuple[dict[str, str], list[Any], ModelPlacementLook]:
        return dict(lines), [], ModelPlacementLook()

    monkeypatch.setattr(runtime_lane_queue_fill, "_placement_check", clear)
