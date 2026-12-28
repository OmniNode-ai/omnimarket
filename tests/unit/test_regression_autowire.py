# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The regression node's contract-bound handlers are built by the runtime with no argument (OMN-26619).

Infra auto-wiring builds each handler a contract names with no constructor argument; a handler that requires ports is
quarantined, which under ``ONEX_WIRING_STRICT_MODE=1`` (the dev lane's setting) crash-loops the runtime. The ports are made
from the node's overlay on the first request instead, and a caller that passes every port gets exactly those ports.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.inmemory_adapters import (
    InMemoryChangeSource,
    InMemoryClaims,
    InMemoryRunSource,
    InMemorySeenStore,
    RecordingPublisher,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ports import (
    RegressionPorts,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
    handler_delegation_check_regression as handler_module,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_delegation_check_regression import (
    HandlerDelegationCheckRegression,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_dev_build_record import (
    HandlerDevBuildRecord,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRebuildCompletedObserved,
    ModelRegressionScanRequest,
    ModelRegressionSettings,
)
from omnimarket.nodes.node_delegation_check_transition_effect.overlay import (
    load_settings,
)
from tests.unit.regression_support import Rig, settings

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_delegation_check_transition_effect"
)
OVERLAY_FILE_ENV = "ONEX_DELEGATION_CHECK_REGRESSION_OVERLAY"
NOW = datetime(2026, 11, 23, 14, 45, tzinfo=UTC)
TICK = ModelRegressionScanRequest(now=NOW, write=False)


class Clock:
    def __init__(self) -> None:
        self.seconds = 1000.0

    def monotonic(self) -> float:
        return self.seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """The handler module's clock, advanced by hand."""
    held = Clock()
    monkeypatch.setattr(handler_module, "time", held, raising=False)
    return held


@pytest.fixture(autouse=True)
def _private_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A refusal opens an exception queue row; it stays under the test's own directory."""
    for name in ("ONEX_STATE_DIR", "ONEX_STATE_ROOT"):
        monkeypatch.setenv(name, str(tmp_path / "state"))


def _write_overlay(path: Path, registry_root: Path | None) -> None:
    document = yaml.safe_load((NODE / "overlay.example.yaml").read_text("utf-8"))
    document.pop("registry_root", None)
    if registry_root is not None:
        document["registry_root"] = str(registry_root)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")


def _refusal_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.ERROR and "scheduled overlay refused" in r.getMessage()
    ]


def test_the_scan_handler_is_built_with_no_argument() -> None:
    assert HandlerDelegationCheckRegression() is not None


def test_the_dev_build_handler_is_built_with_no_argument() -> None:
    assert HandlerDevBuildRecord() is not None


def test_a_partial_set_of_ports_is_refused() -> None:
    with pytest.raises(ValueError, match="every port"):
        HandlerDelegationCheckRegression(
            settings=settings(), claims=InMemoryClaims({}), seen=InMemorySeenStore()
        )
    with pytest.raises(ValueError, match="both"):
        HandlerDevBuildRecord(runtime_lane="dev")


def test_the_scan_with_no_record_and_so_no_registry_root_does_not_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    clock: Clock,
) -> None:
    monkeypatch.delenv(OVERLAY_FILE_ENV, raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    handler = HandlerDelegationCheckRegression()
    for _ in range(120):
        assert handler.handle(TICK) is None
        clock.seconds += 1
    lines = _refusal_lines(caplog)
    assert len(lines) == 1
    assert "registry_root" in lines[0]


def test_an_overlay_that_names_no_registry_root_does_not_run_and_logs_each_cause(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    clock: Clock,
) -> None:
    overlay = tmp_path / "overlay.yaml"
    _write_overlay(overlay, None)
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    handler = HandlerDelegationCheckRegression()
    assert handler.handle(TICK) is None
    assert handler.handle(TICK) is None
    overlay.write_text("alarm_lane: only\n", encoding="utf-8")
    clock.seconds += 60
    assert handler.handle(TICK) is None
    assert handler.handle(TICK) is None
    lines = _refusal_lines(caplog)
    assert len(lines) == 2
    assert "registry_root" in lines[0]
    assert "invalid" in lines[1]


def test_a_refused_settings_read_is_retried_once_a_minute_and_then_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, clock: Clock
) -> None:
    overlay = tmp_path / "overlay.yaml"
    _write_overlay(overlay, None)
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    reads: list[float] = []

    def counted_load() -> ModelRegressionSettings:
        reads.append(clock.seconds)
        return load_settings()

    class ScanStartedError(Exception):
        pass

    def opened(*_args: object, **_kwargs: object) -> None:
        raise ScanStartedError

    monkeypatch.setattr(handler_module, "load_settings", counted_load)
    monkeypatch.setattr(handler_module, "open_ports", opened)
    handler = HandlerDelegationCheckRegression()
    for _ in range(60):
        assert handler.handle(TICK) is None
        clock.seconds += 1
    assert reads == [1000.0]
    assert handler.handle(TICK) is None
    assert reads == [1000.0, 1060.0]
    _write_overlay(overlay, tmp_path)
    clock.seconds += 59
    assert handler.handle(TICK) is None
    assert len(reads) == 2
    clock.seconds += 1
    with pytest.raises(ScanStartedError):
        handler.handle(TICK)
    assert len(reads) == 3


