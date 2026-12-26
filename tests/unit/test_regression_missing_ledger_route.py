# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A tick with no ledger route refuses once an hour and raises nothing; a tick with a route reads the ledger (OMN-26963)."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.inmemory_adapters import (
    InMemoryChangeSource,
    InMemoryClaims,
    InMemoryRunSource,
    InMemorySeenStore,
    RecordingPublisher,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ledger_rows import (
    resolve_row_source,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ports import (
    RegressionPorts,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
    handler_delegation_check_regression as module,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionScanRequest,
    ModelRegressionSettings,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelLedgerQuery
from tests.unit.regression_support import settings

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
ROUTE_ENV = "EXAMPLE_LEDGER_READ_COMMAND"


@pytest.fixture(autouse=True)
def _fresh_refusals() -> Iterator[None]:
    module.REFUSED_AT.clear()
    yield
    module.REFUSED_AT.clear()


class _Clock:
    """The handler's process clock, moved to each tick's time: the ticks here are minutes apart in real time too."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def monotonic(self) -> float:
        return self.seconds


CLOCK = _Clock()


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    CLOCK.seconds = 0.0
    monkeypatch.setattr(module, "time", CLOCK)


def _settings(tmp_path: Path, route: dict[str, object]) -> ModelRegressionSettings:
    return settings(ledger_read=route, registry_root=tmp_path)


def _tick(at: datetime) -> ModelRegressionScanRequest:
    CLOCK.seconds = (at - NOW).total_seconds()
    return ModelRegressionScanRequest(now=at)


def test_a_tick_with_no_route_raises_nothing_and_logs_one_line_per_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(ROUTE_ENV, raising=False)
    cfg = _settings(
        tmp_path,
        {
            "route": "command",
            "command_env": ROUTE_ENV,
            "timeout_seconds": 60,
            "row_limit": 100,
        },
    )
    monkeypatch.setattr(module, "load_settings", lambda: cfg)
    monkeypatch.setattr(
        module,
        "BusRegressionPublisher",
        lambda *_: contextlib.nullcontext(RecordingPublisher()),
    )
    handler = module.HandlerDelegationCheckRegression()
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        for minute in range(0, 60, 5):
            result = handler.handle(_tick(NOW + timedelta(minutes=minute)))
            assert result.events == ()
            assert result.publish_failures == ()
        assert len([r for r in caplog.records if ROUTE_ENV in r.getMessage()]) == 1
        handler.handle(_tick(NOW + timedelta(minutes=61)))
        assert len([r for r in caplog.records if ROUTE_ENV in r.getMessage()]) == 2


def test_a_tick_with_a_route_reads_the_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = tmp_path / "ledger.md"
    ledger.write_text("", encoding="utf-8")
    monkeypatch.setenv("EXAMPLE_LEDGER_FILE", str(ledger))
    cfg = _settings(
        tmp_path,
        {
            "route": "file",
            "path_env": "EXAMPLE_LEDGER_FILE",
            "timeout_seconds": 60,
            "row_limit": 100,
        },
    )
    monkeypatch.setattr(module, "load_settings", lambda: cfg)
    reads: list[str | None] = []

    @contextmanager
    def fake_open_ports(
        s: ModelRegressionSettings, **_: object
    ) -> Iterator[RegressionPorts]:
        answer = resolve_row_source(s.ledger_read).read(
            ModelLedgerQuery(
                since=NOW - timedelta(hours=1), until=NOW, row_type="CLAIM"
            )
        )
        reads.append(answer.error)
        yield RegressionPorts(
            runs=InMemoryRunSource({}),
            changes=InMemoryChangeSource(()),
            claims=InMemoryClaims(None),
            seen=InMemorySeenStore(),
            publisher=RecordingPublisher(),
        )

    monkeypatch.setattr(module, "open_ports", fake_open_ports)
    result = module.HandlerDelegationCheckRegression().handle(_tick(NOW))
    assert reads == [None]
    assert result.unread == ()
    assert module.REFUSED_AT == {}
