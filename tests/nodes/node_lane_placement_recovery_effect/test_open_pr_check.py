# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane open-pull-request check agrees with its writers (OMN-27766).

Recorded cases: two pull requests of one ticket came back as continues and cites and the second was refused; a brief
marked ``kind: analysis`` was refused as if it opened a pull request; a lane held its pull request for 120 minutes after the
runner wrote its lane-end STATUS row.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lane_placement_recovery_effect.handlers.handler_open_pr_check import (
    HandlerOpenPrOverlap,
    item_verdicts,
    open_pr_check,
    open_pr_subject,
    open_prs_in_state,
    required_cells,
)
from omnimarket.nodes.node_lane_placement_recovery_effect.models.model_open_pr_overlap import (
    ModelOpenPrOverlapRequest,
    ModelOpenPrOverlay,
)

pytestmark = pytest.mark.unit

REPO = "omnimarket"
TICKET = "OMN-27626"
OVERLAY = ModelOpenPrOverlay(
    ("branch", "ticket", "files", "fix-site"), ("files",), 5, 900
)


def _record(number: int) -> dict[str, Any]:
    return {
        "facts": {
            "state": "OPEN",
            "title": f"{TICKET}: pull request {number}",
            "head_ref": f"omn-27626-p{number}",
            "body": "",
            "base": "dev",
        }
    }


PRS = {f"{REPO}#10": _record(10), f"{REPO}#11": _record(11)}


def _no_rows(_pattern: str) -> tuple[int, str, str]:
    return 0, "", ""


def _cells() -> dict[str, list[str]]:
    return required_cells(
        TICKET,
        REPO,
        flags_of=lambda _issue: [],
        issue=None,
        prs=PRS,
        claim_text="",
        grep=_no_rows,
        as_of="2026-12-18T00:00:00Z",
        read_ticket=lambda _ticket: None,
    )


def _judge(prose: str, holders: dict[str, tuple[str, ...]]) -> Any:
    subject = open_pr_subject(prose, TICKET, REPO)
    prs = open_prs_in_state(PRS, REPO)
    return HandlerOpenPrOverlap().handle(
        ModelOpenPrOverlapRequest(
            REPO, subject, False, prs, 0, OVERLAY, holders, (f"{REPO}#10",)
        )
    )


def test_required_cells_roundtrip() -> None:
    cells = _cells()
    assert cells["continues"] == [f"{REPO}#10"]
    assert cells["supersedes"] == [f"{REPO}#11"]
    assert cells["cites"] == []
    prose = "\n".join(
        [f"continues-pr={k}" for k in cells["continues"]]
        + [f"supersedes-pr={k}" for k in cells["supersedes"]]
    )
    result = _judge(prose, {f"{REPO}#10": (), f"{REPO}#11": ()})
    assert result.refusals == (), result


def test_required_cells_one_pull_request_stays_continues() -> None:
    cells = required_cells(
        TICKET,
        REPO,
        flags_of=lambda _issue: [],
        issue=None,
        prs={f"{REPO}#10": _record(10)},
        claim_text="",
        grep=_no_rows,
        as_of="2026-12-18T00:00:00Z",
        read_ticket=lambda _ticket: None,
    )
    assert (cells["continues"], cells["supersedes"]) == ([f"{REPO}#10"], [])


def test_analysis_overlap_is_a_warning() -> None:
    holders: dict[str, tuple[str, ...]] = {f"{REPO}#10": (), f"{REPO}#11": ()}
    plain = _judge("## 2. Task\n\nkind: code\n", holders)
    assert plain.refusals, "an unmarked brief keeps its refusal"
    marked = _judge("## 2. Task\n\nkind: analysis\n", holders)
    assert marked.refusals == ()
    assert any(f"{REPO}#10" in w for w in marked.warnings), marked


def test_analysis_holder_finding_is_a_warning() -> None:
    held = {f"{REPO}#10": ("lane q-x (live CLAIM)",), f"{REPO}#11": ()}
    prose = f"continues-pr={REPO}#10\nsupersedes-pr={REPO}#11\n"
    assert _judge(prose, held).refusals
    marked = _judge("kind: analysis\n" + prose, held)
    assert marked.refusals == ()
    assert any("q-x" in w for w in marked.warnings), marked


def test_analysis_open_pr_check_missing_claim_cell_is_a_warning(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"last_tick": "2026-12-18T00:00:00Z", "prs": PRS}))
    reader = tmp_path / "reader.py"
    reader.write_text(f"def state_path():\n    return {str(state)!r}\n")
    # the line's own CLAIM names no pr= cell for the continued pull request
    claim = (
        f"2026-12-18T00:00:00Z | CLAIM | lane=q-me | ticket={TICKET} | repo={REPO} |"
    )
    now = datetime(2026, 12, 18, 0, 1, tzinfo=UTC)

    def check(prose: str) -> Any:
        return open_pr_check(
            prose,
            TICKET,
            claim,
            lambda _t: None,
            reader,
            OVERLAY,
            HandlerOpenPrOverlap().handle,
            None,
            now,
            grep=_no_rows,
            as_of="2026-12-18T00:01:00Z",
        )

    prose = f"continues-pr={REPO}#10\nsupersedes-pr={REPO}#11\n"
    assert check(prose).refusals
    marked = check("kind: analysis\n" + prose)
    assert marked.refusals == ()
    assert any("no pr=" in w for w in marked.warnings), marked


LANE = "q-hnd2488-2110"
PR_KEY = "other-repo#2488"


def _grep_rows(*rows: str) -> Any:
    def grep(_pattern: str) -> tuple[int, str, str]:
        return 0, "".join(f"ROLLING.md:{n}:{r}\n" for n, r in enumerate(rows, 1)), ""

    return grep


CLAIM_ROW = (
    f"2026-12-16T20:50:00Z | CLAIM | lane={LANE} | ticket=OMN-27626 | "
    f"pr={PR_KEY} | scope=fix"
)
ENDED_ROW = (
    f"2026-12-16T21:06:04Z | STATUS | lane={LANE} | src=remote-lane | "
    f"detached lane {LANE} ended status=no-host engine_rc=4"
)


def _verdicts(*rows: str) -> list[dict[str, Any]]:
    now = datetime(2026, 12, 16, 21, 30, tzinfo=UTC)
    found, _ = item_verdicts(PR_KEY, "pr-held", _grep_rows(*rows), now, dead_after=120)
    return found


def test_ended_status_releases() -> None:
    assert [v["state"] for v in _verdicts(CLAIM_ROW)] == ["OWNED-LIVE"]
    assert _verdicts(CLAIM_ROW, ENDED_ROW) == []


def test_ended_status_of_another_lane_does_not_release() -> None:
    other = ENDED_ROW.replace(f"lane {LANE} ended", "lane q-other-1 ended")
    other = other.replace(f"lane={LANE}", "lane=q-other-1")
    assert [v["state"] for v in _verdicts(CLAIM_ROW, other)] == ["OWNED-LIVE"]


def test_ended_status_before_the_claim_does_not_release() -> None:
    early = ENDED_ROW.replace("2026-12-16T21:06:04Z", "2026-12-16T20:00:00Z")
    assert [v["state"] for v in _verdicts(early, CLAIM_ROW)] == ["OWNED-LIVE"]
