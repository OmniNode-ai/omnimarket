# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rig for waiting callers against one real pool host (OMN-28708)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.lab_work import cli
from omnimarket.lab_work.bus import LabWorkHost, load_lab_work_topics
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place import (
    HandlerLabPoolPlace,
)
from omnimarket.nodes.node_lab_work_unit_effect.models import (
    EnumLabWorkUnitStatus,
    ModelHostCapacityAdvertisement,
    ModelHostCapacityProbeRequest,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from tests.helpers.operating_limits import LimitsStore
from tests.unit.lab_work.waiting_pool import SHA, _SettingsStore

HOST = "worker-a"


@dataclass
class Ended:
    code: int
    lines: list[str]


class _Bus(EventBusInmemory):
    def __init__(self) -> None:
        super().__init__(environment="local", group="lab-work-two-callers-test")
        #: The host and both callers are on one lane: the host marks its notices with it.
        self.lane = "bus-one"
        self.opened = 0
        self.closed = 0
        self.on_publish: Callable[[str, bytes], Awaitable[None]] | None = None

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Awaitable[None]]
    ) -> Any:
        unsubscribe = await super().subscribe_ungrouped(topic, on_message)
        self.opened += 1

        async def close() -> None:
            self.closed += 1
            await unsubscribe()

        return close

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> Any:
        if self.on_publish is not None:
            await self.on_publish(topic, value)
        return await super().publish(topic, key, value, headers)


class Rig:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        limits_store: LimitsStore,
    ) -> None:
        self.monkeypatch = monkeypatch
        # The command's limits, at the short waits these tests run under.
        limits_store.records["lab_work_command_limits"] = {
            "timeout_s": 1,
            "wait_slack_s": 2,
            "window_s": 1.5,
        }
        self.settings = _SettingsStore()
        self.settings.document = {"lab_unit_longest_wait_seconds": 30}
        self.ran: list[str] = []
        self.bus: _Bus | None = None
        self.host: LabWorkHost | None = None
        #: Seconds added to the host's clock, to age a queued command.
        self.shift = 0.0
        self.first_done = False
        #: Seconds each unit really takes.
        self.unit_seconds = 0.6
        table = tmp_path / "lab_run_hosts.yaml"
        table.write_text(f"hosts:\n  - name: {HOST}\n    target: {HOST}\n")
        monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
        for name in ("ONEX_LAB_AVOID_HOSTS", "ONEX_LAB_WORK_WEIGHT"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(
            declared_source,
            "resolve_declared_overlay_store",
            lambda *_a, **_k: self.settings,
        )
        monkeypatch.setattr(HandlerLabPoolPlace, "_down_node_hosts", lambda _s: ())

    def open_reads(self) -> int:
        assert self.bus is not None
        return self.bus.opened - self.bus.closed

    # -- the stand-ins of the host ------------------------------------------
    @property
    def host_name(self) -> str:
        return HOST

    async def handle(self, request: ModelLabWorkUnitRequest) -> Any:
        past_age = not self.ran and self.past_age
        name = request.lane
        self.ran.append(name)
        if past_age:
            self.shift = 1000.0
        await asyncio.sleep(self.unit_seconds)
        self.first_done = True
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=HOST,
            repo=request.repo,
            commit_sha=request.commit_sha,
            status=EnumLabWorkUnitStatus.COMPLETED,
            exit_code=0,
        )

    def advertise(
        self, request: ModelHostCapacityProbeRequest
    ) -> ModelHostCapacityAdvertisement:
        return ModelHostCapacityAdvertisement(
            host_name=request.host_name,
            cores=32,
            load1=0.0,
            mem_available_bytes=32 * 1024**3,
            tools=["git", "uv"],
            running_units=request.running_units,
            max_units=request.max_units,
            advertised_at=datetime.now(UTC),
            cadence_seconds=request.cadence_seconds,
        )

    # -- the run -------------------------------------------------------------
    def make_host(self, bus: EventBusInmemory, max_units: int) -> LabWorkHost:
        advertise = type("A", (), {"handle": staticmethod(self.advertise)})()
        return LabWorkHost(
            bus,
            self,
            advertise,
            topics=load_lab_work_topics().model_copy(update={"cadence_seconds": 1}),
            max_units=max_units,
            now=lambda: datetime.now(UTC) + timedelta(seconds=self.shift),
        )

    def command(self, name: str) -> Coroutine[Any, Any, int]:
        """The coroutine of the real ``onex lab-work run``, not yet run."""
        captured: list[Coroutine[Any, Any, int]] = []

        def capture(main: Coroutine[Any, Any, int]) -> int:
            captured.append(main)
            return 0

        with self.monkeypatch.context() as patched:
            # Not asyncio.run: the command reads its stored limits through it.
            patched.setattr(cli, "run_bus_command", capture)
            result = CliRunner().invoke(
                cli.lab_work_group,
                [
                    "run",
                    "--bus",
                    "inmemory",
                    "--repo",
                    "OmniNode-ai/omnimarket",
                    "--sha",
                    SHA,
                    "--lane",
                    name,
                    "--timeout",
                    "1",
                    "--window",
                    "1.5",
                    "--wait-seconds",
                    "30",
                    "--",
                    "uv",
                    "run",
                    "pytest",
                    f"tests/{uuid.uuid4().hex[:4]}",
                ],
            )
        assert result.exit_code == 0, result.output
        assert captured, result.output
        return captured[0]

    def run(
        self,
        *,
        callers: tuple[str, ...],
        max_units: int,
        first_runs_past_age: bool,
    ) -> dict[str, Ended]:
        self.past_age = first_runs_past_age

        @asynccontextmanager
        async def open_shared(**_: object) -> AsyncIterator[EventBusInmemory]:
            assert self.bus is not None
            yield self.bus

        self.monkeypatch.setattr(cli, "open_lab_run_bus", open_shared)
        mains = {name: self.command(name) for name in callers}
        outcome: dict[str, Ended] = {}
        topics = load_lab_work_topics()
        lines: list[str] = []
        real_echo = cli.click.echo

        async def on_publish(topic: str, _value: bytes) -> None:
            if topic == topics.command and self.first_done:
                self.shift = 0.0  # the age belongs to commands sent before

        async def main() -> None:
            self.bus = _Bus()
            await self.bus.start()
            self.bus.on_publish = on_publish
            self.host = self.make_host(self.bus, max_units)
            await self.host.start()
            try:
                codes = await asyncio.gather(*mains.values())
            finally:
                await self.host.stop()
                await self.bus.close()
            for name, code in zip(mains, codes, strict=True):
                outcome[name] = Ended(code, lines)

        with self.monkeypatch.context() as patched:
            patched.setattr(
                cli.click,
                "echo",
                lambda message=None, **kw: (
                    lines.append(str(message)),
                    real_echo(message, **kw),
                ),
            )
            asyncio.run(asyncio.wait_for(main(), 60))
        return outcome
