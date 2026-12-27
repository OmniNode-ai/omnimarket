# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cap node holds each card to the limit the settings store holds, not the number in the units file (OMN-28167).

On 2026-12-25 a lab card was lowered to 300 W for heat while the units file still carried 500, so one run of the
node would have raised it again. Every unit here carries 500 and the store holds 300.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import gpu_power_limits
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.model_gpu_power_limits import ModelGpuPowerLimitsOverlay
from omnimarket.models.model_net_units_overlay import ModelNetUnitsOverlay
from omnimarket.nodes.node_gpu_power_caps_effect.handlers.handler_gpu_power_caps import (
    HandlerGpuPowerCaps,
    select_backend,
)
from omnimarket.nodes.node_gpu_power_caps_effect.models.model_gpu_power_caps import (
    EnumGpuPowerCapsOutcome as Outcome,
)
from omnimarket.nodes.node_gpu_power_caps_effect.models.model_gpu_power_caps import (
    EnumGpuPowerCapsRefusal as Refusal,
)
from omnimarket.nodes.node_gpu_power_caps_effect.models.model_gpu_power_caps import (
    ModelGpuPowerCapsRequest,
    ModelGpuPowerCapsResult,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters import (
    adapter_settings_source,
)
from omnimarket.nodes.node_host_installer_net_units.handlers import handler_net_units
from tests.unit.nodes.node_gpu_power_caps_effect.fixtures import (
    BIG,
    SIM_A,
    SMALL,
    in_memory_overlay,
    unit_entry,
)

pytestmark = pytest.mark.unit

UNIT = "gpu-power-caps-sim-a"


def limits(host: str = SIM_A, **cards: int) -> Callable[[], ModelGpuPowerLimitsOverlay]:
    names = {"big": BIG, "small": SMALL}
    rows = [{"name": names[key], "watts": watts} for key, watts in cards.items()]
    return lambda: ModelGpuPowerLimitsOverlay.model_validate(
        {"hosts": [{"name": host, "cards": rows}]}
    )


def units(values: dict[str, str]) -> Callable[[], ModelNetUnitsOverlay]:
    return lambda: ModelNetUnitsOverlay.model_validate(
        {"schema": "host_net_units.v1", "units": {UNIT: unit_entry(SIM_A, values)}}
    )


FILE_500 = {
    "GPU_NAME_0": BIG,
    "WATTS_0": "500",
    "GPU_NAME_1": SMALL,
    "WATTS_1": "500",
}


def run(
    reader: Callable[[], ModelGpuPowerLimitsOverlay],
    values: dict[str, str] | None = None,
) -> tuple[ModelGpuPowerCapsResult, Any]:
    overlay = in_memory_overlay()
    backend = select_backend(overlay)
    handler = HandlerGpuPowerCaps(
        overlay,
        backend,
        caps_loader=units(values or FILE_500),
        power_limits_reader=reader,
    )
    result = asyncio.run(
        handler.handle(ModelGpuPowerCapsRequest(host=SIM_A, requested_by="lane-a"))
    )
    return result, backend


def test_the_store_limit_is_applied_over_the_number_in_the_file() -> None:
    result, backend = run(limits(big=300, small=300))
    assert result.outcome is Outcome.OK, result
    assert [(c.wanted_watts, c.after_watts) for c in result.cards] == [
        (300, 300),
        (300, 300),
    ]
    assert backend.set_calls == [(SIM_A, 0, 300), (SIM_A, 1, 300)]


def test_a_unit_that_carries_no_number_takes_the_store_limit() -> None:
    result, _ = run(
        limits(big=350, small=300), {"GPU_NAME_0": BIG, "GPU_NAME_1": SMALL}
    )
    assert result.outcome is Outcome.OK, result
    assert [c.after_watts for c in result.cards] == [350, 300]


@pytest.mark.parametrize(
    "reader",
    [
        limits(big=300),  # the second card has none: the first is not written either
        limits("sim-host-b", big=300, small=300),
    ],
)
def test_a_card_with_no_stored_limit_is_refused_before_any_write(
    reader: Callable[[], ModelGpuPowerLimitsOverlay],
) -> None:
    result, backend = run(reader)
    assert (result.outcome, result.refusal) == (Outcome.REFUSED, Refusal.LIMIT_UNSET)
    assert backend.set_calls == []


def test_an_unanswered_store_is_refused_before_any_write() -> None:
    def unanswered() -> ModelGpuPowerLimitsOverlay:
        raise NodeOverlayStoreUnansweredError(
            "no answer", overlay_id=gpu_power_limits.POWER_LIMITS_OVERLAY_ID
        )

    result, backend = run(unanswered)
    assert (result.outcome, result.refusal) == (Outcome.REFUSED, Refusal.LIMITS_UNREAD)
    assert backend.set_calls == []


def test_a_stored_limit_outside_the_card_range_is_refused_before_any_write() -> None:
    result, backend = run(limits(big=300, small=900))
    assert result.refusal is Refusal.WATTS_OUT_OF_RANGE
    assert backend.set_calls == []


def test_the_store_is_read_on_every_request() -> None:
    reads: list[int] = []
    stored = limits(big=300, small=300)

    def reader() -> ModelGpuPowerLimitsOverlay:
        reads.append(1)
        return stored()

    run(reader)
    run(reader)
    assert len(reads) == 2


class _Store:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any]:
        self.asked.append(overlay_id)
        cards = [{"name": BIG, "watts": 300}, {"name": SMALL, "watts": 300}]
        return {"document": {"hosts": [{"name": SIM_A, "cards": cards}]}}


def test_the_default_reader_reads_the_record_the_installer_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    monkeypatch.setattr(
        gpu_power_limits, "declared_store_from_inputs", lambda _overlay_id: store
    )
    overlay = in_memory_overlay()
    handler = HandlerGpuPowerCaps(
        overlay, select_backend(overlay), caps_loader=units(FILE_500)
    )
    result = asyncio.run(
        handler.handle(ModelGpuPowerCapsRequest(host=SIM_A, requested_by="lane-a"))
    )
    assert [c.after_watts for c in result.cards] == [300, 300], result
    assert store.asked == [gpu_power_limits.POWER_LIMITS_OVERLAY_ID]
    # One reader and one model for both nodes.
    assert handler_net_units.read_power_limits is gpu_power_limits.read_power_limits


def test_with_no_declared_store_the_limit_comes_from_the_live_snapshot_or_nothing_is_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    bus_down = False

    def snapshot(overlay_id: str) -> dict[str, Any]:
        asked.append(overlay_id)
        if bus_down:
            raise ConnectionError("broker unreachable")
        cards = [{"name": BIG, "watts": 300}, {"name": SMALL, "watts": 300}]
        return {"hosts": [{"name": SIM_A, "cards": cards}]}

    monkeypatch.setattr(
        gpu_power_limits, "declared_store_from_inputs", lambda _overlay_id: None
    )
    monkeypatch.setattr(adapter_settings_source, "live_store_document", snapshot)

    applied, _ = run(gpu_power_limits.read_power_limits)
    assert [c.after_watts for c in applied.cards] == [300, 300], applied

    bus_down = True
    refused, backend = run(gpu_power_limits.read_power_limits)
    assert (refused.outcome, refused.refusal) == (
        Outcome.REFUSED,
        Refusal.LIMITS_UNREAD,
    )
    assert backend.set_calls == []
    assert asked == [gpu_power_limits.POWER_LIMITS_OVERLAY_ID] * 2
