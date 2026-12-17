# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open-pull-request check agrees with the writers of its cells (OMN-27766).

Three disagreements, each with a replay and a control that keeps the old reading honest:
``required_cells`` wrote a second covering pull request under ``cites`` where the check refuses it; a brief
marked ``kind: analysis`` was refused as if it opened a pull request; and the holder read kept a lane live for
120 minutes after the runner's lane-end STATUS row.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_lane_placement_recovery_effect.handlers.handler_open_pr_overlap import (
    claim_ts,
    item_verdicts,
    open_pr_check,
    open_pr_holders,
    required_cells,
)

pytestmark = pytest.mark.unit

REPO = "omnimarket"
TICKET = "OMN-9001"
TICK = "2026-12-16T21:30:00Z"
NOW = datetime(2026, 12, 16, 21, 30, tzinfo=UTC)
CLAIM_TEXT = (
    "2026-12-16T21:00:00Z | CLAIM | lane=q-new-0001 | ticket=OMN-9001 | "
    f"repo={REPO} | pr={REPO}#10 | scope=fix"
)
HOLDER_CLAIM = (
    "2026-12-16T20:00:00Z | CLAIM | lane=q-hnd2488-2110 | ticket=OMN-9001 | "
    f"actor=claude:sonnet | host=h1 | pr={REPO}#10 | scope=continue the pull request"
)
LANE_END = (
    "2026-12-16T21:06:04Z | STATUS | lane=q-hnd2488-2110 | ticket=OMN-9001 | "
    "status=no-host | detached lane q-hnd2488-2110 ended status=no-host on host none "
    "exit=4; receipt /tmp/rlane.json"
)


def _no_ticket(_ticket: str) -> None:
    return None


def _no_flags(_issue: dict[str, object]) -> list[str]:
    return []


def _records() -> dict[str, dict[str, object]]:
    return {
        f"{REPO}#{n}": {
            "facts": {
                "state": "OPEN",
                "draft": False,
                "title": f"{TICKET}: part {n}",
                "head_ref": f"omn-9001-part-{n}",
                "body": "",
            }
        }
        for n in (10, 11)
    }


def _grep(rows: list[str]):  # type: ignore[no-untyped-def]
    def grep(pattern: str) -> tuple[int, str, str]:
        hits = [f"ledger.md:{i}:{r}" for i, r in enumerate(rows, 1) if pattern in r]
        return 0, "\n".join(hits), ""

    return grep


@pytest.fixture
def env(tmp_path: Path) -> Path:
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"last_tick": TICK, "prs": _records()}))
    reader = tmp_path / "reader.py"
    reader.write_text(f"def state_path():\n    return {str(state)!r}\n")
    return reader


def _cells(rows: list[str]) -> dict[str, list[str]]:
    return required_cells(
        TICKET,
        REPO,
        flags_of=_no_flags,
        issue=None,
        prs=_records(),
        claim_text=CLAIM_TEXT,
        grep=_grep(rows),
        as_of=TICK,
        read_ticket=_no_ticket,
    )


def test_required_cells_roundtrip(env: Path) -> None:
    reader = env
    cells = _cells([])
    assert cells["continues"] == [f"{REPO}#10"]
    assert cells["supersedes"] == [f"{REPO}#11"]
    assert "cites" not in cells
    assert cells["held"] == []
    brief = f"continues-pr={cells['continues'][0]}\nsupersedes-pr={cells['supersedes'][0]}\n"
    ok = open_pr_check(
        brief,
        TICKET,
        CLAIM_TEXT,
        _no_ticket,
        reader,
        now=NOW,
        grep=_grep([]),
        as_of=TICK,
    )
    assert ok.refusals == (), ok
    # control: the second pull request cited, as the merge base wrote it, is refused
    cited = f"continues-pr={REPO}#10\ncites-pr={REPO}#11\n"
    bad = open_pr_check(
        cited,
        TICKET,
        CLAIM_TEXT,
        _no_ticket,
        reader,
        now=NOW,
        grep=_grep([]),
        as_of=TICK,
    )
    assert any(f"{REPO}#11" in r for r in bad.refusals), bad


def test_analysis_overlap_is_a_warning(env: Path) -> None:
    reader = env
    holder = [
        HOLDER_CLAIM,
        "2026-12-16T21:20:00Z | STATUS | lane=q-hnd2488-2110 | working",
    ]
    brief = f"continues-pr={REPO}#10\n"
    kwargs = {"now": NOW, "grep": _grep(holder), "as_of": TICK}
    plain = open_pr_check(brief, TICKET, CLAIM_TEXT, _no_ticket, reader, **kwargs)
    assert plain.refusals, plain  # control: held by a live lane, refused today
    marked = open_pr_check(
        "kind: analysis\n" + brief,
        TICKET,
        CLAIM_TEXT,
        _no_ticket,
        reader,
        **kwargs,
    )
    assert marked.refusals == (), marked
    assert any("q-hnd2488-2110" in w for w in marked.warnings), marked
    # overlap with no cell at all: refused unmarked, a warning when marked
    bare = open_pr_check(
        "",
        TICKET,
        CLAIM_TEXT,
        _no_ticket,
        reader,
        now=NOW,
        grep=_grep([]),
        as_of=TICK,
    )
    assert bare.refusals, bare
    bare_marked = open_pr_check(
        "kind: analysis\n",
        TICKET,
        CLAIM_TEXT,
        _no_ticket,
        reader,
        now=NOW,
        grep=_grep([]),
        as_of=TICK,
    )
    assert bare_marked.refusals == ()
    assert bare_marked.warnings, bare_marked


def test_ended_status_releases() -> None:
    now = claim_ts(TICK)
    live = item_verdicts(
        f"{REPO}#10", "pr-held", _grep([HOLDER_CLAIM]), now, dead_after=120
    )[0]
    assert [v["state"] for v in live] == [
        "OWNED-LIVE"
    ]  # control: CLAIM alone reads live
    rows = [HOLDER_CLAIM, LANE_END]
    assert (
        item_verdicts(f"{REPO}#10", "pr-held", _grep(rows), now, dead_after=120)[0]
        == []
    )
    assert (
        open_pr_holders(
            f"{REPO}#10",
            "omn-9001-part-10",
            f"{TICKET}: part 10",
            CLAIM_TEXT,
            _grep(rows),
            TICK,
            _no_ticket,
            None,
        )
        == ()
    )
    # a CLAIM written after the lane-end row holds again
    again = [
        *rows,
        HOLDER_CLAIM.replace("2026-12-16T20:00:00Z", "2026-12-16T21:10:00Z"),
    ]
    assert open_pr_holders(
        f"{REPO}#10", "", "", CLAIM_TEXT, _grep(again), TICK, _no_ticket, None
    )
