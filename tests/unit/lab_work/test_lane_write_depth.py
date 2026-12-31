# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replay a measured fault and place work against per-drive Linux counters."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.admit_bars_overlay import (
    AdmitLimitsUnreadError,
    load_admit_bars,
)
from omnimarket.handlers.host_capacity_overlay import load_host_capacity_limits
from omnimarket.handlers.node_overlay_reader import NodeOverlayNotFoundError
from omnimarket.models.model_host_capacity import ModelHostCapacityBars
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_host_capacity_probe_request import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.models.model_lab_place_admission import (
    ModelNodeLabPlaceAdmissionRequest,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerLabPoolPlace,
    HandlerNodeLabPlaceAdmission,
)
from omnimarket.nodes.node_lab_placement_compute.models import (
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    HostReading,
    LocalHostReader,
)
from tests.helpers.admit_limits import ADMIT_LIMITS

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("host_capacity_overlay")]

NOW = datetime(2026, 12, 30, tzinfo=UTC)
PROBE = ModelHostCapacityProbeRequest(
    host_name="worker-a", max_units=2, cadence_seconds=10
)


def test_retained_fault_payload_and_placement_rule() -> None:
    # body_chmod_AB, regular files only. Logical sizes of the base, A and B
    # stages, five private environments and the remaining artifacts.
    entries = (
        (5275, 223244749),
        (5275, 223244751),
        (5275, 223244751),
        (3435, 72118176),
        (82, 7001221),
    )
    files, sizes = zip(*entries, strict=True)
    assert sum(files) == 19342
    assert sum(sizes) == 748853648
    contract = Path(__file__).parents[3] / "contracts/OMN-28824.yaml"
    assert contract.is_file()
    summary = yaml.safe_load(contract.read_text())["summary"]
    assert f"{sum(sizes):,}" in summary
    assert f"{sum(files):,}" in summary
    assert "handler_host_capacity.py" in summary


def test_store_owns_the_write_limit() -> None:
    original = load_admit_bars({}).model_dump()
    assert original.get("max_lane_write_depth") == ADMIT_LIMITS["max_lane_write_depth"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "omnimarket.handlers.admit_bars_overlay._snapshot_document",
            lambda: {"admit": {**ADMIT_LIMITS, "max_lane_write_depth": 7.25}},
        )
        limits = load_host_capacity_limits()
        assert limits.max_lane_write_depth == 7.25


class _Reader:
    def __init__(self, total: int | None) -> None:
        self.total = total

    def read(self, tools: list[str]) -> HostReading:
        return HostReading(
            cores=32,
            load1=0.5,
            mem_available_bytes=48 * 1024**3,
            mem_total_bytes=self.total,
            tools=(),
            cpu_psi_avg60=1.0,
            io_psi_avg60=1.0,
            swap_in_kb_s=0.0,
            swap_out_kb_s=0.0,
        )


def _place(
    ad: ModelHostCapacityAdvertisement, *, pinned: bool = False
) -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=(ModelLabHostRow(name=ad.host_name, target=ad.host_name),)
    )
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(ad,),
            evaluated_at=NOW,
            table=table,
            only_host=ad.host_name if pinned else None,
            max_load_per_core=1000 if pinned else None,
            min_free_bytes=0 if pinned else None,
        )
    )


def _drive(root: Path, name: str, write_ms: int, writes: int = 0) -> None:
    # Make read time, total in-flight and busy time all large. Only write
    # milliseconds and the second count in inflight measure writes.
    drive = root / name
    (drive / "stat").write_text(f"1 0 2 900000 3 0 4 {write_ms} 500 888888 999999\n")
    (drive / "inflight").write_text(f"500 {writes}\n")


