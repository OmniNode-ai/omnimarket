# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28225 -- the direct placer judges a host by the shared admission limits, not a load number of its own.

The host readings are recorded ones from the 2026-12-23 replay of real placement work; each test names its item.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.admit_bars_overlay import (
    contract_admit_defaults,
    load_admit_bars,
)
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_host_capacity_probe_request import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    LocalHostReader,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 15, 31, 24, tzinfo=UTC)
GIB = 1024**3
PLACED = 237


def _ad(
    host: str,
    *,
    cores: int,
    load1: float,
    free_gb: float,
    cpu_psi: float | None = None,
    io_psi: float | None = None,
    swap_out: float | None = None,
) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=cores,
        load1=load1,
        mem_available_bytes=int(free_gb * GIB),
        tools=["git", "uv"],
        advertised_at=NOW,
        cadence_seconds=10,
        cpu_psi_avg60=cpu_psi,
        io_psi_avg60=io_psi,
        swap_out_kb_s=swap_out,
    )


def _place(
    *ads: ModelHostCapacityAdvertisement,
    environ: dict[str, str] | None = None,
    min_free_gb: float | None = None,
    **request: object,
) -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(
            ModelLabHostRow(
                name=ad.host_name, target=ad.host_name, min_free_gb=min_free_gb
            )
            for ad in ads
        )
    )
    placer = HandlerLabPoolPlace(environ=environ or {}, down_hosts=lambda: ())
    return placer.handle(
        ModelLabPoolPlaceRequest.model_validate(
            {"advertisements": ads, "evaluated_at": NOW, "table": table, **request}
        )
    )


def test_shared_admission_limits_place_a_recorded_falsely_refused_item() -> None:
    """lw-ffbe0a6858744dcc: 1.28 per core, 25 GB free; the unit ran on the host and finished."""
    result = _place(_ad("worker-f", cores=32, load1=40.96, free_gb=25.0))
    assert result.decision is EnumPlacementDecision.PLACED
    assert result.host_name == "worker-f"


def test_shared_admission_limits_refuse_a_host_over_the_load_bar() -> None:
    """runs.jsonl:1915: load1 116.16 on 32 cores with no pressure reading."""
    result = _place(_ad("worker-e", cores=32, load1=116.16, free_gb=25.8))
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY
    assert result.verdicts[0].reason == "over the 1.50 load/core bar"


def test_shared_admission_limits_judge_a_pressure_reading_before_load_per_core() -> (
    None
):
    """refusal-09: 2.21 per core with both pressures under their bars is admitted; an IO pressure of 62.7 is refused."""
    admitted = _ad(
        "worker-e", cores=32, load1=70.8, free_gb=21.5, cpu_psi=38.39, io_psi=17.72
    )
    pressed = _ad(
        "worker-f", cores=32, load1=39.6, free_gb=40.0, cpu_psi=29.3, io_psi=62.7
    )
    result = _place(admitted, pressed)
    assert result.host_name == "worker-e"
    reasons = {v.host_name: v.reason for v in result.verdicts}
    assert reasons["worker-f"] == "PRESSURE-OVER-BAR: IO pressure 62.7% > 40%"


def test_shared_admission_limits_refuse_cpu_pressure_below_the_load_bar() -> None:
    """refusal-06: 0.89 per core and a CPU pressure of 70.4."""
    result = _place(
        _ad("worker-a", cores=80, load1=71.2, free_gb=253.7, cpu_psi=70.4, io_psi=1.7)
    )
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY
    assert result.verdicts[0].reason == "PRESSURE-OVER-BAR: CPU pressure 70.4% > 60%"


def test_shared_admission_limits_keep_a_lane_memory_cap_and_headroom_free() -> None:
    """The recorded 6.0 GB free host is refused; the floor is one lane's memory cap plus the declared headroom."""
    short = _place(_ad("worker-c", cores=4, load1=0.04, free_gb=6.0))
    assert short.verdicts[0].reason == "short of free memory"
    assert _place(_ad("worker-c", cores=4, load1=0.04, free_gb=11.0)).placed
    own_bar = _place(_ad("worker-c", cores=4, load1=0.04, free_gb=6.0), min_free_gb=4.0)
    assert own_bar.placed


