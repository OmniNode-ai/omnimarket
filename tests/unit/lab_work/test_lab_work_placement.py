# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20105 -- placement of a lab work unit from capacity advertisements."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.models import (
    ModelHostCapacityAdvertisement,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 9, 29, 18, 0, 0, tzinfo=UTC)
GB = 1024**3
#: A load bar the caller states itself; the shared admission limits are tested beside this file (OMN-28225).
STATED_BAR = 0.75


def _ad(
    host: str,
    load1: float,
    cores: int,
    *,
    free_gb: float = 32,
    age: float = 1,
    tools: tuple[str, ...] = ("git", "uv"),
    running: int = 0,
    max_units: int = 1,
    penalty: float = 0.0,
) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=cores,
        load1=load1,
        mem_available_bytes=int(free_gb * GB),
        tools=list(tools),
        running_units=running,
        max_units=max_units,
        rank_penalty=penalty,
        advertised_at=NOW - timedelta(seconds=age),
        cadence_seconds=10,
    )


def _place(
    ads: list[ModelHostCapacityAdvertisement],
    *,
    evaluated_at: datetime,
    max_load_per_core: float = STATED_BAR,
    need_tools: tuple[str, ...] = (),
    only_host: str | None = None,
    strict_host: bool = False,
) -> ModelPlacement:
    """Placement with a host table that lets every advertising host take the unit; the host
    table's own rules are tested in test_lab_work_host_table.py."""
    table = ModelLabHostsTable(
        hosts=tuple(
            ModelLabHostRow(name=name, target=name)
            for name in sorted({ad.host_name for ad in ads} or {"h105"})
        )
    )
    return HandlerLabPoolPlace(environ={}).handle(
        ModelLabPoolPlaceRequest(
            advertisements=tuple(ads),
            evaluated_at=evaluated_at,
            table=table,
            max_load_per_core=max_load_per_core,
            need_tools=need_tools,
            only_host=only_host,
            strict_host=strict_host,
        )
    )


def test_placement_picks_lowest_load_per_core_under_the_bar() -> None:
    ads = [
        _ad("h200", 63.5, 24),
        _ad("h202", 2.3, 32),
        _ad("h105", 2.2, 10),
        _ad("h201", 47.5, 32),
    ]
    result = _place(ads, evaluated_at=NOW)
    assert result.decision is EnumPlacementDecision.PLACED
    assert result.host_name == "h202"  # 0.07/core beats h105's 0.22
    reasons = {v.host_name: v.reason for v in result.verdicts}
    assert "over the 0.75 load/core bar" in reasons["h200"]
    assert "over the 0.75 load/core bar" in reasons["h201"]


def test_placement_puts_work_on_the_mac_when_its_load_is_low_enough() -> None:
    """Operator ruling 2026-09-29: the launching Mac is eligible under the bar."""
    ads = [_ad("h200", 2.0, 24), _ad("h105", 4.0, 10)]
    assert _place(ads, evaluated_at=NOW).host_name == "h200"


def test_placement_staleness_is_checked_before_headroom() -> None:
    ads = [_ad("h202", 0.1, 32, age=25), _ad("h105", 5.0, 10)]
    result = _place(ads, evaluated_at=NOW)
    assert result.host_name == "h105"
    stale = next(v for v in result.verdicts if v.host_name == "h202")
    assert stale.reason.startswith("stale")


def test_placement_refuses_a_future_dated_advertisement() -> None:
    result = _place([_ad("h202", 0.1, 32, age=-60)], evaluated_at=NOW)
    assert result.refusal is EnumRefusalReason.COULD_NOT_CHECK


def test_placement_could_not_check_is_distinct_from_over_capacity() -> None:
    nothing = _place([], evaluated_at=NOW)
    all_stale = _place([_ad("h202", 0.1, 32, age=100)], evaluated_at=NOW)
    busy = _place([_ad("h200", 70, 24), _ad("h201", 48, 32)], evaluated_at=NOW)
    assert nothing.refusal is EnumRefusalReason.COULD_NOT_CHECK
    assert all_stale.refusal is EnumRefusalReason.COULD_NOT_CHECK
    assert busy.refusal is EnumRefusalReason.OVER_CAPACITY
    assert busy.decision is EnumPlacementDecision.REFUSED


