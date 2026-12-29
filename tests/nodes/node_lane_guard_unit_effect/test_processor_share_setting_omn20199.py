# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane's processor share comes from the per-host lane limits record, beside its memory limit (OMN-20199)."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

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


def _row(cpu_pct: int | None) -> dict[str, object]:
    row: dict[str, object] = {
        "default_mem_bytes": 8 * GIB,
        "max_mem_bytes": 16 * GIB,
        "hostnames": [],
    }
    if cpu_pct is not None:
        row["cpu_pct"] = cpu_pct
    return row


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    held = LimitsStore()
    held.records[RECORD] = {
        "hosts": {"wide": _row(600), "narrow": _row(200), "silent": _row(None)}
    }
    monkeypatch.setattr(operating_limits, "_process_store", lambda: held)
    seen: list[list[str]] = []

    class _Spy:
        pid = 1

        def __init__(self, argv: list[str], **_: object) -> None:
            seen.append(argv)

    monkeypatch.setattr(handler_module.subprocess, "Popen", _Spy)
    return seen


def _start(name: str, cpu_quota: int | None = None) -> Any:
    # A tests-kind start takes no lane admission, so only the limits record is read.
    return handler_module.HandlerLaneGuardUnit().handle(
        ModelLaneGuardUnitRequest(
            operation=EnumLaneGuardOperation.START,
            lane="fixture",
            run_id="run-1",
            command=("true",),
            kind="tests",
            host_name=name,
            cpu_quota=cpu_quota,
        )
    )


def _flag(argv: list[str], name: str) -> int:
    return int(argv[argv.index(name) + 1])


@pytest.mark.parametrize(("name", "share"), [("wide", 600), ("narrow", 200)])
def test_processor_share_is_the_one_of_the_hosts_own_row(
    started: list[list[str]], name: str, share: int
) -> None:
    assert _start(name).refusal is None
    assert _flag(started[0], "--cpu-pct") == share
    assert _flag(started[0], "--cpu-ceiling-pct") == share


def test_processor_share_missing_from_the_row_refuses_the_start_by_name(
    started: list[list[str]],
) -> None:
    for asked in (None, 100):
        refusal = _start("silent", asked).refusal or ""
        assert f"LIMITS_UNREAD: record={RECORD}" in refusal
        assert "hosts.silent.cpu_pct" in refusal
    assert not started


def test_processor_share_bounds_an_explicit_ask(started: list[list[str]]) -> None:
    assert _start("narrow", 100).refusal is None
    assert _flag(started[0], "--cpu-pct") == 100
    assert "CPU quota" in (_start("narrow", 300).refusal or "")
    assert len(started) == 1


def test_processor_share_has_no_number_in_the_guard_program() -> None:
    assert not hasattr(host, "DEFAULT_CPU_PCT")
    assert not hasattr(host, "CPU_CEILING_PCT")
    done = subprocess.run(
        [
            sys.executable,
            str(host.__file__),
            "run",
            "--unit",
            "onexlane-x-1",
            "--runtime-s",
            "5",
            "--mem-bytes",
            str(GIB),
            "--mem-ceiling-bytes",
            str(GIB),
            "--",
            "true",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0
    assert "--cpu-pct" in done.stderr


def _processor_argv(cpu_pct: int, *extra: str) -> list[str]:
    return [
        "run",
        "--unit",
        "onexlane-x-1",
        "--runtime-s",
        "5",
        "--mem-bytes",
        str(GIB),
        "--mem-ceiling-bytes",
        str(GIB),
        "--cpu-pct",
        str(cpu_pct),
        *extra,
        "--",
        "true",
    ]


def _fake_guarded(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    calls: list[object] = []
    monkeypatch.setattr(host, "run_guarded", lambda *a, **_: calls.append(a) or 0)
    return calls


@pytest.mark.parametrize(("cpu_pct", "runs"), [(500, False), (400, True)])
def test_processor_share_cpu_count_ceiling(
    monkeypatch: pytest.MonkeyPatch, cpu_pct: int, runs: bool
) -> None:
    monkeypatch.setattr(host.os, "cpu_count", lambda: 4)
    calls = _fake_guarded(monkeypatch)
    result = host.main(_processor_argv(cpu_pct))
    assert result == (0 if runs else host.EXIT_USAGE)
    assert bool(calls) is runs


@pytest.mark.parametrize(("cpu_pct", "runs"), [(100, True), (101, False)])
def test_processor_share_unknown_cpu_count(
    monkeypatch: pytest.MonkeyPatch, cpu_pct: int, runs: bool
) -> None:
    monkeypatch.setattr(host.os, "cpu_count", lambda: None)
    calls = _fake_guarded(monkeypatch)
    result = host.main(_processor_argv(cpu_pct))
    assert result == (0 if runs else host.EXIT_USAGE)
    assert bool(calls) is runs


@pytest.mark.parametrize(("cpu_pct", "runs"), [(300, False), (200, True)])
def test_processor_share_explicit_ceiling(
    monkeypatch: pytest.MonkeyPatch, cpu_pct: int, runs: bool
) -> None:
    monkeypatch.setattr(host.os, "cpu_count", lambda: 16)
    calls = _fake_guarded(monkeypatch)
    result = host.main(_processor_argv(cpu_pct, "--cpu-ceiling-pct", "200"))
    assert result == (0 if runs else host.EXIT_USAGE)
    assert bool(calls) is runs


def test_processor_share_under_the_smallest_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _fake_guarded(monkeypatch)
    assert host.main(_processor_argv(9)) == host.EXIT_USAGE
    assert not calls


def test_processor_share_ceiling_is_the_rows_and_not_the_ask(
    started: list[list[str]],
) -> None:
    assert _start("narrow", 100).refusal is None
    assert _flag(started[0], "--cpu-ceiling-pct") == 200
