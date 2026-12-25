# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856: a merged pull request that names the ticket closes it; nothing else gates."""

from __future__ import annotations

import pytest

from omnimarket.models.closeout_scope_overlay import (
    ModelCloseoutScopeOverlay,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_dry_run import (
    dry_run,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
    TicketFacts,
    criteria_report,
    decide,
    merged_from_watcher,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_rules import (
    merged_from_subjects,
    open_prs,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)

pytestmark = pytest.mark.unit

LEAF = TicketFacts(state="started", child_count=0, issue_class="")


@pytest.fixture
def overlay() -> ModelCloseoutScopeOverlay:
    return load_scope_overlay(None)


def _watcher(state: str, number: int, title: str, head: str) -> dict[str, object]:
    return {
        "prs": {
            f"r#{number}": {
                "facts": {
                    "state": state,
                    "repo": "repo_a",
                    "number": number,
                    "title": title,
                    "head_ref": head,
                }
            }
        }
    }


def test_merged_pr_naming_a_leaf_ticket_closes_it(
    overlay: ModelCloseoutScopeOverlay,
) -> None:
    merged = merged_from_subjects(
        "repo_a", ["OMN-26001: fix it (#812)", "other (#1)"], overlay
    )
    verdict = decide("OMN-26001", merged, {}, LEAF)
    assert (verdict.decision, verdict.merged) == ("close", ("repo_a#812",))


def test_head_branch_naming_the_ticket_counts() -> None:
    merged = merged_from_watcher(_watcher("MERGED", 9, "fix it", "x/omn-26002-fix"))
    assert decide("OMN-26002", merged, {}, LEAF).decision == "close"


@pytest.mark.parametrize(
    "facts",
    [TicketFacts("started", 4, ""), TicketFacts("started", 0, "epic")],
)
def test_an_umbrella_stays_open_with_a_merged_pr(facts: TicketFacts) -> None:
    verdict = decide("OMN-19998", {"OMN-19998": ["repo_a#1"]}, {}, facts)
    assert (verdict.decision, verdict.exception) == ("keep_open", "epic")


def test_a_ticket_with_another_open_pr_stays_open(
    overlay: ModelCloseoutScopeOverlay,
) -> None:
    opened = open_prs(_watcher("OPEN", 2, "OMN-26003: part two", "b"), overlay)
    verdict = decide("OMN-26003", {"OMN-26003": ["repo_a#1"]}, opened, LEAF)
    assert (verdict.decision, verdict.exception) == ("keep_open", "open-pr")
    assert verdict.open == ("repo_a#2",)


def test_no_merged_pr_and_already_closed_stay_as_they_are() -> None:
    assert decide("OMN-26004", {}, {}, LEAF).exception == "no-merged-pr"
    done = TicketFacts("completed", 0, "")
    assert (
        decide("OMN-26005", {"OMN-26005": ["repo_a#3"]}, {}, done).exception
        == "already-closed"
    )


def test_evidence_pr_and_direct_push_are_not_the_landing(
    overlay: ModelCloseoutScopeOverlay,
) -> None:
    prefix = overlay.evidence_subject_prefix
    assert (
        merged_from_subjects("repo_a", [f"{prefix}OMN-26006 bindings (#5)"], overlay)
        == {}
    )
    assert merged_from_subjects("repo_a", ["OMN-26007: direct push"], overlay) == {}


def test_criteria_are_a_report_never_a_gate() -> None:
    verdict = decide("OMN-26009", {"OMN-26009": ["repo_a#4"]}, {}, LEAF)
    assert verdict.decision == "close"
    assert criteria_report(["- [x] a", "- [ ] b"]) == {
        "met": 1,
        "unmet": 1,
        "unmet_labels": ["- [ ] b"],
    }


def test_dry_run_lists_close_and_the_exception_that_keeps_each_open(
    overlay: ModelCloseoutScopeOverlay,
) -> None:
    subjects = {"repo_a": ["OMN-1: a (#1)", "OMN-2: b (#2)", "OMN-3: c (#3)"]}
    state = _watcher("OPEN", 9, "OMN-3: c2", "h")
    facts = {"OMN-1": LEAF, "OMN-2": TicketFacts("started", 3, ""), "OMN-3": LEAF}
    out = dry_run(subjects, state, overlay, lambda t: facts[t])
    assert [c["ticket"] for c in out["would_close"]] == ["OMN-1"]
    assert out["kept_open"] == {"epic": ["OMN-2"], "open-pr": ["OMN-3"]}