def test_placement_requires_the_tools_the_unit_needs() -> None:
    ads = [
        _ad("h202", 0.1, 32, tools=("git", "uv", "gh")),
        _ad("h105", 0.1, 10, tools=("crush",)),
    ]
    assert _place(ads, evaluated_at=NOW, need_tools=("crush",)).host_name == "h105"
    missing = _place(ads, evaluated_at=NOW, need_tools=("claude",))
    assert missing.refusal is EnumRefusalReason.MISSING_TOOLS


def test_placement_counts_running_units_and_slots() -> None:
    full = _ad("h202", 0.1, 32, running=1, max_units=1)
    assert _place([full], evaluated_at=NOW).refusal is EnumRefusalReason.OVER_CAPACITY
    assert _place([full, _ad("h105", 1.0, 10)], evaluated_at=NOW).host_name == "h105"


def test_placement_uses_the_newest_advertisement_per_host_and_is_deterministic() -> (
    None
):
    old = _ad("h202", 30.0, 32, age=5)
    new = _ad("h202", 0.5, 32, age=1)
    first = _place([old, new, _ad("h105", 3.0, 10)], evaluated_at=NOW)
    second = _place([new, _ad("h105", 3.0, 10), old], evaluated_at=NOW)
    assert first.host_name == "h202"
    assert first.model_dump_json() == second.model_dump_json()


def test_capacity_refusal_with_free_slots_falls_back_until_cleared() -> None:
    fallback = _ad("worker-b", 7, 10)
    refused = _ad("worker-a", 5, 10, age=2, max_units=2).model_copy(
        update={"capacity_refusal": "CPU pressure 65.0% > 60%"}
    )
    older = _ad("worker-a", 5, 10, age=3)
    result = _place([refused, fallback, older], evaluated_at=NOW)
    assert result.host_name == "worker-b"
    verdict = next(v for v in result.verdicts if v.host_name == "worker-a")
    assert not verdict.eligible
    assert verdict.reason == "capacity: CPU pressure 65.0% > 60%"

    clear = _ad("worker-a", 5, 10, age=1)
    assert _place([clear, fallback, refused], evaluated_at=NOW).host_name == "worker-a"


def test_placement_threshold_override_and_only_host() -> None:
    ads = [_ad("h200", 30.0, 24), _ad("h105", 2.0, 10)]
    wanted, other = (ad.host_name for ad in ads)
    assert (
        _place(ads, evaluated_at=NOW, only_host=wanted, strict_host=True).refusal
        is EnumRefusalReason.OVER_CAPACITY
    )
    moved = _place(ads, evaluated_at=NOW, only_host=wanted)
    assert (moved.host_name, moved.replaced_from) == (other, wanted)
    loose = _place(ads, evaluated_at=NOW, only_host="h200", max_load_per_core=2.0)
    assert loose.host_name == "h200"


def test_rank_penalty_ranks_last_resort_hosts_last_but_never_bars_them() -> None:
    evidence = _ad("h201", 3.2, 32, penalty=0.25)  # 0.10/core + 0.25
    idle_mac = _ad("h105", 2.0, 10)  # 0.20/core
    assert _place([evidence, idle_mac], evaluated_at=NOW).host_name == "h105"
    alone = _place([evidence], evaluated_at=NOW)
    assert alone.decision is EnumPlacementDecision.PLACED
    assert alone.host_name == "h201"


def test_placement_refuses_every_host_over_the_load_bar() -> None:
    result = _place([_ad("h202", 25, 32), _ad("h105", 8, 10)], evaluated_at=NOW)
    assert result.decision is EnumPlacementDecision.REFUSED
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY
    assert result.host_name == ""
    assert len(result.verdicts) == 2
    assert all(not verdict.eligible for verdict in result.verdicts)
    assert {verdict.reason for verdict in result.verdicts} == {
        "over the 0.75 load/core bar"
    }