class _Disks:
    """The runs mount is a partition of a different disk from its parent."""

    def __init__(self, root: Path, *, queue_size: int = 256) -> None:
        self.root = root
        self.work = root / "work"
        self.time = 1.0
        self.run_dev: int | None = os.makedev(8, 17)
        for name in ("parent", "lane", "other"):
            (root / name / "queue").mkdir(parents=True)
            (root / name / "queue/nr_requests").write_text(f"{queue_size}\n")
            _drive(root, name, 0)
        partition = root / "lane" / "part"
        partition.mkdir()
        (partition / "partition").write_text("1\n")
        for minor, target in (
            (0, "parent"),
            (16, "lane"),
            (17, "lane/part"),
            (32, "other"),
        ):
            (root / f"8:{minor}").symlink_to(root / target)

    def device(self, path: Path) -> int | None:
        return self.run_dev if path == self.work / "runs" else os.makedev(8, 0)

    def advertiser(
        self, *, total: int | None = 64 * 1024**3, overlay: bool = True
    ) -> HandlerHostCapacityAdvertiseEffect:

        def limits() -> ModelHostCapacityBars:
            if not overlay:
                raise NodeOverlayNotFoundError("host_capacity: not configured")
            return load_host_capacity_limits()

        return HandlerHostCapacityAdvertiseEffect(
            _Reader(total),
            now=lambda: NOW,
            limits=limits,
            watermark=lambda _: (),
            registry_root=lambda: None,
            work_root=lambda: self.work,
            run_root=lambda: self.work / "runs",
            device_of=self.device,
            block_root=self.root,
            monotonic=lambda: self.time,
        )


@pytest.mark.parametrize(
    ("total", "overlay"), [(64 * 1024**3, True), (None, True), (64 * 1024**3, False)]
)
def test_advertise_and_place_on_nested_run_drive(
    tmp_path: Path, total: int | None, overlay: bool
) -> None:
    disks = _Disks(tmp_path)
    handler = disks.advertiser(total=total, overlay=overlay)
    first = handler.handle(PROBE)
    assert "second write sample" in first.capacity_refusal
    assert not _place(first, pinned=True).placed
    bar = ADMIT_LIMITS["max_lane_write_depth"]
    disks.time += 2
    _drive(tmp_path, "lane", int(bar * 2000))
    _drive(tmp_path, "other", 900000)
    equal = handler.handle(PROBE)
    assert not equal.capacity_refusal
    assert _place(equal).placed
    disks.time += 2
    _drive(tmp_path, "lane", int(bar * 4000) + 1)
    ad = ModelHostCapacityAdvertisement.model_validate_json(
        handler.handle(PROBE).model_dump_json()
    )
    assert "write depth" in ad.capacity_refusal
    assert "worker-a lane" in ad.capacity_refusal
    assert "over 2s" in ad.capacity_refusal
    assert f"> {bar:g}" in ad.capacity_refusal
    assert "free=0" in ad.slot_cap_record
    for pinned in (False, True):
        result = _place(ad, pinned=pinned)
        assert not result.placed
        assert ad.capacity_refusal in result.verdicts[0].reason
    gate = HandlerNodeLabPlaceAdmission()
    request = ModelNodeLabPlaceAdmissionRequest(
        asks_start_now=True,
        kept="none",
        token_is_this_process=True,
        places_taken=0,
        max_units=2,
        published=True,
        published_max_units=ad.max_units,
        published_refusal=ad.capacity_refusal,
    )
    assert gate.handle(request).verdict.value == "refuse_taken"
    assert (
        gate.handle(request.model_copy(update={"published_refusal": ""})).verdict.value
        == "pass"
    )
    disks.time += 2
    assert _place(handler.handle(PROBE)).placed


@pytest.mark.parametrize("bad", [None, 0, -1, True, float("nan"), float("inf")])
def test_invalid_or_missing_limit_refuses_by_name(bad: object) -> None:
    values: dict[str, object] = dict(ADMIT_LIMITS)
    key = "max_lane_write_depth"
    if bad is None:
        del values[key]
    else:
        values[key] = bad
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "omnimarket.handlers.admit_bars_overlay._snapshot_document",
            lambda: {"admit": values},
        )
        with pytest.raises(AdmitLimitsUnreadError) as caught:
            load_admit_bars({})
    assert caught.value.keys == ("admit.max_lane_write_depth",)


