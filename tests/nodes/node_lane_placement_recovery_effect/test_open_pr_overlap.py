# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane open-pull-request check agrees with its writers (OMN-27766).

Three recorded disagreements, each with the rows it was seen on:

* plugin-repo#2488 and #2489 both covered one ticket; ``required_cells`` wrote the second under
  ``cites-pr=`` and the check then refused it, because a cite never lifts a ticket overlap.
* a ``kind: analysis`` brief opens no pull request and was refused as if it did.
* a lane whose runner wrote a lane-end STATUS row stayed a live holder for 120 minutes.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lane_placement_recovery_effect.handlers import (
    handler_open_pr_overlap as overlap,
)
from omnimarket.nodes.node_lane_placement_recovery_effect.handlers.handler_open_pr_overlap import (
    HandlerOpenPrOverlap,
    ModelOpenPrLimits,
    ModelOpenPrOverlapResult,
    ModelOpenPrOverlay,
    item_verdicts,
    open_pr_check,
    open_pr_holders,
    required_cells,
)

pytestmark = pytest.mark.unit

REPO = "plugin-repo"
TICKET = "OMN-27626"
OVERLAY = ModelOpenPrOverlay(
    refuse_on=("branch", "ticket", "files", "fix-site"),
    warn_on=(),
    max_listed=5,
    state_max_age_s=900,
    idle_hours=24,
)
LIMITS = ModelOpenPrLimits(holder_live_minutes=120, git_diff_timeout_s=30)
NOW = datetime(2026, 12, 16, 21, 30, 0, tzinfo=UTC)
AS_OF = "2026-12-16T21:30:00Z"
CLAIM_TEMPLATE = (
    "2026-12-16T21:30:00Z | CLAIM | lane=q-new-1 | actor=claude | model=sonnet | "
    f"ticket={TICKET} | repo={REPO} | pr={REPO}#2488 | worktree=none | scope=x"
)


def pr_record(number: int, title: str, head_ref: str) -> dict[str, Any]:
    return {
        "facts": {
            "state": "OPEN",
            "draft": False,
            "title": title,
            "head_ref": head_ref,
            "head_sha": "",
            "updated_at": "2026-12-16T21:00:00Z",
        }
    }


STATE = {
    f"{REPO}#2488": pr_record(2488, f"{TICKET}: first", "omn-27626-first"),
    f"{REPO}#2489": pr_record(2489, f"{TICKET}: second", "omn-27626-second"),
}


def ledger(*rows: str) -> Callable[[str], tuple[int, str, str]]:
    """A ``grep -Hn`` over fixed rows: every row that holds the pattern, as ``ledger.md:<n>:<row>``."""

    def grep(pattern: str) -> tuple[int, str, str]:
        out = [
            f"ledger.md:{n}:{row}" for n, row in enumerate(rows, 1) if pattern in row
        ]
        return 0, "\n".join(out), ""

    return grep


def no_children(_: str) -> dict[str, Any] | None:
    return {"children": {"nodes": []}}


def run_check(
    prose: str, grep: Callable[[str], tuple[int, str, str]], claim: str = CLAIM_TEMPLATE
) -> ModelOpenPrOverlapResult:
    return open_pr_check(
        prose,
        TICKET,
        claim,
        no_children,
        prs=STATE,
        state_age_s=10,
        overlay=OVERLAY,
        now=NOW,
        grep=grep,
        as_of=AS_OF,
        handler=HandlerOpenPrOverlap(),
        limits=LIMITS,
    )


def test_required_cells_roundtrip() -> None:
    grep = ledger()
    cells = required_cells(
        TICKET,
        REPO,
        flags_of=lambda _: [],
        issue=None,
        prs=STATE,
        claim_text=CLAIM_TEMPLATE,
        grep=grep,
        as_of=AS_OF,
        read_ticket=no_children,
        limits=LIMITS,
    )
    assert cells["continues"] == [f"{REPO}#2488"]
    assert cells["supersedes"] == [f"{REPO}#2489"]
    assert cells["held"] == []
    brief = f"continues-pr={cells['continues'][0]} " + " ".join(
        f"supersedes-pr={k}" for k in cells["supersedes"]
    )
    result = run_check(brief, grep)
    assert result.refusals == ()


def test_cites_still_refuse_the_second_pull_request() -> None:
    """Positive control: a brief that cites the second pull request instead is refused, as before."""
    result = run_check(f"continues-pr={REPO}#2488 cites-pr={REPO}#2489", ledger())
    assert any(f"{REPO}#2489" in r and "already covers" in r for r in result.refusals)


BRIEF_NO_CELLS = "## 2. Task\nfix it\n"