def _count_scans(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[int, list[datetime]]:
    """An overlay the handler can run on, and the tick time of every scan that opens its ports."""
    overlay = tmp_path / "overlay.yaml"
    _write_overlay(overlay, tmp_path)
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    interval = load_settings().scan_interval_seconds
    scans: list[datetime] = []

    @contextmanager
    def counted_ports(
        _settings: ModelRegressionSettings, *, now: datetime, **_kwargs: object
    ) -> Iterator[RegressionPorts]:
        scans.append(now)
        yield RegressionPorts(
            runs=InMemoryRunSource({}),
            changes=InMemoryChangeSource(),
            claims=InMemoryClaims({}),
            seen=InMemorySeenStore(),
            publisher=RecordingPublisher(),
        )

    monkeypatch.setattr(handler_module, "open_ports", counted_ports)
    return interval, scans


def _tick(second: int) -> ModelRegressionScanRequest:
    return ModelRegressionScanRequest(now=NOW + timedelta(seconds=second), write=False)


def test_one_second_ticks_scan_once_per_declared_scan_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, clock: Clock
) -> None:
    """The shared runtime tick arrives every second; only one per scan interval reads the runs (OMN-28211)."""
    interval, scans = _count_scans(monkeypatch, tmp_path)
    handler = HandlerDelegationCheckRegression()
    results = []
    for second in range(interval * 2 + 1):
        results.append(handler.handle(_tick(second)))
        clock.seconds += 1
    assert scans == [NOW + timedelta(seconds=interval * n) for n in range(3)]
    assert sum(1 for r in results if r is not None) == 3


def test_the_dev_build_handler_keeps_a_build_in_the_file_the_overlay_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    document = yaml.safe_load((NODE / "overlay.example.yaml").read_text("utf-8"))
    document["registry_root"] = str(tmp_path)
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    request = ModelRebuildCompletedObserved(
        git_sha="a" * 40, completed_at=NOW, runtime_lane="dev"
    )
    recorded = HandlerDevBuildRecord().handle(request)
    assert recorded.recorded is True
    kept = tmp_path / "state/delegation-check-regression/dev-builds.jsonl"
    assert kept.is_file()
    assert "a" * 40 in kept.read_text("utf-8")


def test_explicit_ports_are_used_as_given() -> None:
    rig = Rig({})
    handler = HandlerDelegationCheckRegression(
        settings=rig.settings,
        runs=InMemoryRunSource({}),
        changes=InMemoryChangeSource(),
        claims=InMemoryClaims({}),
        seen=InMemorySeenStore(),
        publisher=RecordingPublisher(),
    )
    result = handler.handle(ModelRegressionScanRequest(now=NOW, write=False))
    assert result is not None
    assert result.events == ()


def test_a_replayed_tick_backlog_does_not_scan_faster_than_the_declared_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, clock: Clock
) -> None:
    """A consumer behind on ticks reads hours of tick time in seconds; the runs are read once per real interval (OMN-28211)."""
    interval, scans = _count_scans(monkeypatch, tmp_path)
    handler = HandlerDelegationCheckRegression()
    for second in range(interval * 20):
        handler.handle(_tick(second))
        clock.seconds += 0.001
    assert scans == [NOW]
    clock.seconds += interval
    assert handler.handle(_tick(interval * 20)) is not None
    assert scans == [NOW, NOW + timedelta(seconds=interval * 20)]