def test_setting_is_declared_and_the_existing_numeric_guard_rejects_defaults(
    tmp_path: Path,
) -> None:
    from omnimarket.handlers.overlay_store.store_address_check import (
        find_limit_findings,
    )
    from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
        load_settable_settings,
    )

    nodes = Path(__file__).parents[3] / "src/omnimarket/nodes"
    overlay = "node_host_capability_compute"
    key = "admit.max_lane_write_depth"
    settings = yaml.safe_load((nodes / overlay / "contract.yaml").read_text())[
        "settings"
    ]
    assert set(settings["keys"][key]) == {"type", "unit", "meaning"}
    declared = yaml.safe_load(
        (nodes / "node_overlay_setting_set_effect/contract.yaml").read_text()
    )
    (spec,) = (
        s
        for s in load_settable_settings(declared)
        if s.overlay_id == overlay and s.key == key
    )
    assert spec.path == "admit/max_lane_write_depth"
    surface = tmp_path / "surface"
    surface.mkdir()
    planted = surface / "limit.yaml"
    planted.write_text(f"{key}: 123\n")
    assert [finding.kind for finding in find_limit_findings(surface)] == ["limit-value"]
    planted.write_text(f"{key}: {{type: float}}\n")
    assert not find_limit_findings(surface)


def test_persistent_writes_refuse_a_stall_but_not_a_single_burst(
    tmp_path: Path,
) -> None:
    disks = _Disks(tmp_path)
    handler = disks.advertiser()
    _drive(tmp_path, "lane", write_ms=500, writes=0)
    handler.handle(PROBE)
    disks.time += 6
    _drive(tmp_path, "lane", write_ms=500, writes=200)
    assert _place(handler.handle(PROBE)).placed
    disks.time += 6
    _drive(tmp_path, "lane", write_ms=500, writes=50)
    ad = handler.handle(PROBE)
    assert "write depth 50" in ad.capacity_refusal
    assert not _place(ad).placed
    disks.time += 6
    _drive(tmp_path, "lane", write_ms=500, writes=0)
    assert _place(handler.handle(PROBE)).placed


def test_mapped_volume_samples_each_backing_drive_once(tmp_path: Path) -> None:
    disks = _Disks(tmp_path, queue_size=64)
    mapped = tmp_path / "mapped"
    (mapped / "slaves").mkdir(parents=True)
    _drive(tmp_path, "mapped", 0)  # Counters but no queue of its own.
    (mapped / "slaves/first").symlink_to(tmp_path / "lane/part")
    (mapped / "slaves/second").symlink_to(tmp_path / "parent")
    (tmp_path / "253:0").symlink_to(mapped)
    disks.run_dev = os.makedev(253, 0)
    handler = disks.advertiser()
    first = handler.handle(PROBE)
    assert "second write sample" in first.capacity_refusal
    disks.time += 1
    _drive(tmp_path, "lane", 10000)
    ad = handler.handle(PROBE)
    assert ad.slot_cap_record.count("write_sample=parent:") == 1
    assert "lane write depth 10" in ad.capacity_refusal
    assert not _place(ad).placed


@pytest.mark.parametrize("added_ms", [205482905, 64001])
def test_counter_jump_is_named_and_dropped_for_one_window(
    tmp_path: Path, added_ms: int
) -> None:
    disks = _Disks(tmp_path, queue_size=64)
    disks.run_dev = os.makedev(8, 0)  # All folders share one drive.
    handler = disks.advertiser()
    _drive(tmp_path, "parent", 123)
    handler.handle(PROBE)
    disks.time += 1
    _drive(tmp_path, "parent", 123 + added_ms)
    jump = handler.handle(PROBE)
    assert "write_drop=parent:counter_jump" in jump.slot_cap_record
    assert f"delta_ms={added_ms}" in jump.slot_cap_record
    assert "write_depth=" not in jump.slot_cap_record
    assert not jump.capacity_refusal
    assert _place(jump, pinned=True).placed

    # Rebase on the new cumulative value. Exactly full is possible.
    disks.time += 1
    _drive(tmp_path, "parent", 123 + added_ms + 64000)
    full = handler.handle(PROBE)
    assert "parent write depth 64" in full.capacity_refusal
    assert "write_drop=" not in full.slot_cap_record
    assert not _place(full).placed


