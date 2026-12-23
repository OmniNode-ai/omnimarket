# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every line the fill-tick producer stores passes the queue door's site check.

Each test builds a real git clone under a temporary ``OMNI_HOME`` and runs the CronJob's own entry, then puts each stored
line's brief through ``row_verdict``, the queue door's verdict, against the tree at the base branch.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    row_verdict,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import _issue, _Lab
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill_derives_site_omn28116 import (
    CRITERION,
    _run,
    _site,
    home,
)

__all__ = ["home"]

pytestmark = pytest.mark.unit

PRESENT = "src/omnimarket/handlers/named_thing.py"
ABSENT = "src/omnimarket/handlers/moved_away.py"
TREE = frozenset({PRESENT})


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-17427")


def _declaring(number: int, path: str, body: str = "") -> dict[str, Any]:
    return _issue(number, description=f"{_site(path)}\n\n{body}\n\n{CRITERION}")


def _site_refusals(lab: _Lab, number: int) -> list[str]:
    line = lane_queue.parse_line(lab.queue.document(f"q-sprint-omn-{number}") or "")
    refusals = row_verdict(
        f"OMN-{number}",
        "omnimarket",
        "-",
        line.brief,
        live_criteria=["AC1: the change does its thing -- falsifier: f"],
        base_tree=lambda _repo, _base: TREE,
        public_repos=(),
        parked={},
        now="2026-12-23T00:00:00Z",
    )
    return [r for r in refusals if r.startswith("SITE-UNDECLARED")]


def test_an_absent_declared_site_gives_way_to_a_named_path_at_the_base(
    tmp_path: Path, home: Path
) -> None:
    lab = _run(tmp_path, home, _declaring(9101, ABSENT, f"See `{PRESENT}`."))
    assert _site_refusals(lab, 9101) == []
    brief = lane_queue.parse_line(lab.queue.document("q-sprint-omn-9101") or "").brief
    assert _site(PRESENT) in brief
    assert ABSENT not in brief


def test_an_absent_declared_site_with_nothing_else_is_not_written(
    tmp_path: Path, home: Path
) -> None:
    lab = _run(tmp_path, home, _declaring(9102, ABSENT))
    assert lab.lanes() == []
    assert lab.kept()["floor"]["skipped"] == {"needs-site": 1}


def test_a_declared_site_present_at_the_base_is_kept(
    tmp_path: Path, home: Path
) -> None:
    lab = _run(tmp_path, home, _declaring(9103, PRESENT))
    assert _site_refusals(lab, 9103) == []


def test_a_declared_site_of_a_repository_this_host_does_not_hold_is_kept(
    tmp_path: Path, home: Path
) -> None:
    site = "fix-site: elsewhere@dev:src/thing.py"
    lab = _run(tmp_path, home, _issue(9104, description=f"{site}\n\n{CRITERION}"))
    brief = lane_queue.parse_line(lab.queue.document("q-sprint-omn-9104") or "").brief
    assert site in brief
