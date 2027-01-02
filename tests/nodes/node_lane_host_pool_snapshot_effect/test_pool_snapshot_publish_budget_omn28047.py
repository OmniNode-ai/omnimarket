# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus client's first-use load is not billed to the publish step of the pool snapshot pass (OMN-28047).

Measured on a lab host: the bus client modules (about 1,350 of them) were first imported inside the publish step, 6 to 7 s of a
step budgeted at 4 s, while the broker connect, publish and close took under 0.5 s. The pass now loads them beside the far reads.
The fake publisher loads lazily on its first publish, as the lane bus publisher did.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from omnimarket.delegated_test_loop import lane_bus
from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.handler_pool_snapshot import (
    HandlerPoolSnapshot,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_ports import (
    InMemoryHostAccountsSource,
    InMemoryHostTableSource,
    InMemoryPoolSnapshotStore,
    InMemoryRunningLanesSource,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot import (
    EnumPoolSnapshotFailureReason,
    EnumPoolSnapshotStatus,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers import adapter_publisher
from tests.nodes.node_lane_host_pool_snapshot_effect.pool_inputs import (
    accounts,
    advertisement,
    clock,
    host_row,
    overlay,
    pool_request,
)

pytestmark = pytest.mark.unit

BUDGET = 2.0
GRACE = 0.4
READ = 1.5
LOAD = 1.2


@pytest.fixture(autouse=True)
def _join_abandoned_publishes() -> Iterator[None]:
    """Wait out an abandoned publish: it writes a stderr line when it answers, into whatever test is then capturing."""
    yield
    for thread in threading.enumerate():
        if thread.name.startswith("pool-snapshot-"):
            thread.join(timeout=30)
            assert not thread.is_alive(), f"{thread.name} outlived its test"


class SlowAdvertisements:
    name = "advertisements-command"

    def read_advertisements(self) -> tuple[ModelHostCapacityAdvertisement, ...]:
        time.sleep(READ)
        return (advertisement("h1"),)


class LazyPublisher:
    """Loads its client on first use: in ``preload`` when the pass calls it, else inside ``publish``."""

    def __init__(
        self, *, stall: float = 0.0, load_error: Exception | None = None
    ) -> None:
        self.published: list[tuple[str, BaseModel]] = []
        self.preload_calls = 0
        self._loaded = False
        self._stall = stall
        self._load_error = load_error

    def preload(self) -> None:
        self.preload_calls += 1
        self._load()

    def publish(self, topic: str, event: BaseModel) -> None:
        if not self._loaded:
            if self._load_error is not None and self.preload_calls:
                raise self._load_error  # a failed load is met again at once
            self._load()
        time.sleep(self._stall)
        self.published.append((topic, event))

    def _load(self) -> None:
        time.sleep(LOAD)
        if self._load_error is not None:
            raise self._load_error
        self._loaded = True


def _handler(publisher: LazyPublisher) -> HandlerPoolSnapshot:
    return HandlerPoolSnapshot(
        overlay=overlay().model_copy(
            update={"tick_budget_seconds": BUDGET, "publish_grace_seconds": GRACE}
        ),
        advertisement_source=SlowAdvertisements(),
        host_table_source=InMemoryHostTableSource((host_row("h1", cap=5),)),
        lanes_source=InMemoryRunningLanesSource({"h1": 1}),
        accounts_source=InMemoryHostAccountsSource((accounts("h1"),)),
        store=InMemoryPoolSnapshotStore(),
        publisher=publisher,
        clock=clock(),
    )


def test_pool_snapshot_publish_budget_holds_when_the_client_loads_lazily() -> None:
    publisher = LazyPublisher()
    result = _handler(publisher).handle(pool_request())
    assert result.status is EnumPoolSnapshotStatus.WRITTEN, result.failure_detail
    assert [topic for topic, _ in publisher.published] == [overlay().snapshot_topic]
    assert publisher.preload_calls == 1


def test_pool_snapshot_publish_budget_still_abandons_a_stalled_broker() -> None:
    result = _handler(LazyPublisher(stall=5.0)).handle(pool_request())
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.PUBLISH_FAILED


def test_pool_snapshot_publish_budget_a_load_error_stays_a_typed_publish_failure() -> (
    None
):
    publisher = LazyPublisher(load_error=RuntimeError("bus client unavailable"))
    result = _handler(publisher).handle(pool_request())
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.PUBLISH_FAILED
    assert "bus client unavailable" in result.failure_detail


def test_pool_snapshot_publish_budget_an_observe_pass_loads_nothing() -> None:
    publisher = LazyPublisher()
    result = _handler(publisher).handle(
        pool_request().model_copy(update={"write": False})
    )
    assert result.status is EnumPoolSnapshotStatus.OBSERVED
    assert publisher.preload_calls == 0


def test_pool_snapshot_publish_budget_lane_bus_preload_imports_the_bus_client() -> None:
    """A fresh interpreter: after ``preload`` the modules the first publish imports are already loaded."""
    script = """
import sys
from pathlib import Path
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.adapter_publisher import LaneBusSnapshotPublisher
late = (
    "omnibase_infra.cli.delegate_lane",
    "omnibase_infra.cli.delegate_lane_credentials",
    "omnibase_infra.event_bus.event_bus_kafka",
)
assert not [name for name in late if name in sys.modules], "already loaded before preload"
LaneBusSnapshotPublisher("dev", Path(".")).preload()
assert not [name for name in late if name not in sys.modules], "not loaded by preload"
"""
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]


def test_pool_snapshot_publish_budget_preload_covers_every_lazy_bus_import() -> None:
    """A lazy import added to the bus opener and not to the preload would be billed to the publish step again."""
    tree = ast.parse(Path(lane_bus.__file__).read_text(encoding="utf-8"))
    opener = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "open_lab_run_bus"
    )
    lazy = {
        node.module
        for node in ast.walk(opener)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert lazy, "the opener no longer imports lazily; the preload list is stale"
    assert lazy <= set(adapter_publisher._LANE_BUS_CLIENT_MODULES)
