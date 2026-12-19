# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The four recorded TERMINALs of 2026-12-18: three close, omnimarket#6291 refuses for want of a merged superseder."""

from __future__ import annotations

from omnimarket.nodes.node_lane_verdict_close_effect.handlers.handler_lane_verdict_close import (
    HandlerLaneVerdictClose,
)
from omnimarket.nodes.node_lane_verdict_close_effect.models import ModelPrLive
from tests.nodes.node_lane_verdict_close_effect.support import (
    FakePrs,
    FakeWrites,
    claim,
    command,
    container_of,
    ledger,
    merged,
    open_pr,
    terminal,
)

CASES = (
    ("omnibase_infra#6793", "omnibase_infra#6767", "1" * 40),
    ("omnibase" + "_internal#1956", "omnibase" + "_internal#1929", "2" * 40),
    ("omnibase_infra#6564", "omnibase_infra#6565", "3" * 40),
    ("omnimarket#6291", "omnimarket#6290", "4" * 40),
)


def test_recorded_2026_12_18_closes_three_and_refuses_the_fourth() -> None:
    lines: list[str] = []
    live: dict[str, ModelPrLive | None] = {}
    for n, (pr, sup, head) in enumerate(CASES):
        lane = f"lane-{n}"
        lines += [claim(lane, pr), terminal(lane, sup, head)]
        live[pr] = open_pr(head)
        live[sup] = merged() if n < 3 else ModelPrLive(state="OPEN", head="9" * 40)
    led = ledger(*lines)
    writes = FakeWrites()
    result = HandlerLaneVerdictClose(container_of(led, FakePrs(live), writes)).handle(
        command("c-2")
    )
    by_pr = {r.pr: r for r in result.records}
    assert [by_pr[c[0]].verdict for c in CASES] == ["close"] * 3 + ["refuse"]
    assert "omnimarket#6290 is open, not merged" in by_pr["omnimarket#6291"].reason
    closed = [v.split("|")[0] for k, v in writes.calls if k == "close" or k == "claim"]
    assert not any("omnimarket#6291" in c for c in closed)
    assert writes.kinds().count("close") == 3
