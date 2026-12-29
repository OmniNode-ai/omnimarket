# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane's default memory limit and its ceiling come from the settings store, per host (OMN-20199)."""

from __future__ import annotations

import subprocess
import sys
from importlib import import_module, resources
from typing import Any

import pytest
import yaml

from omnimarket.handlers import operating_limits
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
from tests.helpers.operating_limits import LimitsStore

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
    from omnimarket.models.model_operating_limits import ModelLaneGuardMemoryLimits
    from omnimarket.nodes.node_lab_placement_compute.handlers import (
        handler_lab_pool_place as place,
    )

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
