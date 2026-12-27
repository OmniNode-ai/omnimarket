# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28225 AC6: a caller names hosts to leave alone; `lab-work hosts` drops them
and `lab-work run` never places on one."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from click.testing import CliRunner, Result
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.lab_work import cli
from omnimarket.lab_work.bus import LabWorkCaller, LabWorkHost
from omnimarket.nodes.node_lab_work_unit_effect import (
    HandlerHostCapacityAdvertiseEffect,
    HandlerLabWorkUnitEffect,
    ModelHostCapacityAdvertisement,
)
from tests.unit.lab_work.test_lab_work_host_bus import SHA, _Reader, _Runner

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("lab_admit_limits", "host_capacity_overlay"),
]

LEFT = "left alone by the caller"


@pytest.fixture
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, _Runner]:
    """Two serving hosts on an in-memory bus; worker-a is the less loaded one."""
    table = tmp_path / "lab_run_hosts.yaml"
    table.write_text(
        "hosts:\n  - name: worker-a\n    target: worker-a\n"
        "  - name: worker-b\n    target: worker-b\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    monkeypatch.delenv("ONEX_LAB_AVOID_HOSTS", raising=False)
    runners = {"worker-a": _Runner(), "worker-b": _Runner()}
    loads = {"worker-a": 1.0, "worker-b": 8.0}

    @asynccontextmanager
    async def open_pool(**kwargs: object) -> AsyncIterator[EventBusInmemory]:
        bus = EventBusInmemory(environment="local", group="lab-work-avoid-test")
        await bus.start()
        hosts = [
            LabWorkHost(
                bus,
                HandlerLabWorkUnitEffect(name, runner),
                HandlerHostCapacityAdvertiseEffect(
                    _Reader(loads[name], 32),
                    registry_root=lambda: None,
                    watermark=lambda _: (),
                ),
            )
            for name, runner in runners.items()
        ]
        for host in hosts:
            await host.start(advertise=False)

        async def collect(
            caller: LabWorkCaller, window_seconds: float
        ) -> list[ModelHostCapacityAdvertisement]:
            for host in hosts:
                await host.advertise_once()
            return caller.advertisements()

        monkeypatch.setattr(LabWorkCaller, "collect", collect)
        try:
            yield bus
        finally:
            for host in hosts:
                await host.stop()
            await bus.close()

    monkeypatch.setattr(cli, "open_lab_run_bus", open_pool)
    return runners


def _hosts(*extra: str) -> Result:
    return CliRunner().invoke(
        cli.lab_work_group, ["hosts", "--bus", "inmemory", "--json", *extra]
    )


def _run(*extra: str) -> Result:
    args: Sequence[str] = [
        "run",
        "--bus",
        "inmemory",
        "--repo",
        "OmniNode-ai/omnimarket",
        "--sha",
        SHA,
        "--lane",
        "test-lane",
        *extra,
        "--",
        "uv",
        "run",
        "pytest",
    ]
    return CliRunner().invoke(cli.lab_work_group, args)


def _names(result: Result) -> list[str]:
    return [ad["host_name"] for ad in json.loads(result.stdout)]


def test_avoid_host_absent_leaves_both_answers_unchanged(
    pool: dict[str, _Runner],
) -> None:
    listed = _hosts()
    assert listed.exit_code == 0, listed.output
    assert _names(listed) == ["worker-a", "worker-b"]
    assert LEFT not in listed.output
    ran = _run()
    assert ran.exit_code == 3, ran.output
    assert (len(pool["worker-a"].ran), len(pool["worker-b"].ran)) == (1, 0)


@pytest.mark.parametrize(
    ("args", "env"),
    [
        pytest.param(("--avoid-host", "worker-a"), None, id="option"),
        pytest.param((), "worker-a", id="environment"),
        pytest.param((), "worker-z, worker-a", id="environment_comma_list"),
    ],
)
def test_avoid_host_is_dropped_from_hosts_and_never_placed_on(
    pool: dict[str, _Runner],
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[str, ...],
    env: str | None,
) -> None:
    if env is not None:
        monkeypatch.setenv("ONEX_LAB_AVOID_HOSTS", env)
    listed = _hosts(*args)
    assert listed.exit_code == 0, listed.output
    assert _names(listed) == ["worker-b"]
    assert f"worker-a: {LEFT}" in listed.stderr
    ran = _run(*args)
    assert ran.exit_code == 3, ran.output
    assert f"worker-a: {LEFT}" in ran.stderr
    assert (len(pool["worker-a"].ran), len(pool["worker-b"].ran)) == (0, 1)


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(
            ("--avoid-host", "worker-a", "--avoid-host", "worker-b"), id="every_host"
        ),
        pytest.param(
            ("--host", "worker-a", "--avoid-host", "worker-a"), id="the_named_host"
        ),
    ],
)
def test_avoid_host_with_no_other_host_exits_75_and_sends_nothing(
    pool: dict[str, _Runner], args: tuple[str, ...]
) -> None:
    ran = _run(*args)
    assert ran.exit_code == cli.EXIT_NO_HOST, ran.output
    assert f"worker-a: {LEFT}" in ran.stderr
    assert "lab-work: sent" not in ran.stderr
    assert [r.ran for r in pool.values()] == [[], []]


def test_avoid_host_option_replaces_the_environment_default(
    pool: dict[str, _Runner], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_LAB_AVOID_HOSTS", "worker-b")
    listed = _hosts("--avoid-host", "worker-a")
    assert listed.exit_code == 0, listed.output
    assert _names(listed) == ["worker-b"]
    ran = _run("--avoid-host", "worker-a")
    assert ran.exit_code == 3, ran.output
    assert (len(pool["worker-a"].ran), len(pool["worker-b"].ran)) == (0, 1)


def test_avoid_host_run_prints_every_host_it_leaves_alone(
    pool: dict[str, _Runner],
) -> None:
    ran = _run("--avoid-host", "worker-a", "--avoid-host", "worker-b")
    assert f"worker-a: {LEFT}" in ran.stderr
    assert f"worker-b: {LEFT}" in ran.stderr


def test_avoid_host_naming_every_host_makes_hosts_exit_75(
    pool: dict[str, _Runner],
) -> None:
    listed = _hosts("--avoid-host", "worker-a,worker-b")
    assert listed.exit_code == cli.EXIT_NO_HOST, listed.output
    assert _names(listed) == []
    assert f"worker-a: {LEFT}" in listed.stderr
    assert f"worker-b: {LEFT}" in listed.stderr
