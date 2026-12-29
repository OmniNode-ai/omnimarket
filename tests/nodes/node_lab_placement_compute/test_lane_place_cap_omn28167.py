# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167 AC143 -- one lane holds at most the number of test places the settings store declares at once.

The number is ``admit.max_units_per_lane`` of the store's admission limits. Each serve process advertises the units it
holds per lane, and placement adds them up over the pool. The limits here are a test's own values.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.handlers.admit_bars_overlay import load_admit_bars
from omnimarket.lab_work.bus import LabWorkCaller, LabWorkHost
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect import (
    EnumLabWorkUnitStatus,
    HandlerHostCapacityAdvertiseEffect,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import HostReading
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.helpers.admit_limits import ADMIT_LIMITS, AdmitStore
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 29, 15, 0, 0, tzinfo=UTC)
GIB = 1024**3
HOSTS = ("worker-a", "worker-b")
CAP = 3
SHA = "4c3985a451847571e2cebd06a6edf1940069946e"


def _ad(host: str, held: dict[str, int]) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=64,
        load1=1.0,
        mem_available_bytes=128 * GIB,
        tools=["git", "uv", *(f"lane-units:{lane}={n}" for lane, n in held.items())],
        running_units=sum(held.values()),
        max_units=32,
        advertised_at=NOW,
        cadence_seconds=10,
    )


def _store(cap: object = CAP) -> AdmitStore:
    limits: dict[str, object] = dict(ADMIT_LIMITS)
    if cap is not None:
        limits["max_units_per_lane"] = cap
    return AdmitStore({"admit": limits})


def _place(
    lane: str,
    held: dict[str, dict[str, int]],
    store: AdmitStore,
    **request: object,
) -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(ModelLabHostRow(name=host, target=host) for host in HOSTS)
    )
    placer = HandlerLabPoolPlace(
        environ={},
        down_hosts=lambda: (),
        bars_source=lambda environ: load_admit_bars(environ, store=store),
    )
    return placer.handle(
        ModelLabPoolPlaceRequest.model_validate(
            {
                "advertisements": tuple(_ad(h, held.get(h, {})) for h in HOSTS),
                "evaluated_at": NOW,
                "table": table,
                "lane": lane,
                **request,
            }
        )
    )


def test_one_lane_places_up_to_the_stored_number_and_the_next_is_refused() -> None:
    held: dict[str, dict[str, int]] = {"worker-b": {"lane-b": 1}}
    for index in range(CAP):
        placed = _place("lane-a", held, _store())
        assert placed.placed, placed.describe()
        # The host takes the unit, and its next advertisement counts it for the lane.
        host = HOSTS[index % len(HOSTS)]
        units = held.setdefault(host, {})
        units["lane-a"] = units.get("lane-a", 0) + 1

    refused = _place("lane-a", held, _store())

    assert refused.decision is EnumPlacementDecision.REFUSED, refused.describe()
    assert refused.refusal is not None
    assert refused.refusal.value == "lane_cap"
    assert "lane lane-a holds 3 test places" in refused.detail
    assert "admit.max_units_per_lane is 3" in refused.detail
    # Another lane's unit is taken while this lane is full.
    other = _place("lane-b", held, _store())
    assert other.placed, other.describe()


def test_a_named_host_does_not_let_a_full_lane_overflow_elsewhere() -> None:
    refused = _place(
        "lane-a", {"worker-a": {"lane-a": CAP}}, _store(), only_host="worker-b"
    )
    assert refused.refusal is not None
    assert refused.refusal.value == "lane_cap"


def test_with_no_stored_number_placement_is_as_before() -> None:
    held = {"worker-a": {"lane-a": 7}, "worker-b": {"lane-a": 7}}
    placed = _place("lane-a", held, _store(None))
    assert placed.placed, placed.describe()
    assert placed.detail == ""


def test_callers_stating_their_own_bars_are_still_held_to_the_lane_number() -> None:
    refused = _place(
        "lane-a",
        {"worker-a": {"lane-a": CAP}},
        _store(),
        max_load_per_core=50.0,
        min_free_bytes=GIB,
    )
    assert refused.refusal is not None
    assert refused.refusal.value == "lane_cap"