@pytest.mark.parametrize("age", [20, 20.001], ids=["at-ttl", "past-ttl"])
def test_placement_capacity_ttl_boundary(age: float) -> None:
    result = _place([_ad("h202", 0, 32, age=age)], evaluated_at=NOW)
    if age == 20:
        assert result.decision is EnumPlacementDecision.PLACED
        assert result.host_name == "h202"
        assert result.verdicts[0].eligible
    else:
        assert result.decision is EnumPlacementDecision.REFUSED
        assert result.refusal is EnumRefusalReason.COULD_NOT_CHECK
        assert result.host_name == ""
        assert not result.verdicts[0].eligible
        assert result.verdicts[0].reason.startswith("stale")


def test_placement_breaks_equal_load_ties_by_more_free_memory() -> None:
    ads = [_ad("worker-a", 1, 10, free_gb=12), _ad("worker-b", 3.2, 32, free_gb=32)]
    result = _place(ads, evaluated_at=NOW)
    assert result.host_name == "worker-b"
    assert all(verdict.eligible for verdict in result.verdicts)
    assert _place(ads[::-1], evaluated_at=NOW) == result


def test_placement_breaks_equal_free_capacity_ties_by_host_name() -> None:
    ads = [_ad("h202", 3.2, 32), _ad("h105", 1, 10)]
    result = _place(ads, evaluated_at=NOW)
    assert result.host_name == "h105"
    assert all(verdict.eligible for verdict in result.verdicts)
    assert _place(ads[::-1], evaluated_at=NOW) == result


def test_placement_refuses_an_idle_host_with_zero_free_unit_slots() -> None:
    result = _place([_ad("h202", 0, 32, running=2, max_units=2)], evaluated_at=NOW)
    assert result.decision is EnumPlacementDecision.REFUSED
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY
    assert result.host_name == ""
    assert not result.verdicts[0].eligible
    assert result.verdicts[0].reason == "all 2 unit slots busy"


def test_placement_refuses_a_host_short_of_free_memory() -> None:
    result = _place([_ad("h202", 0, 32, free_gb=3)], evaluated_at=NOW)
    assert result.refusal is EnumRefusalReason.OVER_CAPACITY
    assert result.verdicts[0].reason == "short of free memory"
    assert not result.verdicts[0].eligible


def test_placement_cannot_check_a_requested_host_that_did_not_advertise() -> None:
    result = _place([_ad("h202", 0, 32)], evaluated_at=NOW, only_host="h105")
    assert result.refusal is EnumRefusalReason.COULD_NOT_CHECK
    assert result.verdicts[0].reason == "not the requested host"


def test_capacity_refusal_newest_reading_wins_in_either_order_of_arrival() -> None:
    refusal = "CPU pressure 65.0% > 60%"
    fallback = _ad("worker-b", 7, 10)
    for older, newer, expected_host in [
        (
            _ad("worker-a", 5, 10, age=2),
            _ad("worker-a", 5, 10, age=1).model_copy(
                update={"capacity_refusal": refusal}
            ),
            "worker-b",
        ),
        (
            _ad("worker-a", 5, 10, age=2).model_copy(
                update={"capacity_refusal": refusal}
            ),
            _ad("worker-a", 5, 10, age=1),
            "worker-a",
        ),
    ]:
        for worker_a_readings in ([older, newer], [newer, older]):
            result = _place([*worker_a_readings, fallback], evaluated_at=NOW)
            assert result.host_name == expected_host
            if expected_host == "worker-b":
                verdict = next(v for v in result.verdicts if v.host_name == "worker-a")
                assert verdict.reason == f"capacity: {refusal}"


def test_slot_room_from_pressure_refused_host_keeps_its_reading() -> None:
    line = "capacity host=h1 cap=1 binding=cpu psi_cpu/io=33.0/27.0 workers=1"
    busy = _ad("h1", 2.0, 32, running=1).model_copy(update={"slot_cap_record": line})
    free = _ad("h2", 2.0, 32).model_copy(update={"slot_cap_record": line})

    placement = _place([busy, free], evaluated_at=NOW)

    verdicts = {v.host_name: v for v in placement.verdicts}
    assert verdicts["h1"].reading == line
    assert verdicts["h2"].reading == ""
    only_busy = _place([busy], evaluated_at=NOW)

    assert only_busy.decision is EnumPlacementDecision.REFUSED
    assert f"reading h1: {line}" in only_busy.describe()
