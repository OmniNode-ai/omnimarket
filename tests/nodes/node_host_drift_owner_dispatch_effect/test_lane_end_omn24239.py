# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An owner lane that never started or ended gets its next step on the following pass (OMN-24239, AC24).

The pass runs over the real ledger query port (``LedgerQueryLiveLanes``) with a fake ledger command, so the
rows a lane wrote are what decides.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.inmemory_adapters import (
    InMemoryBriefPreparer,
    InMemoryDispatchRecord,
    InMemoryDriftOpenItems,
    InMemoryLanePlacer,
    InMemoryParkNotice,
    NullSilentHosts,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.runtime_adapters import (
    LedgerQueryLiveLanes,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.handlers.handler_host_drift_owner_dispatch import (
    HandlerHostDriftOwnerDispatch,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelDriftOwnerRequest,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.overlay import (
    ModelDriftOwnerOverlay,
)

from .support import CLAUDE_DIR, NODE, NOW, RUNNER_PATH, item

pytestmark = pytest.mark.unit

CAUSE = "host-drift:h-example:env-file:host-env"
STEP = timedelta(minutes=45)


class FakeLedger:
    """Answers the two ledger query shapes from a list of rows."""

    def __init__(self) -> None:
        self.rows: list[dict[str, str]] = []

    def claim(self, lane: str) -> None:
        self._add("CLAIM", lane, f"cause={CAUSE}")

    def terminal(self, lane: str, cells: str) -> None:
        self._add("TERMINAL", lane, cells)

    def _add(self, kind: str, lane: str, cells: str) -> None:
        text = f"2026-11-13T16:05:00Z | {kind} | lane={lane} | {cells}"
        self.rows.append({"row_type": kind, "row_lane": lane, "text": text})

    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        request = json.loads(kwargs["input"])
        if request["query"] == "open-claims":
            closed = {r["row_lane"] for r in self.rows if r["row_type"] == "TERMINAL"}
            answer: dict[str, Any] = {
                "lines": [
                    f"OPEN-CLAIM lane={r['row_lane']} x | cause={CAUSE}"
                    for r in self.rows
                    if r["row_type"] == "CLAIM" and r["row_lane"] not in closed
                ]
            }
        else:
            answer = {
                "rows": [
                    r
                    for r in self.rows
                    if r["row_type"] in request["kinds"]
                    and request.get("lane", r["row_lane"]) == r["row_lane"]
                    and request.get("term", "") in r["text"]
                ]
            }
        return subprocess.CompletedProcess(
            argv, 0, stdout=json.dumps(answer), stderr=""
        )


class World:
    def __init__(
        self, *, record: dict[str, str] | None = None, follow_up: bool = True
    ) -> None:
        document = yaml.safe_load(
            (NODE / "overlay.example.yaml").read_text(encoding="utf-8")
        )
        document.pop("lane_follow_up", None)
        if follow_up:
            document["lane_follow_up"] = {
                "claim_bound_seconds": 1800,
                "max_lanes_per_window": 3,
            }
        overlay = ModelDriftOwnerOverlay.model_validate(document)
        self.now: datetime = NOW
        self.ledger = FakeLedger()
        self.record = InMemoryDispatchRecord(record)
        self.briefs = InMemoryBriefPreparer()
        self.runner = InMemoryLanePlacer(self.briefs)
        self.notices = InMemoryParkNotice()
        self.handler = HandlerHostDriftOwnerDispatch(
            overlay=overlay,
            items=InMemoryDriftOpenItems("h-example", (item(),)),
            live=LedgerQueryLiveLanes(
                ("ledger",), 72, 50, 30, lambda: self.now, run=self.ledger
            ),
            silent=NullSilentHosts(),
            record=self.record,
            briefs=self.briefs,
            runner=self.runner,
            runner_path=RUNNER_PATH,
            claude_dir=CLAUDE_DIR,
            clock=lambda: self.now,
            notices=self.notices,
        )

    def run(self, *, after: timedelta = timedelta()) -> Any:
        self.now += after
        return self.handler.handle(ModelDriftOwnerRequest(dry_run=False))

    def first_lane(self) -> str:
        (lane,) = self.run().lanes
        return str(lane.lane)


def test_a_lane_with_no_claim_past_the_bound_gets_a_successor() -> None:
    w = World()
    first = w.first_lane()
    assert w.run(after=timedelta(minutes=10)).lanes == ()
    (successor,) = w.run(after=STEP).lanes
    assert successor.started
    assert successor.lane != first
    assert first in w.briefs.briefs[f"{successor.lane}-brief.md"]


def test_a_claimed_lane_with_no_terminal_is_left_running() -> None:
    w = World()
    w.ledger.claim(w.first_lane())
    assert w.run(after=STEP).lanes == ()


@pytest.mark.parametrize("outcome", ["partial", "failed"])
def test_a_partial_or_failed_lane_gets_a_successor_with_its_terminal(
    outcome: str,
) -> None:
    w = World()
    first = w.first_lane()
    w.ledger.claim(first)
    w.ledger.terminal(first, f"outcome={outcome} | LEFT-MARKER-7")
    (successor,) = w.run(after=timedelta(minutes=5)).lanes
    assert "LEFT-MARKER-7" in w.briefs.briefs[f"{successor.lane}-brief.md"]


def test_at_most_three_lanes_per_cause_per_window() -> None:
    w = World()
    for _ in range(6):
        w.run(after=STEP)
    assert len(w.runner.placed) == 3
    w.run(after=timedelta(hours=25))
    assert len(w.runner.placed) == 4


def test_a_blocked_lane_gets_no_successor_and_one_msg_naming_the_blocker() -> None:
    w = World()
    first = w.first_lane()
    w.ledger.claim(first)
    w.ledger.terminal(first, "outcome=blocked | blocker=waits on DECISION_X")
    for _ in range(3):
        assert w.run(after=STEP).lanes == ()
    assert w.notices.sent == [(CAUSE, ("DECISION_X",))]
    assert "blocker=waits on DECISION_X" in w.notices.reasons[0]


def test_the_fingerprint_is_the_blocker_cell_alone() -> None:
    ledger = FakeLedger()
    ledger.claim("lane-a")
    ledger.terminal(
        "lane-a", "outcome=blocked | blocker=no RUNNER_POOL | FRICTION OMN noted"
    )
    live = LedgerQueryLiveLanes(("ledger",), 72, 50, 30, lambda: NOW, run=ledger)
    assert live.read((CAUSE,)).stopped_blockers == {CAUSE: "no RUNNER_POOL"}


def test_a_handed_off_lane_is_left_as_before() -> None:
    w = World()
    first = w.first_lane()
    w.ledger.claim(first)
    w.ledger.terminal(first, "outcome=handed-off")
    assert w.run(after=STEP).lanes == ()
    assert w.notices.sent == []


def test_an_old_record_with_no_lane_name_loads_and_holds_the_window() -> None:
    w = World(record={CAUSE: "2026-11-13T10:00:00Z"})
    assert w.run().lanes == ()


def test_the_record_keeps_the_lane_name_beside_the_stamp() -> None:
    w = World()
    first = w.first_lane()
    assert w.record.record[CAUSE] == "2026-11-13T16:00:00Z"
    assert w.record.record[f"{CAUSE}#lane"] == first


def test_without_the_overlay_section_the_pass_runs_and_follows_nothing_up() -> None:
    w = World(follow_up=False)
    w.first_lane()
    assert w.run(after=STEP).lanes == ()
