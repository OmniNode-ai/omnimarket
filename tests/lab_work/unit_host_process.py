# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One serve process in its own OS process: it is given one command and runs what it takes.

``python unit_host_process.py <work_root> <command_file> <go_file> <hold_seconds>``
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.lab_work.bus import LabWorkHost, load_lab_work_topics
from omnimarket.nodes.node_lab_work_unit_effect import (
    EnumLabWorkUnitStatus,
    HandlerHostCapacityAdvertiseEffect,
    HandlerLabWorkUnitEffect,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)

HOST = "host-a"


class Runner:
    """Stands for the worker: each start is one line of ``<work_root>/starts``."""

    def __init__(self, work_root: Path, hold_seconds: float = 0.0) -> None:
        self.work_root = work_root
        self.hold_seconds = hold_seconds

    def run(
        self, request: ModelLabWorkUnitRequest, host_name: str
    ) -> ModelLabWorkUnitReceipt:
        self.work_root.mkdir(parents=True, exist_ok=True)
        with (self.work_root / "starts").open("a", encoding="utf-8") as handle:
            handle.write(f"{request.work_unit_id}\n")
        time.sleep(self.hold_seconds)
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=host_name,
            repo=request.repo,
            commit_sha=request.commit_sha,
            status=EnumLabWorkUnitStatus.COMPLETED,
            exit_code=3,
            output_tail="real result",
        )


async def _serve(work_root: Path, command: bytes, go: Path, hold: float) -> None:
    bus = EventBusInmemory(environment="local", group=f"unit-{work_root.name}")
    await bus.start()
    host = LabWorkHost(
        bus,
        HandlerLabWorkUnitEffect(HOST, Runner(work_root, hold)),
        HandlerHostCapacityAdvertiseEffect(),
    )
    await host.start(advertise=False)
    print("ready", flush=True)
    while not go.exists():
        await asyncio.sleep(0.005)
    await bus.publish(load_lab_work_topics().command, b"k", command)
    await asyncio.sleep(0.05)
    await host.drain()
    await host.stop()
    await bus.close()


if __name__ == "__main__":
    root, command_file, go_file, hold_seconds = sys.argv[1:]
    asyncio.run(
        _serve(
            Path(root),
            Path(command_file).read_bytes(),
            Path(go_file),
            float(hold_seconds),
        )
    )