def test_analysis_overlap_is_a_warning() -> None:
    plain = run_check(BRIEF_NO_CELLS, ledger())
    assert plain.refusals, "a brief not marked analysis keeps its refusals"
    analysis = run_check("kind: analysis\n" + BRIEF_NO_CELLS, ledger())
    assert analysis.refusals == ()
    assert any(f"{REPO}#2488" in w for w in analysis.warnings)


def test_analysis_holder_finding_is_a_warning() -> None:
    holder = (
        "2026-12-16T21:10:00Z | CLAIM | lane=q-other-1 | actor=claude | model=sonnet | "
        f"ticket={TICKET} | repo={REPO} | pr={REPO}#2488 | worktree=none | scope=x"
    )
    brief = f"## 2. Task\nlook at {REPO}#2488\n"
    plain = run_check(brief, ledger(holder))
    assert any("q-other-1" in r for r in plain.refusals)
    analysis = run_check("kind: analysis\n" + brief, ledger(holder))
    assert analysis.refusals == ()
    assert any("q-other-1" in w for w in analysis.warnings)


LANE = "q-hnd2488-2110"
HND_CLAIM = (
    f"2026-12-16T20:30:00Z | CLAIM | lane={LANE} | actor=claude | model=sonnet | "
    f"ticket={TICKET} | repo={REPO} | pr={REPO}#2488 | worktree=none | scope=hold 2488"
)
HND_ENDED = (
    f"2026-12-16T21:06:04Z | STATUS | lane={LANE} | actor=script:onex-remote-lane | "
    f"detached lane {LANE} ended status=no-host; nothing placed"
)


def test_ended_status_releases() -> None:
    now = datetime(2026, 12, 16, 21, 20, 0, tzinfo=UTC)
    live, _ = item_verdicts(TICKET, "ticket", ledger(HND_CLAIM), now, dead_after=120)
    assert [v["state"] for v in live] == ["OWNED-LIVE"], (
        "positive control: the CLAIM alone holds"
    )
    after, _ = item_verdicts(
        TICKET, "ticket", ledger(HND_CLAIM, HND_ENDED), now, dead_after=120
    )
    assert after == []
    assert (
        open_pr_holders(
            f"{REPO}#2488",
            "omn-27626-first",
            f"{TICKET}: first",
            CLAIM_TEMPLATE,
            ledger(HND_CLAIM, HND_ENDED),
            AS_OF,
            no_children,
            None,
            limits=LIMITS,
        )
        == ()
    )


def test_ended_status_of_another_lane_does_not_release() -> None:
    other = HND_ENDED.replace(LANE, "q-someone-else")
    live, _ = item_verdicts(
        TICKET,
        "ticket",
        ledger(HND_CLAIM, other),
        datetime(2026, 12, 16, 21, 20, 0, tzinfo=UTC),
        dead_after=120,
    )
    assert [v["state"] for v in live] == ["OWNED-LIVE"]


def test_ended_status_before_a_new_claim_does_not_release() -> None:
    newer = HND_CLAIM.replace("2026-12-16T20:30:00Z", "2026-12-16T21:10:00Z")
    live, _ = item_verdicts(
        TICKET,
        "ticket",
        ledger(HND_CLAIM, HND_ENDED, newer),
        datetime(2026, 12, 16, 21, 20, 0, tzinfo=UTC),
        dead_after=120,
    )
    assert [v["state"] for v in live] == ["OWNED-LIVE"]


def test_contract_binds_the_handler_and_the_window_is_the_callers() -> None:
    """The node contract names the handler, and the holder read uses the window the caller passes."""
    contract = yaml.safe_load(
        (Path(overlap.__file__).parents[1] / "contract.yaml").read_text()
    )
    bound = contract["in_process_handlers"]["open_pr_overlap"]["handler"]
    assert bound == {
        "module": overlap.__name__,
        "class": HandlerOpenPrOverlap.__name__,
    }
    window = 45
    claim = (
        "2026-12-16T18:00:00Z | CLAIM | lane=q-old-1 | actor=claude | model=sonnet | "
        f"ticket={TICKET} | repo={REPO} | pr={REPO}#2488 | worktree=none | scope=x"
    )
    claimed_at = datetime(2026, 12, 16, 18, 0, 0, tzinfo=UTC)

    def holders(age_min: int) -> tuple[str, ...]:
        as_of = claimed_at + timedelta(minutes=age_min)
        return open_pr_holders(
            f"{REPO}#2488",
            "",
            "",
            CLAIM_TEMPLATE,
            ledger(claim),
            as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
            lambda _ticket: None,
            None,
            limits=ModelOpenPrLimits(holder_live_minutes=window, git_diff_timeout_s=1),
        )

    assert holders(window)
    assert holders(window + 1) == ()
