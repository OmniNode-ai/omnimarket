# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The report refuses a ledger read with missing history (OMN-28005).

On 2026-12-23 the loader answered ``ok`` with 5,969 rows of 116,258, and the daily report printed a baseline of no tickets
and counted old tickets as new. A whole day with fewer rows than the contract's floor was not read: no report is printed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes as runtime,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config,
)

pytestmark = pytest.mark.unit

SINCE = datetime(2026, 12, 1, 23, 26, 0, tzinfo=UTC)
NOW = "2026-12-06T12:00:00Z"
FLOOR = load_rsd_arm_outcomes_config(runtime.CONTRACT_PATH).history_min_rows_per_day


def _day(day: int, count: int) -> list[str]:
    start = datetime(2026, 12, day, tzinfo=UTC)
    return [
        f"{start + timedelta(seconds=n):%Y-%m-%dT%H:%M:%SZ} | STATUS | lane=lane-{n} | green"
        for n in range(count)
    ]


def _run(monkeypatch: pytest.MonkeyPatch, rows: list[str]) -> int:
    def loader(argv: list[str]) -> int:
        print("\n".join(rows))
        return 0

    monkeypatch.setattr(runtime, "rows_loader_main", loader)
    return runtime.main(["--ledger-since", f"{SINCE:%Y-%m-%dT%H:%M:%SZ}", "--now", NOW])


def test_every_whole_day_at_the_floor_prints_the_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [line for day in (2, 3, 4, 5) for line in _day(day, FLOOR)]
    assert _run(monkeypatch, rows) == 0
    assert "arm=baseline" in capsys.readouterr().out


def test_a_day_below_the_floor_prints_no_report_and_names_the_days(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        *_day(2, FLOOR),
        *_day(3, 3),
        *_day(5, FLOOR),
    ]
    assert _run(monkeypatch, rows) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "2 whole days from 2026-12-03 to 2026-12-04" in captured.err


def test_the_partial_first_day_and_the_report_day_are_not_judged(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        *_day(1, 1),
        *(line for day in (2, 3, 4, 5) for line in _day(day, FLOOR)),
        *_day(6, 1),
    ]
    assert _run(monkeypatch, rows) == 0
    capsys.readouterr()
