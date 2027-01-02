# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The repair step for red pull requests starts no second worker on a change a lane holds (OMN-28580).

The claims are ledger rows read by the fill's own lane read, so a claim of any starter and under any ticket is seen.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    ModelLaneRows,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers import handler_floor_backfill
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import T0, _issue, _Lab
from tests.nodes.node_lane_fill_tick_effect.test_open_change_lines_omn28003 import (
    FILE,
    _change,
    _git,
    _head,
    _lab,
    _stored,
    _write,
)
from tests.nodes.node_lane_fill_tick_effect.test_stage_seconds_omn28003 import (
    _line as _queued,
)
from tests.nodes.node_lane_fill_tick_effect.test_stage_seconds_omn28003 import (
    _TimedLab,
)
from tests.nodes.node_lane_fill_tick_effect.test_unworked_repair_lines_omn28126 import (
    _notice,
    _NoticeLab,
)

pytestmark = pytest.mark.unit


def _registry(tmp_path: Path) -> Path:
    """A registry folder whose omnimarket clone has one commit on dev."""
    clone = tmp_path / "home" / "omnimarket"
    clone.mkdir(parents=True)
    _git(clone, "init", "-q")
    _write(clone, {FILE: "x = 1\n"})
    _git(clone, "commit", "-q", "-m", "start")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    return tmp_path / "home"


def _claim(cells: str) -> dict[str, str]:
    stamp = (T0 - timedelta(minutes=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "row_type": "CLAIM",
        "row_lane": "landing-L71165",
        "raw_row": f"{stamp} | CLAIM | lane=landing-L71165 | {cells}",
    }


def test_repair_skips_a_held_change(tmp_path: Path) -> None:
    tree = _registry(tmp_path)
    head = _head(tree, "OMN-9001")
    change = _change(1, head, ticket="OMN-9001")
    # Another ticket, no run id and no remote-lane marker: the landing controller's own CLAIM.
    row = _claim("ticket=OMN-19998 | actor=script:landing-controller | pr=omnimarket#1")
    reader = tmp_path / "reader.py"
    reader.write_text(
        "import json\n"
        f"print(json.dumps({ {'status': 'ok', 'truncated': False, 'rows': [row]}!r}))\n"
    )
    config: dict[str, Any] = runtime_lane_queue_fill.load_queue_config(str(tmp_path))[
        "lane_rows"
    ]
    environ = {config["command_env"]: f"{sys.executable} {reader}"}
    lab = _lab(tmp_path, tree, [_issue(9001)], [change])
    ready_made = lab._read_lanes

    def read(since: datetime, until: datetime, /) -> ModelLaneRows:
        held = runtime_lane_queue_fill.lane_rows(config, since, until, environ)
        return ready_made(since, until)._replace(pr_holders=held.pr_holders)

    lab._read_lanes = read
    assert lab.run() == 0
    assert _stored(lab) == [], lab.kept()["floor"]
    assert lab.kept()["floor"]["skipped"]["open-claimed"] == 1


@pytest.mark.parametrize(
    ("held", "stored"),
    [
        pytest.param(ModelPrHolder(readers=("q-reader",)), True, id="only-read"),
        pytest.param(ModelPrHolder(seconds=("q-second",)), False, id="second-writes"),
    ],
)
def test_the_repair_step_counts_only_a_holder_that_writes(
    tmp_path: Path, held: ModelPrHolder, stored: bool
) -> None:
    tree = _registry(tmp_path)
    change = _change(1, _head(tree, "OMN-9001"), ticket="OMN-9001")
    lab = _lab(tmp_path, tree, [_issue(9001)], [change])
    ready_made = lab._read_lanes

    def read(since: datetime, until: datetime, /) -> ModelLaneRows:
        return ready_made(since, until)._replace(pr_holders={"omnimarket#1": held})

    lab._read_lanes = read
    assert lab.run() == 0
    assert bool(_stored(lab)) is stored, lab.kept()["floor"]


def test_a_held_change_leaves_the_floor_backfill_to_read_tickets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []
    built = handler_floor_backfill.ModelQueueBackfillRequest

    def noted(**kwargs: Any) -> Any:
        asked.append(kwargs["live_claim_tickets"])
        return built(**kwargs)

    monkeypatch.setattr(handler_floor_backfill, "ModelQueueBackfillRequest", noted)
    lab = _Lab(tmp_path, [_issue(9001)])
    ready_made = lab._read_lanes

    def read(since: datetime, until: datetime, /) -> ModelLaneRows:
        return ready_made(since, until)._replace(
            pr_holders={"omnimarket#1": ModelPrHolder(writers=("q-live",))}
        )

    lab._read_lanes = read
    assert lab.run() == 0
    assert sorted(lab.lanes()) == ["q-sprint-omn-9001"], lab.kept()["floor"]
    assert asked == [[]]


def test_a_queued_line_is_checked_again_by_the_fill_tick_before_its_start(
    tmp_path: Path,
) -> None:
    # This pass can read no claims before the start, so the line waits.
    lab = _TimedLab(
        tmp_path, queued=_queued("q-a", "OMN-9001", p0=True, pr="omnimarket#7")
    )
    assert lab.tick() == 0
    assert lab.sent == []
    row = lab.queue.row("q-a") or {}
    assert str(row["reason"]).startswith("not started: the claims could not be read")


def test_a_refused_pass_still_names_the_waiting_p0_lines(tmp_path: Path) -> None:
    lab = _TimedLab(tmp_path, queued=_queued("q-a", "OMN-9001", p0=True))
    lab.unreadable = True
    assert lab.tick() != 0
    assert any(left.startswith("q-a: ") for left in lab.kept()["p0_unplaced"]), (
        lab.kept()
    )


def test_a_held_change_gets_no_unworked_repair_line(tmp_path: Path) -> None:
    home = _registry(tmp_path)
    head = _head(home, "OMN-9001")
    ref, record = _change(1, head, ticket="OMN-9001", cls="pending")
    lab = _NoticeLab(tmp_path, [_issue(9001)], running=30)
    watcher = tmp_path / "watcher.json"
    watcher.write_text(
        json.dumps({"operator": "op-login", "prs": {ref: record}}), encoding="utf-8"
    )
    lab.environ = {
        "OMNI_HOME": str(home),
        "ONEX_PR_WATCHER_STATE": str(watcher),
        "ONEX_UMBRELLA_TICKETS": "OMN-17427",
    }
    lab.notices = (_notice(ref, head),)
    ready_made = lab._read_lanes

    def read(since: datetime, until: datetime, /) -> ModelLaneRows:
        return ready_made(since, until)._replace(
            pr_holders={ref.lower(): ModelPrHolder(writers=("q-live",))}
        )

    lab._read_lanes = read
    assert lab.run() == 0
    assert lab.lanes() == [], lab.kept()["floor"]
