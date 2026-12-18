# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime tick runs the scan only once per ``scan_interval_seconds`` (OMN-17427).

The scan is bound to the runtime tick topic, which fires once a second. ``scan_interval_seconds`` was read by nothing, so
a served ``registry_root`` would have run a full scan (a workflow run read per watched check, a ledger read, a git log
read) every second and saturated the effects event loop. The handler now holds the time of its last scan in the instance
(never a file) and answers a tick inside the interval with the empty result. The clock is the request's ``now``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
    handler_delegation_check_regression as module,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionScanRequest,
    ModelRegressionScanResult,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from tests.unit.regression_support import TOPICS, Rig, recorded_runs, settings

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


class _CountingScan:
    """Stands in for RegressionScan: records the time of each scan it is asked to run."""

    scanned_at: list[datetime] = []

    def __init__(self, **_: object) -> None:
        pass

    def handle(self, request: ModelRegressionScanRequest) -> ModelRegressionScanResult:
        self.scanned_at.append(request.now)
        return ModelRegressionScanResult(now=request.now)


@contextmanager
def _no_ports(*_: object, **__: object) -> Iterator[SimpleNamespace]:
    yield SimpleNamespace(
        runs=None, changes=None, claims=None, seen=None, publisher=None
    )


@pytest.fixture
def _scan_served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    module.REFUSED_AT.clear()
    _CountingScan.scanned_at = []
    cfg = settings(registry_root=tmp_path, scan_interval_seconds=60)
    monkeypatch.setattr(module, "load_settings", lambda: cfg)
    monkeypatch.setattr(module, "open_ports", _no_ports)
    monkeypatch.setattr(module, "RegressionScan", _CountingScan)
    yield
    module.REFUSED_AT.clear()


def _tick(handler: module.HandlerDelegationCheckRegression, seconds: int) -> None:
    result = handler.handle(
        ModelRegressionScanRequest(now=NOW + timedelta(seconds=seconds))
    )
    assert result.events == ()
    assert result.publish_failures == ()


@pytest.mark.usefixtures("_scan_served")
def test_ticks_one_second_apart_scan_once_then_again_only_after_the_interval() -> None:
    handler = module.HandlerDelegationCheckRegression(
        database=InmemoryDatabaseAdapter()
    )
    for second in range(0, 60):
        _tick(handler, second)
    assert _CountingScan.scanned_at == [NOW]
    _tick(handler, 60)
    assert _CountingScan.scanned_at == [NOW, NOW + timedelta(seconds=60)]
    for second in range(61, 120):
        _tick(handler, second)
    assert len(_CountingScan.scanned_at) == 2
    _tick(handler, 120)
    assert _CountingScan.scanned_at[-1] == NOW + timedelta(seconds=120)
    assert len(_CountingScan.scanned_at) == 3


@pytest.mark.usefixtures("_scan_served")
def test_a_new_handler_instance_scans_on_its_first_tick() -> None:
    _tick(
        module.HandlerDelegationCheckRegression(database=InmemoryDatabaseAdapter()), 0
    )
    _tick(
        module.HandlerDelegationCheckRegression(database=InmemoryDatabaseAdapter()), 1
    )
    assert len(_CountingScan.scanned_at) == 2


@pytest.mark.usefixtures("_scan_served")
def test_a_tick_inside_the_interval_reads_no_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = module.HandlerDelegationCheckRegression(
        database=InmemoryDatabaseAdapter()
    )
    _tick(handler, 0)
    opened: list[int] = []

    @contextmanager
    def _recording(*_: object, **__: object) -> Iterator[SimpleNamespace]:
        opened.append(1)
        yield SimpleNamespace(
            runs=None, changes=None, claims=None, seen=None, publisher=None
        )

    monkeypatch.setattr(module, "open_ports", _recording)
    _tick(handler, 30)
    assert opened == []


def test_a_caller_that_passes_every_port_is_never_gated() -> None:
    rig = Rig(recorded_runs(), cfg=settings(scan_interval_seconds=60))
    for second in range(3):
        rig.handler.handle(
            ModelRegressionScanRequest(now=NOW + timedelta(seconds=second))
        )
    assert len(rig.publisher.on(TOPICS["scan_completed"])) == 3