@pytest.mark.parametrize("jump_first", [True, False])
async def test_publisher_drops_a_jump_hidden_by_a_long_beat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jump_first: bool
) -> None:
    import asyncio

    from omnimarket.nodes.node_lab_work_unit_effect.handlers import HostAdvertiser

    disks = _Disks(tmp_path, queue_size=1023)
    for index in range(32):
        (tmp_path / "lane/mq" / str(index)).mkdir(parents=True)
    handler = disks.advertiser()
    publisher = HostAdvertiser(PROBE.host_name, clock=lambda: disks.time)
    # The full delta fits in ten seconds, but one half exceeds 32,736 slots.
    start, end = 3862956986, 4074681629
    middle = 4074660299 if jump_first else start + 21330
    _drive(tmp_path, "lane", start)
    handler.handle(PROBE)
    delays: list[float] = []

    async def advance(seconds: float) -> None:
        delays.append(seconds)
        disks.time += seconds
        _drive(tmp_path, "lane", middle if len(delays) == 1 else end)

    monkeypatch.setattr(asyncio, "sleep", advance)
    await publisher.wait_for_beat(handler, PROBE.cadence_seconds)
    ad = handler.handle(PROBE)
    assert delays == [5, 5]
    assert "write_drop=lane:counter_jump" in ad.slot_cap_record
    assert "delta_ms=211703313" in ad.slot_cap_record
    assert "write_sample=lane:" not in ad.slot_cap_record
    assert _place(ad, pinned=True).placed

    # The midpoint checks plausibility only. Judge a real load over the full beat.
    await publisher.wait_for_beat(handler, PROBE.cadence_seconds)
    _drive(tmp_path, "lane", end + 100000)
    good = handler.handle(PROBE)
    assert "lane write depth 10" in good.capacity_refusal
    assert "over 10s" in good.capacity_refusal
    assert "write_drop=" not in good.slot_cap_record


async def test_unread_midpoint_refuses_one_beat_then_publisher_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from unittest.mock import Mock

    from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

    from omnimarket.lab_work.bus import LabWorkHost
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import HostAdvertiser

    disks = _Disks(tmp_path)
    bus = EventBusInmemory(environment="local", group="write-midpoint")
    host = LabWorkHost(bus, Mock(host_name=PROBE.host_name), disks.advertiser())
    host.advertiser = HostAdvertiser(PROBE.host_name, clock=lambda: disks.time)
    received: list[ModelHostCapacityAdvertisement] = []
    publish = host.advertise_once

    async def observe() -> None:
        ad = await publish()
        assert ad is not None
        received.append(ad)
        if len(received) == 3:
            raise StopAsyncIteration

    async def advance(seconds: float) -> None:
        disks.time += seconds
        if disks.time == 1 + host.topics.cadence_seconds / 2:
            (tmp_path / "lane/stat").write_text("short")
        else:
            _drive(tmp_path, "lane", 0)

    await bus.start()
    try:
        monkeypatch.setattr(host, "advertise_once", observe)
        monkeypatch.setattr(asyncio, "sleep", advance)
        with pytest.raises(StopAsyncIteration):
            await host._beat()
    finally:
        await bus.close()
    first, failed, recovered = received
    assert "second write sample" in first.capacity_refusal
    assert "write midpoint unread" in failed.capacity_refusal
    assert not _place(failed, pinned=True).placed
    assert _place(recovered).placed


@pytest.mark.parametrize("stall", [False, True])
def test_jump_does_not_mask_other_drive_or_persistent_writes(
    tmp_path: Path, stall: bool
) -> None:
    disks = _Disks(tmp_path, queue_size=64)
    handler = disks.advertiser()
    writes = 64 if stall else 0
    _drive(tmp_path, "lane", 0, writes)
    handler.handle(PROBE)
    disks.time += 1
    _drive(tmp_path, "lane", 205482905, writes)
    _drive(tmp_path, "parent", 12000)
    ad = handler.handle(PROBE)
    assert "write_drop=lane:counter_jump" in ad.slot_cap_record
    assert "write_sample=parent:12/64" in ad.slot_cap_record
    expected = "lane write depth 64" if stall else "parent write depth 12"
    assert expected in ad.capacity_refusal
    assert not _place(ad, pinned=True).placed


def test_impossible_inflight_cannot_seed_a_stall(tmp_path: Path) -> None:
    disks = _Disks(tmp_path, queue_size=64)
    handler = disks.advertiser()
    _drive(tmp_path, "lane", 0, 50)
    handler.handle(PROBE)
    disks.time += 1
    _drive(tmp_path, "lane", 0, 65)
    bad = handler.handle(PROBE)
    assert "write_drop=lane:inflight" in bad.slot_cap_record
    assert _place(bad).placed
    disks.time += 1
    _drive(tmp_path, "lane", 0, 50)
    first = handler.handle(PROBE)
    assert _place(first).placed
    disks.time += 1
    stalled = handler.handle(PROBE)
    assert "lane write depth 50" in stalled.capacity_refusal


