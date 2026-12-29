# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane's default memory limit and its ceiling come from the settings store, per host (OMN-20199)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from importlib import import_module, resources
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers import operating_limits
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_operating_limits import ModelLaneGuardMemoryLimits
from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    handler_lab_pool_place as place,
)
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    ModelLabPoolPlaceRequest,
)
from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)
from omnimarket.nodes.node_lane_guard_unit_effect.handlers import (
    handler_lane_guard_unit as handler_module,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models import (
    EnumLaneGuardOperation,
    ModelLaneGuardUnitRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.helpers.operating_limits import LimitsStore
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

RECORD = "lane_guard_memory_limits"
GIB = 1024**3


def _row(default_gib: int, ceiling_gib: int, *names: str) -> dict[str, object]:
    return {
        "default_mem_bytes": default_gib * GIB,
        "max_mem_bytes": ceiling_gib * GIB,
        "hostnames": list(names),
        "cpu_pct": 400,
    }


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> LimitsStore:
    held = LimitsStore()
    held.records[RECORD] = {
        "hosts": {"large": _row(10, 32, "large-box"), "small": _row(8, 16)}
    }
    monkeypatch.setattr(operating_limits, "_process_store", lambda: held)
    return held


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    seen: list[list[str]] = []

    class _Spy:
        pid = 1

        def __init__(self, argv: list[str], **_: object) -> None:
            seen.append(argv)

    monkeypatch.setattr(handler_module.subprocess, "Popen", _Spy)
    return seen


def _start(
    monkeypatch: pytest.MonkeyPatch, name: str, mem_max: str | None = None
) -> Any:
    monkeypatch.setattr("socket.gethostname", lambda: name)
    # The lane cap has its own tests; a start here is admitted whatever runs on this host.
    return handler_module.HandlerLaneGuardUnit(
        cap_reader=lambda _h: sys.maxsize
    ).handle(
        ModelLaneGuardUnitRequest(
            operation=EnumLaneGuardOperation.START,
            lane="fixture",
            run_id="run-1",
            command=("true",),
            mem_max=mem_max,
        )
    )


def _flag(argv: list[str], name: str) -> int:
    return int(argv[argv.index(name) + 1])


@pytest.mark.parametrize(
    ("name", "default_gib", "ceiling_gib"),
    [("large", 10, 32), ("large-box.lan", 10, 32), ("small", 8, 16)],
)
def test_the_start_passes_the_limits_of_its_own_host(
    store: LimitsStore,
    started: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    default_gib: int,
    ceiling_gib: int,
) -> None:
    assert _start(monkeypatch, name).refusal is None
    assert _flag(started[0], "--mem-bytes") == default_gib * GIB
    assert _flag(started[0], "--mem-ceiling-bytes") == ceiling_gib * GIB


def test_an_ask_past_the_stored_ceiling_is_refused(
    store: LimitsStore, started: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "ceiling" in (_start(monkeypatch, "small", "20G").refusal or "")
    assert not started


@pytest.mark.parametrize(
    ("record", "name", "named"),
    [
        (None, "large", "default_mem_bytes"),
        ({"hosts": {"large": _row(10, 32)}}, "other", "hosts.other"),
        ({"hosts": {"large": {"hostnames": []}}}, "large", "hosts"),
    ],
)
def test_an_unread_record_refuses_the_start_by_name(
    store: LimitsStore,
    started: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    record: dict[str, object] | None,
    name: str,
    named: str,
) -> None:
    if record is None:
        del store.records[RECORD]
        named = "hosts"
    else:
        store.records[RECORD] = record
    refusal = _start(monkeypatch, name).refusal or ""
    assert f"LIMITS_UNREAD: record={RECORD}" in refusal
    assert named in refusal
    assert not started


def test_the_guard_program_holds_no_memory_default_or_ceiling() -> None:
    assert not hasattr(host, "DEFAULT_MEM_BYTES")
    assert not hasattr(host, "MEM_CEILING_BYTES")
    done = subprocess.run(
        [
            sys.executable,
            str(host.__file__),
            "run",
            "--unit",
            "onexlane-x-1",
            "--runtime-s",
            "5",
            "--",
            "true",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0
    assert "--mem-bytes" in done.stderr
    assert "--mem-ceiling-bytes" in done.stderr


def test_the_record_is_set_through_the_declared_write_path() -> None:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    rows = {
        row["key"]: row
        for row in contract["settable_settings"]
        if row["overlay_id"] == RECORD
    }
    assert set(rows) == {
        "document",
        "hosts.{host}.default_mem_bytes",
        "hosts.{host}.max_mem_bytes",
        "hosts.{host}.cpu_pct",
    }
    for row in rows.values():
        module, _, model = row["document_model"].partition(":")
        getattr(import_module(module), model).model_validate(
            {"hosts": {"large": _row(10, 32)}}
        )


def test_placement_takes_its_memory_floor_from_the_record() -> None:

    limits = ModelLaneGuardMemoryLimits.model_validate(
        {"hosts": {"large": _row(10, 32)}}
    )
    floor, reason = place.memory_floor(limits, "large", 2.0)
    assert (floor, reason) == (12 * GIB, "")
    floor, reason = place.memory_floor(limits, "small", 2.0)
    assert floor is None
    assert "hosts.small" in reason
    floor, reason = place.memory_floor(None, "large", 2.0)
    assert floor is None
    assert RECORD in reason


def _place(monkeypatch: pytest.MonkeyPatch) -> Any:
    """One placement over one roomy host, reading the lane record from the test's store."""
    monkeypatch.setattr(place, "read_limits", operating_limits.read_limits)
    now = datetime(2026, 11, 7, 15, 0, tzinfo=UTC)
    ad = ModelHostCapacityAdvertisement(
        host_name="large",
        cores=8,
        load1=0.1,
        mem_available_bytes=32 * GIB,
        tools=[],
        running_units=0,
        max_units=4,
        advertised_at=now - timedelta(seconds=5),
        cadence_seconds=60,
    )
    table = ModelLabHostsTable.model_validate(
        {"hosts": [{"name": "large", "target": "large.example", "available": True}]}
    )
    return place.HandlerLabPoolPlace(table_source=lambda: table).handle(
        ModelLabPoolPlaceRequest(advertisements=(ad,), evaluated_at=now)
    )


@pytest.mark.usefixtures("lab_admit_limits")
@pytest.mark.parametrize("record", [None, {"hosts": {"other": _row(10, 32)}}])
def test_placement_gives_no_work_to_a_host_whose_lane_row_is_unread(
    store: LimitsStore,
    monkeypatch: pytest.MonkeyPatch,
    record: dict[str, object] | None,
) -> None:
    if record is None:
        del store.records[RECORD]
    else:
        store.records[RECORD] = record
    result = _place(monkeypatch)
    assert result.decision is EnumPlacementDecision.REFUSED
    assert any(f"LIMITS_UNREAD: record={RECORD}" in v.reason for v in result.verdicts)


@pytest.mark.usefixtures("lab_admit_limits")
def test_placement_gives_work_to_a_host_whose_lane_row_is_read(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _place(monkeypatch).decision is EnumPlacementDecision.PLACED


def _set_request(row: dict[str, object]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": RECORD,
            "key": "document",
            "value": {"hosts": {"large": row}},
            "actor": ACTOR,
        }
    )


async def test_a_settings_write_of_a_default_above_the_ceiling_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set_request(_row(32, 16)))
    assert bus.published == []


async def test_a_settings_write_of_a_default_at_the_ceiling_is_written() -> None:
    handler, bus, _ = build(live={})
    await handler.handle(_set_request(_row(16, 16)))
    assert bus.published


def _guard_argv(mem_bytes: int) -> list[str]:
    return [
        "run",
        "--unit",
        "onexlane-x-1",
        "--runtime-s",
        "5",
        "--mem-bytes",
        str(mem_bytes),
        "--mem-ceiling-bytes",
        str(16 * GIB),
        "--cpu-pct",
        "100",
        "--",
        "true",
    ]


def test_guard_cli_refuses_mem_above_ceiling(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(host, "run_guarded", lambda *a, **_: calls.append(a) or 0)
    assert host.main(_guard_argv(20 * GIB)) == host.EXIT_USAGE
    assert not calls
    assert "ceiling" in capsys.readouterr().err


def test_guard_cli_runs_mem_at_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(host, "run_guarded", lambda *a, **_: calls.append(a) or 0)
    assert host.main(_guard_argv(16 * GIB)) == 0
    assert len(calls) == 1


@pytest.mark.usefixtures("lab_admit_limits")
def test_placement_names_why_the_lane_record_was_not_read(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.records[RECORD] = ConnectionError("store is down")
    result = _place(monkeypatch)
    assert any("did not answer" in v.reason for v in result.verdicts)


@pytest.mark.parametrize(
    ("changed_row", "changed_record"),
    [
        ({"default_mem_bytes": 1024}, {}),
        ({"default_mem_bytes": 1024, "max_mem_bytes": 1024}, {}),
        ({"cpu_pct": 9}, {}),
        ({"mem_bytes": 1}, {}),
        ({}, {"host": {}}),
    ],
)
def test_a_record_outside_its_bounds_is_not_a_record(
    changed_row: dict[str, object], changed_record: dict[str, object]
) -> None:
    document = {"hosts": {"large": _row(10, 32) | changed_row}} | changed_record
    with pytest.raises(ValidationError):
        ModelLaneGuardMemoryLimits.model_validate(document)


def test_a_ceiling_under_the_smallest_limit_is_not_a_record() -> None:
    row = _row(10, 32) | {"max_mem_bytes": 1024}
    with pytest.raises(ValidationError) as refused:
        ModelLaneGuardMemoryLimits.model_validate({"hosts": {"large": row}})
    assert ("hosts", "large", "max_mem_bytes") in [
        error["loc"] for error in refused.value.errors()
    ]


def test_a_host_is_found_by_its_name_without_its_domain() -> None:
    limits = ModelLaneGuardMemoryLimits.model_validate(
        {"hosts": {"large": _row(10, 32, "large-box")}}
    )
    assert limits.for_host("large.lan") is not None
    assert limits.for_host("large-box.lan") is not None
    assert limits.for_host("other.lan") is None


def test_guard_cli_refuses_a_memory_limit_under_the_smallest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(host, "run_guarded", lambda *a, **_: calls.append(a) or 0)
    assert host.main(_guard_argv(1024)) == host.EXIT_USAGE
    assert not calls


@pytest.mark.parametrize("flag", ["--mem-bytes", "--mem-ceiling-bytes"])
def test_the_guard_program_needs_each_memory_flag(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    monkeypatch.setattr(host, "run_guarded", lambda *_a, **_k: 0)
    argv = _guard_argv(GIB)
    at = argv.index(flag)
    with pytest.raises(SystemExit):
        host.main(argv[:at] + argv[at + 2 :])
    assert flag in capsys.readouterr().err


@pytest.mark.parametrize(
    ("field", "value"),
    [("default_mem_bytes", 9 * GIB), ("max_mem_bytes", 33 * GIB), ("cpu_pct", 500)],
)
async def test_a_settings_write_of_one_value_changes_that_value_of_the_host(
    field: str, value: int
) -> None:
    handler, bus, _ = build(live={})
    first = await handler.handle(_set_request(_row(10, 32)))
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": RECORD,
                "key": f"hosts.large.{field}",
                "value": value,
                "actor": ACTOR,
            }
        )
    )
    written = json.loads(bus.on(first.loaded_topic)[-1][1])["document"]
    assert written["hosts"]["large"] == _row(10, 32) | {field: value}
