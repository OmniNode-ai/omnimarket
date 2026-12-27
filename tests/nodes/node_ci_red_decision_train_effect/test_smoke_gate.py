# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5: the full run does not start when the smoke's throughput says the train split misses the window."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_ci_red_decision_train_effect.train_support import (
    RecordedBackend,
    handler_with,
    request,
)

pytestmark = pytest.mark.unit


# 100 train examples at 2.0 per second is 50 s per epoch.
@pytest.mark.parametrize(("epochs", "window"), [(1, 49), (2, 99)])
async def test_too_slow_never_starts_the_full_run(
    tmp_path: Path, epochs: int, window: int
) -> None:
    backend = RecordedBackend()
    receipt = await handler_with(backend).handle(
        request(tmp_path, epochs=epochs, train_window_s=window)
    )
    assert (receipt.ok, receipt.reason) == (False, "train_split_will_not_fit_window")
    assert receipt.projected_train_seconds == 50 * epochs
    assert backend.calls == ["smoke"]


async def test_exactly_filling_the_window_starts(tmp_path: Path) -> None:
    backend = RecordedBackend()
    receipt = await handler_with(backend).handle(request(tmp_path, train_window_s=50))
    assert receipt.ok
    assert backend.calls == ["smoke", "train"]


@pytest.mark.parametrize("rate", [0.0, -1.0, float("nan"), float("inf")])
async def test_unmeasured_throughput_never_starts(tmp_path: Path, rate: float) -> None:
    backend = RecordedBackend(examples_per_second=rate)
    receipt = await handler_with(backend).handle(request(tmp_path))
    assert (receipt.ok, receipt.reason) == (False, "smoke_throughput_unmeasured")
    assert backend.calls == ["smoke"]


async def test_smoke_operation_reports_and_stops(tmp_path: Path) -> None:
    backend = RecordedBackend()
    receipt = await handler_with(backend).handle(request(tmp_path, operation="smoke"))
    assert receipt.ok
    assert receipt.projected_train_seconds == 50
    assert backend.calls == ["smoke"]