def test_shared_admission_limits_refuse_a_host_that_is_paging() -> None:
    """refusal-09's swap-out reading is under the bar; one over it is refused."""
    assert _place(_ad("worker-e", cores=32, load1=1, free_gb=64, swap_out=50736)).placed
    paging = _place(_ad("worker-e", cores=32, load1=1, free_gb=64, swap_out=150000))
    assert paging.verdicts[0].reason == "swap-out 150000 KB/s > 100000 KB/s"


def test_shared_admission_limits_leave_a_callers_own_bars_as_before() -> None:
    """A stated load bar and memory floor judge alone, and the limits are not read."""
    ad = _ad("worker-e", cores=32, load1=40.96, free_gb=6.0, cpu_psi=1.0, io_psi=90.0)

    def unread() -> None:
        raise AssertionError("the shared limits must not be read")

    table = ModelLabHostsTable(
        hosts=(ModelLabHostRow(name="worker-e", target="worker-e"),)
    )
    placer = HandlerLabPoolPlace(
        environ={},
        down_hosts=lambda: (),
        bars_source=unread,  # type: ignore[arg-type]
    )
    results = [
        placer.handle(
            ModelLabPoolPlaceRequest(
                advertisements=(ad,),
                evaluated_at=NOW,
                table=table,
                max_load_per_core=bar,
                min_free_bytes=0,
            )
        )
        for bar in (0.75, 1_000_000.0)
    ]
    assert results[0].verdicts[0].reason == "over the 0.75 load/core bar"
    assert results[1].placed


class _Store:
    """A settings store holding one document for the limits' overlay id."""

    def __init__(self, document: object) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "node_host_capability_compute"
        if isinstance(self.document, Exception):
            raise self.document
        return {"document": self.document}


def _place_with_store(
    store: _Store, ad: ModelHostCapacityAdvertisement
) -> ModelPlacement:
    placer = HandlerLabPoolPlace(
        environ={},
        down_hosts=lambda: (),
        bars_source=lambda environ: load_admit_bars(environ, store=store),  # type: ignore[arg-type]
    )
    table = ModelLabHostsTable(
        hosts=(ModelLabHostRow(name=ad.host_name, target=ad.host_name),)
    )
    return placer.handle(
        ModelLabPoolPlaceRequest(advertisements=(ad,), evaluated_at=NOW, table=table)
    )


def test_shared_admission_limits_take_the_stored_override() -> None:
    """A key of the stored document replaces its contract default; a key it lacks keeps the default."""
    store = _Store({"admit": {"max_load_per_core": 1.0, "max_cpu_c": 80.0}})
    bars = load_admit_bars({}, store=store)  # type: ignore[arg-type]
    assert bars.max_load_per_core == 1.0
    assert bars.max_cpu_psi == contract_admit_defaults()["max_cpu_psi"]
    result = _place_with_store(
        store, _ad("worker-f", cores=32, load1=40.96, free_gb=25.0)
    )
    assert result.verdicts[0].reason == "over the 1.00 load/core bar"


@pytest.mark.parametrize(
    "document",
    [{"admit": {"max_load_per_core": -1}}, ConnectionError("no answer")],
    ids=["invalid", "unanswered"],
)
def test_shared_admission_limits_unreadable_is_could_not_check(
    document: object,
) -> None:
    result = _place_with_store(
        _Store(document), _ad("worker-f", cores=32, load1=1, free_gb=64)
    )
    assert result.refusal is EnumRefusalReason.COULD_NOT_CHECK
    assert "the shared admission limits could not be read" in result.detail


