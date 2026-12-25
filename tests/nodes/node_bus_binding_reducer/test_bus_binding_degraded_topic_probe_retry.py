# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A topic probe that times out is retried with backoff before the binding falls back (OMN-27122).

The durable bus answered its health read, but the probe of the required topics timed out once. That used to
degrade the binding and write an exception row for a bus that was healthy a moment later. The probe is retried
inside the contract's bound; a probe that keeps failing still writes exactly one row.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.handlers.bus_binding import outbox, recovery, select
from omnimarket.models.bus_binding import EnumBusBinding
from tests.nodes.node_bus_binding_reducer.test_bus_binding_degraded_retry_window import (
    TIMEOUT_S,
    _Clock,
    _queue_rows,
    _TimesOutThenAnswers,
)
from tests.unit.bus_binding.test_bus_binding_fallback import LANE
from tests.unit.bus_binding.test_bus_binding_fallback import (
    workspace as workspace,
)

pytestmark = pytest.mark.unit


class _Probe:
    """A topic probe that raises TimeoutError for its first ``failures`` calls, then reports nothing missing."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    async def __call__(self, durable: ProtocolLabRunBus) -> tuple[str, ...]:
        del durable
        self.calls += 1
        if self.calls <= self.failures:
            raise TimeoutError("topic probe timed out")
        return ()


def _open(
    probe: _Probe, workspace: Path, state: Path
) -> contextlib.AbstractAsyncContextManager[select.BoundBus]:
    clock = _Clock()
    bus = _TimesOutThenAnswers(clock, heal_at=0.0)
    probe_clock = clock
    return select.open_bound_bus(
        bus="kafka",
        lane=LANE,
        kafka_bootstrap=None,
        workspace_root=workspace,
        state_dir=state,
        timeout_s=TIMEOUT_S,
        open_bus=bus,
        now=lambda: datetime(2026, 12, 14, 7, 0, 0, tzinfo=UTC),
        announce=lambda _: None,
        pending_outbox=lambda: outbox.pending_count(state),
        sleep=probe_clock.sleep,
        missing_topics=probe,
    )


async def test_bus_binding_degraded_mechanized_a_probe_timeout_once_is_retried_and_writes_no_row(
    workspace: Path, tmp_path: Path
) -> None:
    probe = _Probe(failures=1)
    async with _open(probe, workspace, tmp_path) as bound:
        assert bound.decision.binding is EnumBusBinding.DURABLE
        assert bound.decision.degraded is False
    assert probe.calls == 2
    assert _queue_rows(tmp_path) == []


async def test_bus_binding_degraded_mechanized_a_probe_failing_past_the_bound_writes_exactly_one_row(
    workspace: Path, tmp_path: Path
) -> None:
    probe = _Probe(failures=10**6)
    async with _open(probe, workspace, tmp_path) as bound:
        assert bound.decision.degraded is True
        assert bound.decision.binding is EnumBusBinding.INMEMORY
    assert probe.calls == recovery.health_read_policy().attempts
    assert len(_queue_rows(tmp_path)) == 1