def test_callers_stating_their_own_bars_go_on_when_the_store_does_not_answer() -> None:
    placed = _place(
        "lane-a",
        {"worker-a": {"lane-a": 9}},
        AdmitStore(ConnectionError("no answer")),
        max_load_per_core=50.0,
        min_free_bytes=GIB,
    )
    assert placed.placed, placed.describe()
    assert "lane place limit could not be read" in placed.detail


def test_a_stored_number_that_cannot_be_used_refuses_by_name() -> None:
    refused = _place("lane-a", {}, _store(0))
    assert refused.refusal is not None
    assert refused.refusal.value == "admission_limits_unread"
    assert "unread setting(s): admit.max_units_per_lane" in refused.detail, (
        refused.detail
    )


class _Reader:
    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=64, load1=1.0, mem_available_bytes=128 * GIB, tools=("git", "uv")
        )


class _BlockedWork:
    """A unit that runs until the test releases it, so the serve holds a place."""

    host_name = "worker-a"

    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def handle(self, request: ModelLabWorkUnitRequest) -> ModelLabWorkUnitReceipt:
        await self.release.wait()
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=self.host_name,
            repo=request.repo,
            commit_sha=request.commit_sha,
            status=EnumLabWorkUnitStatus.COMPLETED,
            exit_code=0,
        )


def _unit(number: int, lane: str) -> ModelLabWorkUnitRequest:
    return ModelLabWorkUnitRequest.model_validate(
        {
            "work_unit_id": f"lw-{number:016d}",
            "target_host": "worker-a",
            "repo": "OmniNode-ai/omnimarket",
            "commit_sha": SHA,
            "argv": ["uv", "run", "pytest", "-q"],
            "kind": "test",
            "lane": lane,
        }
    )


async def test_a_serve_holding_a_lanes_unit_is_counted_at_placement() -> None:
    """The real serve, bus and caller: the count travels on the advertisement."""
    bus = EventBusInmemory(environment="local", group="lane-place-cap-test")
    await bus.start()
    work = _BlockedWork()
    host = LabWorkHost(
        bus, work, HandlerHostCapacityAdvertiseEffect(_Reader()), max_units=4
    )
    caller = LabWorkCaller(
        bus,
        placer=HandlerLabPoolPlace(
            environ={},
            down_hosts=lambda: (),
            bars_source=lambda environ: load_admit_bars(environ, store=_store(1)),
        ),
    )
    table = ModelLabHostsTable(
        hosts=(ModelLabHostRow(name="worker-a", target="worker-a"),)
    )
    await host.start(advertise=False)
    await caller.start()
    sent = asyncio.create_task(caller.dispatch(_unit(1, "lane-a")))
    try:
        for _ in range(500):
            if host.running:
                break
            await asyncio.sleep(0.01)
        assert host.running == 1
        ad = await host.advertise_once()
        assert ad is not None
        assert "lane-units:lane-a=1" in ad.tools
        await asyncio.sleep(0.05)

        refused = caller.place(table=table, lane="lane-a")
        taken = caller.place(table=table, lane="lane-b")

        assert refused.refusal is not None, refused.describe()
        assert refused.refusal.value == "lane_cap"
        assert "lane lane-a holds 1 test place" in refused.detail
        assert taken.placed, taken.describe()

        work.release.set()
        await asyncio.wait_for(sent, timeout=10)
        await host.drain()
        freed = await host.advertise_once()
        assert freed is not None
        assert not [t for t in freed.tools if t.startswith("lane-units:")]
    finally:
        work.release.set()
        sent.cancel()
        await caller.stop()
        await host.stop()
        await bus.close()


async def test_the_settings_command_stores_the_number_placement_reads() -> None:
    handler, bus, _ = build({})
    document = {"admit": dict(ADMIT_LIMITS)}
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "node_host_capability_compute",
                "key": "document",
                "value": document,
                "actor": ACTOR,
            }
        )
    )
    _key, raw = bus.on(result.loaded_topic)[-1]
    assert raw
    one_key = ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": "node_host_capability_compute",
            "key": "admit.max_units_per_lane",
            "value": CAP,
            "actor": ACTOR,
        }
    )
    stored = await handler.handle(one_key)
    assert stored.loaded_topic == result.loaded_topic
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(one_key.model_copy(update={"value": 0}))