def test_shared_admission_limits_judge_this_hosts_real_capacity_reading(
    tmp_path: Path,
) -> None:
    """The advertising effect reads the host this runs on; the placer's answer is the shared rule over that reading."""
    ad = HandlerHostCapacityAdvertiseEffect(
        LocalHostReader(),
        run_root=lambda: tmp_path / "runs",
        registry_root=lambda: None,
        watermark=lambda _: (),
    ).handle(ModelHostCapacityProbeRequest(host_name="probe"))
    ad = ad.model_copy(update={"capacity_refusal": "", "tools": []})
    bars = load_admit_bars({})
    pressures = (ad.cpu_psi_avg60, ad.io_psi_avg60)
    over_pressure = any(
        have is not None and have > bar
        for have, bar in zip(
            pressures, (bars.max_cpu_psi, bars.max_io_psi), strict=True
        )
    )
    over_load = None in pressures and ad.load_per_core > bars.max_load_per_core
    short = ad.mem_available_bytes < (8 + bars.headroom_gb) * GIB
    paging = (ad.swap_out_kb_s or 0.0) > bars.max_swap_out_kb_s

    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="probe", target="probe"),))
    result = HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(ad,), evaluated_at=ad.advertised_at, table=table
        )
    )

    assert result.placed is not (over_pressure or over_load or short or paging), (
        result.describe()
    )


FIXTURE = Path(__file__).parents[2] / "fixtures" / "lab_placement"
RECORDED = json.loads(
    (FIXTURE / "recorded_items_omn28225.json").read_text(encoding="utf-8")
)["items"]
#: The host table columns that decide these items: the hosts the recorded table left out, and its own bars.
TABLE_COLUMNS: dict[str, dict[str, object]] = {
    "worker-d": {"available": False},
    "worker-f": {"max_cpu_c": 80.0},
    "worker-g": {"available": False},
    "worker-c": {"available": False},
}


def _recorded_placement(item: dict[str, object]) -> tuple[ModelPlacement, dict]:
    ads, readings = [], {}
    for host, per_core, free_gb, *rest in item["ads"]:  # type: ignore[attr-defined]
        extra = rest[0] if rest else {}
        readings[host] = (per_core, free_gb)
        ads.append(
            ModelHostCapacityAdvertisement(
                host_name=host,
                cores=10_000,
                load1=per_core * 10_000,
                mem_available_bytes=int(free_gb * GIB),
                tools=sorted(
                    set(item["need"]) - set(extra.get("lacks", ()))  # type: ignore[arg-type]
                )
                + extra.get("marks", []),
                running_units=1 if extra.get("full") else 0,
                advertised_at=NOW - timedelta(seconds=extra.get("age", 0)),
                cadence_seconds=10,
                capacity_refusal=extra.get("refusal", ""),
                max_units=1,
            )
        )
    table = ModelLabHostsTable(
        hosts=tuple(
            ModelLabHostRow.model_validate(
                {
                    "name": ad.host_name,
                    "target": ad.host_name,
                    **TABLE_COLUMNS.get(ad.host_name, {}),
                }
            )
            for ad in ads
        )
    )
    result = HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=tuple(ads),
            evaluated_at=NOW,
            table=table,
            need_tools=tuple(item["need"]),  # type: ignore[arg-type]
        )
    )
    return result, readings


def test_shared_admission_limits_replay_of_the_recorded_items() -> None:
    """283 recorded items with a capacity reading: no chosen host is over a shared limit, and none the old answer placed
    is lost or moved. One item got worse: refusal-09, refused before for load, now goes to the host whose test
    environment read out of date when the request does not state that need."""
    limits = contract_admit_defaults()
    placed, over, lost, worse = 0, [], [], []
    for index, item in enumerate(RECORDED):
        result, readings = _recorded_placement(item)
        if item["base"] and result.host_name != item["base"]:
            lost.append((index, item["base"], result.host_name))
        if not result.placed:
            continue
        placed += 1
        if not item["base"] and result.host_name == item.get("environment_stale"):
            worse.append(item["item"])
        per_core, free_gb = readings[result.host_name]
        if (
            per_core > limits["max_load_per_core"]
            or free_gb < 8 + limits["headroom_gb"]
        ):
            over.append((index, result.host_name, per_core, free_gb))

    assert len(RECORDED) == 283
    assert over == []
    assert lost == []
    assert worse == ["refusal-09"]
    assert placed == PLACED
