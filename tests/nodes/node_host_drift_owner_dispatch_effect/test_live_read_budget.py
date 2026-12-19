# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A per-cause ledger read that times out leaves that cause unread; the pass still ends (OMN-27916)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from subprocess import CompletedProcess

import pytest

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.runtime_adapters import (
    LedgerQueryLiveLanes,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
TIMED_OUT = "Error: Work-ledger read refused (TimeoutError)\n"


def _answer(argv: list[str], payload: dict[str, object]) -> CompletedProcess[str]:
    return CompletedProcess(argv, 0, json.dumps(payload) + "\n", "")


class Ledger:
    """A stand-in bus read command: the point read answers, rows reads answer or time out; each request costs ``cost`` seconds."""

    def __init__(
        self, *, rows_time_out: bool = False, points_time_out: bool = False
    ) -> None:
        self.rows_time_out = rows_time_out
        self.points_time_out = points_time_out
        self.cost = 0.0
        self.elapsed = 0.0
        self.requests: list[dict[str, object]] = []

    def clock(self) -> datetime:
        return NOW + timedelta(seconds=self.elapsed)

    def __call__(self, argv: list[str], **kwargs: object) -> CompletedProcess[str]:
        request = json.loads(str(kwargs["input"]))
        self.requests.append(request)
        self.elapsed += self.cost
        is_point = request["query"] == "open-claims"
        if (is_point and self.points_time_out) or (not is_point and self.rows_time_out):
            return CompletedProcess(argv, 1, "", TIMED_OUT)
        if is_point:
            return _answer(argv, {"lines": [], "next_cursor": None})
        return _answer(argv, {"rows": []})

    def rows_reads(self) -> int:
        return sum(1 for r in self.requests if r["query"] == "rows")


def _live(ledger: Ledger, **extra: float) -> LedgerQueryLiveLanes:
    run: Callable[..., CompletedProcess[str]] = ledger
    return LedgerQueryLiveLanes(
        ("onex-example", "ledger", "query"),
        72,
        50,
        30,
        ledger.clock,
        run,
        lambda: "11111111-1111-4111-8111-111111111111",
        **extra,
    )


def test_a_cause_read_that_times_out_is_unread_and_the_read_does_not_raise() -> None:
    ledger = Ledger(rows_time_out=True)
    live = _live(ledger).read(("cause-a",))
    assert live.unread_causes == ("cause-a",)
    assert live.covered_causes == ()


def test_after_one_cause_read_timed_out_no_further_rows_read_is_made() -> None:
    ledger = Ledger(rows_time_out=True)
    live = _live(ledger).read(("cause-a", "cause-b", "cause-c"))
    assert ledger.rows_reads() == 1
    assert live.unread_causes == ("cause-a", "cause-b", "cause-c")


def test_a_point_read_that_times_out_leaves_every_cause_unread_and_does_not_raise() -> (
    None
):
    # The top-of-hour slots of 2026-12-19 ended exit 3: the open-claims point read itself timed out and its error
    # left the reader, so the pass ended before it held any cause back (OMN-27916).
    ledger = Ledger(points_time_out=True)
    live = _live(ledger).read(("cause-a", "cause-b"))
    assert live.unread_causes == ("cause-a", "cause-b")
    assert live.covered_causes == ()
    assert ledger.rows_reads() == 0


def test_a_point_read_whose_command_outlives_its_bound_leaves_every_cause_unread() -> (
    None
):
    def hangs(argv: list[str], **kwargs: object) -> CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 30)

    live = LedgerQueryLiveLanes(
        ("onex-example", "ledger", "query"),
        72,
        50,
        30,
        lambda: NOW,
        hangs,
        lambda: "11111111-1111-4111-8111-111111111111",
    ).read(("cause-a",))
    assert live.unread_causes == ("cause-a",)


def test_a_point_read_cursor_that_does_not_advance_leaves_every_cause_unread() -> None:
    def stuck(argv: list[str], **kwargs: object) -> CompletedProcess[str]:
        return _answer(argv, {"lines": [], "next_cursor": "same"})

    live = LedgerQueryLiveLanes(
        ("onex-example", "ledger", "query"),
        72,
        50,
        30,
        lambda: NOW,
        stuck,
        lambda: "11111111-1111-4111-8111-111111111111",
    ).read(("cause-a",))
    assert live.unread_causes == ("cause-a",)


def test_the_read_budget_stops_the_cause_reads_it_has_no_time_for() -> None:
    ledger = Ledger()
    ledger.cost = 40.0
    live = _live(ledger, read_budget_seconds=100).read(("c1", "c2", "c3", "c4", "c5"))
    # The point read took 40 s; c1's read fits (40 + 30 <= 100) and takes 40 s more; c2 would end past 100 s.
    assert ledger.rows_reads() == 1
    assert live.unread_causes == ("c2", "c3", "c4", "c5")


def test_with_no_budget_every_cause_is_read() -> None:
    ledger = Ledger()
    ledger.cost = 40.0
    live = _live(ledger).read(("c1", "c2", "c3"))
    assert ledger.rows_reads() == 3
    assert live.unread_causes == ()


def test_a_cause_whose_lane_read_timed_out_is_held_back_never_dispatched_blind() -> (
    None
):
    from omnimarket.nodes.node_host_drift_owner_dispatch_effect.handlers.handler_host_drift_owner_dispatch import (
        cause_key_of,
    )
    from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
        ModelDriftOwnerRequest,
    )

    from .support import item, overlay, rig

    one = item()
    control = rig((one,)).handler.handle(ModelDriftOwnerRequest(dry_run=False))
    assert len(control.lanes) == 1  # positive control: unheld, the cause is dispatched

    r = rig((one,))
    r.live.unread_causes = (cause_key_of(one, overlay().alarm),)
    result = r.handler.handle(ModelDriftOwnerRequest(dry_run=False))
    assert result.lanes == ()
    assert r.record.load() == {}