def test_queue_size_counts_hardware_queues_and_elapsed_time(tmp_path: Path) -> None:
    disks = _Disks(tmp_path, queue_size=64)
    for name in ("0", "1"):
        (tmp_path / "lane/mq" / name).mkdir(parents=True)
    handler = disks.advertiser()
    handler.handle(PROBE)
    disks.time += 0.5
    _drive(tmp_path, "lane", 64000)
    full = handler.handle(PROBE)
    assert "lane write depth 128" in full.capacity_refusal
    assert "write_sample=lane:128/128" in full.slot_cap_record
    disks.time += 0.5
    _drive(tmp_path, "lane", 128001)
    jump = handler.handle(PROBE)
    assert "write_drop=lane:counter_jump" in jump.slot_cap_record
    assert _place(jump).placed


@pytest.mark.parametrize("size", ["", "garbled", "0", "-1"])
def test_unreadable_queue_size_refuses_by_name(tmp_path: Path, size: str) -> None:
    disks = _Disks(tmp_path)
    handler = disks.advertiser()
    handler.handle(PROBE)
    disks.time += 1
    (tmp_path / "lane/queue/nr_requests").write_text(size)
    ad = handler.handle(PROBE)
    assert "lane invalid queue/nr_requests" in ad.capacity_refusal
    assert not _place(ad, pinned=True).placed


@pytest.mark.parametrize("total", [None, 64 * 1024**3])
def test_jump_cannot_bypass_missing_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, total: int | None
) -> None:
    limits = dict(ADMIT_LIMITS)
    del limits["max_lane_write_depth"]
    monkeypatch.setattr(
        "omnimarket.handlers.admit_bars_overlay._snapshot_document",
        lambda: {"admit": limits},
    )
    disks = _Disks(tmp_path, queue_size=64)
    disks.run_dev = os.makedev(8, 0)
    handler = disks.advertiser(total=total)
    handler.handle(PROBE)
    disks.time += 1
    _drive(tmp_path, "parent", 205482905)
    ad = handler.handle(PROBE)
    assert "write_drop=parent:counter_jump" in ad.slot_cap_record
    assert "admit.max_lane_write_depth" in ad.capacity_refusal
    assert not _place(ad, pinned=True).placed


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("reset", "counter reset"),
        ("stale", "interval"),
        ("zero", "interval"),
        ("backward", "interval"),
        ("change", "devices changed"),
    ],
)
def test_invalid_readings_reject_then_recover(
    tmp_path: Path, fault: str, reason: str
) -> None:
    disks = _Disks(tmp_path)
    handler = disks.advertiser()
    _drive(tmp_path, "lane", write_ms=2000)
    handler.handle(PROBE)
    disks.time += {"stale": 21, "zero": 0, "backward": -1}.get(fault, 2)
    if fault == "reset":
        _drive(tmp_path, "lane", write_ms=500)
    if fault == "change":
        disks.run_dev = os.makedev(8, 32)
    ad = handler.handle(PROBE)
    assert reason in ad.capacity_refusal
    assert not _place(ad, pinned=True).placed
    disks.time += 2
    assert _place(handler.handle(PROBE)).placed


@pytest.mark.parametrize(
    "fault",
    [
        "device",
        "missing",
        "short",
        "short_inflight",
        "negative",
        "negative_ms",
        "garbled",
    ],
)
def test_failed_read_cannot_reuse_an_old_sample(tmp_path: Path, fault: str) -> None:
    disks = _Disks(tmp_path)
    handler = disks.advertiser()
    handler.handle(PROBE)
    disks.time += 2
    if fault == "device":
        disks.run_dev = None
    elif fault == "missing":
        disks.run_dev = os.makedev(8, 99)
    elif fault == "short":
        (tmp_path / "lane/stat").write_text("1 2 3\n")
    elif fault == "short_inflight":
        (tmp_path / "lane/inflight").write_text("1 2 3\n")
    elif fault == "negative_ms":
        _drive(tmp_path, "lane", write_ms=-1)
    elif fault == "negative":
        _drive(tmp_path, "lane", 0, writes=-1)
    else:
        (tmp_path / "lane/inflight").write_text("0 unread\n")
    ad = handler.handle(PROBE)
    assert "write depth unread" in ad.capacity_refusal
    assert not _place(ad, pinned=True).placed
    disks.time += 2
    disks.run_dev = os.makedev(8, 17)
    _drive(tmp_path, "lane", 0)
    assert "second write sample" in handler.handle(PROBE).capacity_refusal
    disks.time += 2
    assert _place(handler.handle(PROBE)).placed


