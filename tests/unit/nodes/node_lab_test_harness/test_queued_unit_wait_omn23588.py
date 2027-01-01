# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A harness run whose cases wait in a busy host's queue still reads their receipts (OMN-23588).

A pool host takes its commands in turn, and may start one that has waited up to
``DEFAULT_MAX_COMMAND_AGE_SECONDS``. A harness run waits that long as well, so a case queued
behind other work is read from its receipt and not counted as a unit that did not run.
The run goes through the real handler, runner, caller and host on the in-memory bus.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.lab_work.bus import (
    DEFAULT_MAX_COMMAND_AGE_SECONDS,
    LabWorkCaller,
    LabWorkHost,
)
from omnimarket.models.lab_test_harness import (
    EnumLabTestHarnessReadingState,
    ModelLabTestHarnessRequested,
)
from omnimarket.models.model_lab_work_unit import ModelLabWorkUnitRequest
from omnimarket.nodes.node_lab_test_harness_effect.handlers import (
    HandlerLabTestHarnessEffect,
    InMemoryLabTestHarnessStore,
    runner_lab_work,
)
from omnimarket.nodes.node_lab_work_unit_effect import (
    HandlerHostCapacityAdvertiseEffect,
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
)
from tests.helpers.lab_test_harness_fakes import (
    HOST,
    REPO,
    T0,
    _Reader,
    make_origin,
    make_overlay,
)

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).parents[4]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_lab_test_harness_effect"
)


async def test_cases_queued_behind_other_work_are_read_from_their_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url_base, sha = make_origin(tmp_path)
    overlay = make_overlay(sha, tmp_path / "r.json", receipt_slack_seconds=0)
    short = overlay.model_copy(
        update={
            "cases": tuple(
                c.model_copy(update={"timeout_seconds": 1}) for c in overlay.cases
            )
        }
    )
    store = InMemoryLabTestHarnessStore()
    bus = EventBusInmemory(environment="local", group="lab-test-harness-queue")
    await bus.start()
    host = LabWorkHost(
        bus,
        HandlerLabWorkUnitEffect(
            HOST,
            LocalShellLabWorkExecutor(tmp_path / "work", url_base=url_base),
            allowed_executables=frozenset({Path(sys.executable).name}),
        ),
        HandlerHostCapacityAdvertiseEffect(_Reader()),
        max_units=1,
    )
    await host.start(advertise=False)

    @contextlib.asynccontextmanager
    async def same_bus(**_: Any) -> AsyncIterator[EventBusInmemory]:
        yield bus

    monkeypatch.setattr(runner_lab_work, "open_lab_run_bus", same_bus)
    other = LabWorkCaller(bus)
    await other.start()
    busy = asyncio.create_task(
        other.dispatch(
            ModelLabWorkUnitRequest(
                work_unit_id="lw-other-work",
                target_host=HOST,
                repo=REPO,
                commit_sha=sha,
                argv=[sys.executable, "-c", "import time; time.sleep(3)"],
                timeout_seconds=30,
                lane="other-lane",
            )
        )
    )
    try:
        await asyncio.sleep(0.2)
        reading = await HandlerLabTestHarnessEffect(overlay=short, store=store).handle(
            ModelLabTestHarnessRequested(
                run_id="run-queued", requested_at=T0, trigger="lab-test-harness"
            )
        )
        await busy
    finally:
        await other.stop()
        await host.stop()
        await bus.close()

    assert reading.state is EnumLabTestHarnessReadingState.WORKING, reading.reason


async def test_the_run_waits_the_whole_queue_age_limit_for_each_receipt(
    tmp_path: Path,
) -> None:
    """A short queue would pass with a shorter wait, so the limit itself is read."""
    overlay = make_overlay("a" * 40, tmp_path / "r.json", receipt_slack_seconds=7)
    waited: list[int] = []

    @contextlib.asynccontextmanager
    async def opener(opened: Any) -> AsyncIterator[Any]:
        waited.append(opened.receipt_slack_seconds)
        raise LookupError("the wait is read, no case is sent")
        yield

    handler = HandlerLabTestHarnessEffect(
        overlay=overlay, store=InMemoryLabTestHarnessStore(), runner_opener=opener
    )
    with pytest.raises(LookupError):
        await handler.handle(
            ModelLabTestHarnessRequested(
                run_id="run-limit", requested_at=T0, trigger="lab-test-harness"
            )
        )

    assert waited == [7 + DEFAULT_MAX_COMMAND_AGE_SECONDS]


def test_the_timer_unit_outlives_a_run_whose_every_case_waits_the_full_queue() -> None:
    """The shipped overlay's two cases each allow 120 s to run and 120 s of receipt slack."""
    contract = yaml.safe_load((NODE / "contract.yaml").read_text())
    worst_run = 2 * (DEFAULT_MAX_COMMAND_AGE_SECONDS + 120 + 120)
    assert contract["schedule"]["timeout_seconds"] > worst_run
    assert contract["descriptor"]["timeout_ms"] > worst_run * 1000
    assert contract["schedule"]["timeout_seconds"] < 3600