@pytest.mark.parametrize("total", [None, 64 * 1024**3])
def test_store_change_rejudges_the_same_measured_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, total: int | None
) -> None:
    limits = dict(ADMIT_LIMITS)
    monkeypatch.setattr(
        "omnimarket.handlers.admit_bars_overlay._snapshot_document",
        lambda: {"admit": limits},
    )
    disks = _Disks(tmp_path)
    handler = disks.advertiser(total=total)
    handler.handle(PROBE)
    for t, bar, allowed in ((1, 4, False), (2, 6, True)):
        limits["max_lane_write_depth"] = bar
        disks.time += 2
        _drive(tmp_path, "parent", write_ms=10000 * t)
        ad = handler.handle(PROBE)
        assert _place(ad, pinned=True).placed is allowed
        if not allowed:
            assert "parent write depth 5" in ad.capacity_refusal
    del limits["max_lane_write_depth"]
    disks.time += 2
    refused = handler.handle(PROBE)
    assert "admit.max_lane_write_depth" in refused.capacity_refusal
    assert not _place(refused, pinned=True).placed


def test_local_reader_records_complete_beats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
        handler_host_capacity_advertise_effect as effect,
    )

    disks = _Disks(tmp_path)
    reader = _Reader(64 * 1024**3)
    monkeypatch.setattr(effect, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        LocalHostReader, "read", lambda _self, tools: reader.read(tools)
    )
    monkeypatch.setattr(effect, "_SYS_BLOCK", tmp_path)
    handler = HandlerHostCapacityAdvertiseEffect(
        now=lambda: NOW,
        watermark=lambda _: (),
        registry_root=lambda: None,
        work_root=lambda: disks.work,
        run_root=lambda: disks.work / "runs",
        device_of=disks.device,
        monotonic=lambda: disks.time,
    )
    assert "second write sample" in handler.handle(PROBE).capacity_refusal
    bar = ADMIT_LIMITS["max_lane_write_depth"]
    disks.time += 2
    _drive(tmp_path, "lane", int(bar * 2000))
    equal = handler.handle(PROBE)
    assert _place(equal).placed
    assert "write_device=lane" in equal.slot_cap_record
    assert f"write_depth={bar:g}" in equal.slot_cap_record
    assert "write_window_s=2" in equal.slot_cap_record
    disks.time += 2
    _drive(tmp_path, "lane", int(bar * 4000) + 1)
    assert not _place(handler.handle(PROBE)).placed


async def test_bus_carries_write_refusal(tmp_path: Path) -> None:
    from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

    from omnimarket.lab_work.bus import LabWorkCaller
    from omnimarket.nodes.node_lab_work_unit_effect.handlers import HostAdvertiser

    disks = _Disks(tmp_path)
    handler = disks.advertiser()
    handler.handle(PROBE)
    disks.time += 2.00084
    _drive(tmp_path, "lane", 275069)
    ad = handler.handle(PROBE)
    bus = EventBusInmemory(environment="local", group="lane-writes")
    await bus.start()
    caller = LabWorkCaller(
        bus,
        now=lambda: NOW,
        placer=HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()),
    )
    try:
        await caller.start()
        assert await HostAdvertiser(ad.host_name).publish(
            bus, caller.topics.capacity, ad
        )
        (received,) = caller.advertisements()
        assert "lane write depth " in received.capacity_refusal
        measured = received.capacity_refusal.split("write depth ")[1].split()[0]
        assert float(measured) == pytest.approx(275069 / 2000.84)
        assert received.capacity_refusal == ad.capacity_refusal
        table = ModelLabHostsTable(
            hosts=(ModelLabHostRow(name=ad.host_name, target=ad.host_name),)
        )
        result = caller.place(
            table=table,
            only_host=ad.host_name,
            max_load_per_core=1000.0,
            min_free_bytes=0,
        )
        assert not result.placed
        assert received.capacity_refusal in result.verdicts[0].reason
    finally:
        await caller.stop()
        await bus.close()
