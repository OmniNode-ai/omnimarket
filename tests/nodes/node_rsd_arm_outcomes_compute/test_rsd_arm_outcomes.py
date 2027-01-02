# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_arm_outcomes_compute: per-arm outcomes, the baseline, `unread`, the pre-registered primary outcome (OMN-28005)."""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_rsd_arm_outcomes_compute import NodeRsdArmOutcomesCompute
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config as load_config,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.handler_rsd_arm_outcomes import (
    PRIMARY_OUTCOME,
    HandlerRsdArmOutcomes,
    parse_rows,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    EnumComparisonState,
    EnumRsdArm,
    ModelArmReport,
    ModelPrFact,
    ModelPrSource,
    ModelReceiptFact,
    ModelReceiptSource,
    ModelReopenFact,
    ModelReopenSource,
    ModelRowsSource,
    ModelRsdArmOutcomesRequest,
    ModelRsdArmOutcomesResult,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.runtime_rsd_arm_outcomes import (
    CONTRACT_PATH,
    _watcher_source,
    main,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fixture_ledgers_hold_no_full_days(monkeypatch: pytest.MonkeyPatch) -> None:
    """These fixture ledgers are a few rows; the history floor has its own tests (test_rsd_arm_outcomes_history_floor)."""
    from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
        runtime_rsd_arm_outcomes as runtime,
    )

    load = runtime.load_rsd_arm_outcomes_config
    monkeypatch.setattr(
        runtime,
        "load_rsd_arm_outcomes_config",
        lambda path: load(path).model_copy(update={"history_min_rows_per_day": 0}),
    )


ADOPTION = datetime(2026, 12, 20, 23, 26, tzinfo=UTC)
NOW = datetime(2027, 1, 26, 12, 0, tzinfo=UTC)  # after the reading date of the contract
READ = NOW - timedelta(minutes=3)
NODE_DIR = CONTRACT_PATH.parent
ROOT = NODE_DIR.parents[3]


def _t(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _claim(
    at: datetime,
    lane: str,
    ticket: str,
    arm: str | None = None,
    actor: str = "claude:sonnet:workflow-lane",
) -> str:
    cell = f" | arm={arm}" if arm else ""
    return f"{_t(at)} | CLAIM | lane={lane} | principal=p | ticket={ticket} | actor={actor} | model=lane-model{cell} | repo=omnimarket | worktree=none | est ~1 lane-hours; displaces nothing; ({ticket}) | work"


def _terminal(
    at: datetime,
    lane: str,
    ticket: str,
    claimed: datetime,
    outcome: str = "done",
    extra: str = "",
    text: str = "finished",
) -> str:
    return f"{_t(at)} | TERMINAL | lane={lane} | principal=p | ticket={ticket} | friction=none | closes-CLAIM={_t(claimed)} | outcome={outcome}{extra} | {text}"


def _handoff(at: datetime, lane: str, ticket: str) -> str:
    return f"{_t(at)} | MSG | from={lane} | principal=p | to=landing-controller | id={_t(at)}-{lane} | ticket={ticket} | repo=omnimarket | pr=omnimarket#1 | head=abc | needs=land | text"


def _lane(
    ticket: str,
    start: datetime,
    hours: float,
    arm: str | None,
    outcome: str = "done",
    handoff_after: float | None = 0.9,
    **kw: str,
) -> list[str]:
    """One lane on a ticket: CLAIM, an optional hand-off MSG, TERMINAL."""
    lane = f"lane-{ticket[4:]}"
    rows = [_claim(start, lane, ticket, arm)]
    if handoff_after is not None:
        rows.append(
            _handoff(start + timedelta(hours=handoff_after * hours), lane, ticket)
        )
    rows.append(
        _terminal(start + timedelta(hours=hours), lane, ticket, start, outcome, **kw)
    )
    return rows


def _pr(
    ticket: str,
    number: int,
    merged_after_hours: float,
    start: datetime,
    green: bool | None = True,
    reds: int | None = 0,
) -> ModelPrFact:
    return ModelPrFact(
        repository="omnimarket",
        number=number,
        tickets=(ticket,),
        merged_at=start + timedelta(hours=merged_after_hours),
        required_green_at_merge=green,
        reds_after_handoff=reds,
    )


D1 = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)
B1 = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)


def _scenario() -> tuple[list[str], list[ModelPrFact], list[ModelReopenFact]]:
    rows: list[str] = []
    # baseline: two tickets of the current process before the adoption, one with a refused first hand-off
    rows += _lane("OMN-27001", B1, 2.0, None)
    rows += _lane("OMN-27002", B1 + timedelta(days=1), 4.0, None, handoff_after=None)
    rows.append(
        _claim(B1, "lane-standing", "OMN-17427")
    )  # a standing ticket: excluded, counted
    # rsd arm
    rows += _lane(
        "OMN-28006", D1, 2.0, "rsd", extra=" | rsd-check=READY"
    )  # accepted first, merged green, no reopen
    rows += _lane(
        "OMN-28007",
        D1,
        3.0,
        "rsd",
        handoff_after=None,
        extra=" | rsd-check=BLOCKED",
        text="Handoff refused NOT-READY control-proof",
    )  # refused first
    rows.append(_handoff(D1 + timedelta(hours=3.5), "lane-28007", "OMN-28007"))
    rows += _lane(
        "OMN-28008",
        D1,
        1.5,
        "rsd",
        outcome="blocked",
        handoff_after=None,
        extra=" | blocker=AC3 has no independent check | rsd-check=BLOCKED",
        text="blocked",
    )
    rows.append(
        _terminal(
            D1 + timedelta(hours=1.6),
            "lane-28008-dup",
            "OMN-28008",
            D1 - timedelta(hours=9),
        )
    )  # a TERMINAL that closes no CLAIM of the ledger
    # control arm
    rows += _lane(
        "OMN-28010", D1, 2.0, "control"
    )  # merged green, reopened inside 7 days
    rows += _lane("OMN-28015", D1, 2.0, "control")  # merged, green unread
    # a review lane on a control-number ticket (arm=none, justified by its pr=)
    review = _lane("OMN-28030", D1, 1.0, "none")
    review[0] = review[0].replace(
        " | arm=none", " | arm=none | work-kind=review | pr=omnimarket#5"
    )
    rows += review
    prs = [
        _pr("OMN-27001", 1, 3.0, B1, reds=1),
        _pr("OMN-28006", 2, 2.5, D1),
        _pr("OMN-28007", 3, 4.0, D1, reds=2),
        _pr("OMN-28010", 4, 2.5, D1),
        _pr("OMN-28015", 5, 2.5, D1, green=None),
    ]
    reopens = [
        ModelReopenFact(ticket="OMN-27001"),
        ModelReopenFact(ticket="OMN-28006"),
        ModelReopenFact(ticket="OMN-28007"),
        ModelReopenFact(ticket="OMN-28010", reopened_at=D1 + timedelta(days=2)),
        ModelReopenFact(ticket="OMN-28015"),
    ]
    return rows, prs, reopens


def _request(
    ledger_rows: list[str],
    prs: list[ModelPrFact] | None,
    reopens: list[ModelReopenFact] | None,
    **over: object,
) -> ModelRsdArmOutcomesRequest:
    fields: dict[str, object] = {
        "now": NOW,
        # the contract's own config with the install recorded at the adoption, as the change that records it does
        "config": load_config(CONTRACT_PATH).model_copy(
            update={"installed_at": ADOPTION}
        ),
        "rows": ModelRowsSource(
            read_at=READ,
            basis="ledger rows",
            covers_from=ADOPTION - timedelta(days=80),
            rows=tuple(ledger_rows),
        ),
        "pull_requests": None
        if prs is None
        else ModelPrSource(read_at=READ, basis="PR watcher", pull_requests=tuple(prs)),
        "receipts": ModelReceiptSource(
            read_at=READ,
            basis="delegation receipts",
            receipts=(
                ModelReceiptFact(
                    ticket="OMN-28006", tokens_in=1000, tokens_out=200, cost_usd=0.5
                ),
                ModelReceiptFact(
                    ticket="OMN-28007", tokens_in=400, tokens_out=100, cost_usd=0.25
                ),
                ModelReceiptFact(
                    ticket="OMN-28010", tokens_in=50, tokens_out=None, cost_usd=None
                ),
            ),
        ),
        "reopens": None
        if reopens is None
        else ModelReopenSource(
            read_at=READ, basis="Linear history", tickets=tuple(reopens)
        ),
    }
    fields.update(over)
    return ModelRsdArmOutcomesRequest.model_validate(fields)


def _result(prs: bool = True, reopens: bool = True) -> ModelRsdArmOutcomesResult:
    rows, pr_facts, reopen_facts = _scenario()
    return _handler().handle(
        _request(rows, pr_facts if prs else None, reopen_facts if reopens else None)
    )


def _handler() -> HandlerRsdArmOutcomes:
    return HandlerRsdArmOutcomes()


def _arm(result: ModelRsdArmOutcomesResult, arm: EnumRsdArm) -> ModelArmReport:
    return next(r for r in result.arms if r.arm is arm)


def test_the_config_is_read_from_the_contract_and_fails_closed(tmp_path: Path) -> None:
    config = load_config(CONTRACT_PATH)
    assert (
        config.adoption_at,
        config.baseline_days,
        config.holdout_modulus,
        config.reopen_window_days,
        config.min_tickets_per_arm,
    ) == (
        datetime(2026, 12, 20, 23, 26, tzinfo=UTC),
        14,
        5,
        7,
        20,
    )
    bare = tmp_path / "contract.yaml"
    bare.write_text("name: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="config"):
        load_config(bare)


def test_rows_parse_into_cells_and_text_in_time_order() -> None:
    rows = parse_rows(
        [
            "not a row",
            "2026-12-21T02:00:00Z | MSG | from=a | to=landing-controller | ticket=OMN-1 | hello there",
            "2026-12-21T01:00:00Z | CLAIM | lane=a | ticket=OMN-1 | arm=rsd | est ~1 lane-hours; displaces x; (OMN-1) | work",
        ]
    )
    assert [r.kind for r in rows] == ["CLAIM", "MSG"]
    assert rows[0].cells["arm"] == "rsd"
    assert rows[0].text == "work"
    assert rows[0].tickets() == ("OMN-1",)


def test_each_ticket_lands_in_its_arm_and_the_standing_ticket_is_excluded() -> None:
    result = _result()
    counts = {r.arm: r.n_tickets for r in result.arms}
    assert counts == {
        EnumRsdArm.BASELINE: 2,
        EnumRsdArm.RSD: 3,
        EnumRsdArm.CONTROL: 3,
    }
    assert result.standing_excluded == 1
    assert (result.none_only, result.rsd_undelivered) == (1, 0)


def test_first_handoff_accepted_refused_and_none_are_counted_per_arm() -> None:
    result = _result()
    rsd, baseline = _arm(result, EnumRsdArm.RSD), _arm(result, EnumRsdArm.BASELINE)
    assert (rsd.handoff_first_accepted, rsd.handoff_first_refused, rsd.no_handoff) == (
        1,
        1,
        1,
    )
    assert (
        baseline.handoff_first_accepted,
        baseline.handoff_first_refused,
        baseline.no_handoff,
    ) == (1, 0, 1)


def test_lane_hours_run_from_the_claim_to_the_terminal_that_closes_it() -> None:
    rsd = _arm(_result(), EnumRsdArm.RSD)
    assert (
        rsd.lane_hours == 6.5
    )  # 2.0 + 3.0 + 1.5; the TERMINAL that closes no CLAIM adds none
    assert rsd.open_lanes == 0


def test_a_terminal_with_no_closes_claim_cell_ends_the_newest_open_claim_of_its_lane() -> (
    None
):
    rows = [
        _claim(D1, "lane-28006", "OMN-28006", "rsd"),
        f"{_t(D1 + timedelta(hours=2))} | TERMINAL | lane=lane-28006 | ticket=OMN-28006 | outcome=done | text",
    ]
    rsd = _arm(_handler().handle(_request(rows, [], [])), EnumRsdArm.RSD)
    assert (rsd.open_lanes, rsd.lane_hours) == (0, 2.0)


def test_an_unstamped_end_credits_the_ticket_of_its_start_not_its_own_first() -> None:
    rows = [
        _claim(D1, "lane-28006", "OMN-28006", "rsd"),
        f"{_t(D1 + timedelta(hours=2))} | TERMINAL | lane=lane-28006 | tickets=OMN-28010,OMN-28006 | outcome=blocked | rsd-check=NOT-READY | text",
    ]
    result = _handler().handle(_request(rows, [], []))
    rsd = _arm(result, EnumRsdArm.RSD)
    assert (rsd.n_tickets, rsd.lane_hours) == (1, 2.0)
    assert [blocked.ticket for blocked in rsd.blocked] == ["OMN-28006"]
    assert _arm(result, EnumRsdArm.CONTROL).lane_hours == 0.0


def test_the_pr_source_states_the_earliest_merge_it_holds() -> None:
    rows, prs, reopens = _scenario()
    source = ModelPrSource(
        read_at=READ, basis="PR watcher", covers_from=D1, pull_requests=tuple(prs)
    )
    result = _handler().handle(_request(rows, prs, reopens, pull_requests=source))
    assert (
        "covering from 2026-12-21T01:00:00Z (a merge before it reads as not merged)"
        in result.lines[0]
    )
    assert "covering from unread" in _result(prs=False).lines[0]


def test_an_unclosed_claim_counts_its_hours_to_the_last_row_its_lane_wrote() -> None:
    claim = _claim(D1, "lane-28006", "OMN-28006", "rsd")
    status = f"{_t(D1 + timedelta(hours=3))} | STATUS | lane=lane-28006 | principal=p | ticket=OMN-28006 | working"
    worked = _arm(_handler().handle(_request([claim, status], [], [])), EnumRsdArm.RSD)
    assert (worked.open_lanes, worked.lane_hours) == (1, 3.0)
    silent = _arm(_handler().handle(_request([claim], [], [])), EnumRsdArm.RSD)
    assert silent.lane_hours == 0.0, (
        "a lane that wrote nothing after its CLAIM has no visible work"
    )
    later = _handler().handle(
        _request([claim, status], [], [], now=NOW + timedelta(days=30))
    )
    assert _arm(later, EnumRsdArm.RSD).lane_hours == 3.0, (
        "the figure does not depend on when the report is run"
    )
    corrective = f"{_t(D1 + timedelta(hours=40))} | STATUS | lane=lane-28006 | principal=p | ticket=OMN-28006 | fixing after the merge"
    merged = _handler().handle(
        _request([claim, status, corrective], [_pr("OMN-28006", 2, 2.5, D1)], [])
    )
    assert _arm(merged, EnumRsdArm.RSD).lane_hours == 40.0, (
        "a corrective lane after the merge counts what it wrote, never a negative figure"
    )


def test_blocked_outcomes_name_their_missing_item() -> None:
    rsd = _arm(_result(), EnumRsdArm.RSD)
    assert rsd.blocked_count == 1
    assert (rsd.blocked[0].ticket, rsd.blocked[0].missing_item) == (
        "OMN-28008",
        "AC3 has no independent check",
    )


def test_closing_cause_reading_is_carried_on_the_blocked_outcome() -> None:
    long_cause = "lab placement refused " + "x" * 200
    cells = {
        "OMN-28006": " | blocker=Lab placement refused; next: rerun the unit",
        "OMN-28007": " | blocker=lab placement refused | reason=the head is stale",
        "OMN-28008": " | next=rerun the unit",
        "OMN-28009": f" | reason={long_cause}",
    }
    rows: list[str] = []
    for ticket, extra in cells.items():
        rows += _lane(
            ticket, D1, 1.0, "rsd", "blocked", None, extra=extra, text="free words"
        )
    blocked = _arm(
        _handler().handle(_request(rows, None, None)), EnumRsdArm.RSD
    ).blocked
    assert sorted(
        (b.ticket, b.missing_item, b.cause_label, b.source_cell, b.cause_state.value)
        for b in blocked
    ) == [
        (
            "OMN-28006",
            "Lab placement refused",
            "lab placement refused",
            "blocker",
            "named",
        ),
        ("OMN-28007", "ambiguous: cannot tell", "", "", "ambiguous"),
        ("OMN-28008", "cannot tell", "", "", "cannot-tell"),
        ("OMN-28009", long_cause[:160], long_cause, "reason", "named"),
    ]


def test_merges_reds_median_time_and_spend_come_from_their_sources() -> None:
    result = _result()
    rsd, control = _arm(result, EnumRsdArm.RSD), _arm(result, EnumRsdArm.CONTROL)
    assert (
        rsd.merged,
        rsd.not_merged,
        rsd.reds_after_handoff,
        rsd.median_claim_to_merge_hours,
    ) == (2, 1, 2, 3.25)
    assert (rsd.tokens_in, rsd.tokens_out, rsd.cost_usd) == (1400, 300, 0.75)
    assert (control.tokens_in, control.tokens_out, control.cost_usd) == (
        50,
        None,
        None,
    ), "a receipt with no metered output or cost is unread, never zero"


def test_the_primary_outcome_counts_clean_tickets_per_lane_hour_with_n() -> None:
    result = _result()
    rsd, control = _arm(result, EnumRsdArm.RSD), _arm(result, EnumRsdArm.CONTROL)
    assert (rsd.n_tickets, rsd.clean, rsd.clean_unknown, rsd.clean_pending_window) == (
        3,
        2,
        0,
        0,
    )
    assert rsd.clean_fraction == round(2 / 3, 4)
    assert rsd.clean_per_lane_hour == round(2 / 6.5, 4)
    assert (
        control.n_tickets,
        control.clean,
        control.clean_unknown,
        control.reopened_within_window,
    ) == (3, 0, 1, 1)
    assert control.clean_per_lane_hour == 0.0
    assert result.comparison.primary_outcome == PRIMARY_OUTCOME


def test_a_ticket_merged_inside_its_reopen_window_at_the_reading_counts_as_not_clean() -> (
    None
):
    rows = _lane("OMN-28006", D1, 2.0, "rsd")
    late_merge = _pr(
        "OMN-28006", 2, 32 * 24.0, D1
    )  # merged Jan 22: its window is open until Jan 29
    reopens = [ModelReopenFact(ticket="OMN-28006")]
    result = _handler().handle(_request(rows, [late_merge], reopens))
    rsd = _arm(result, EnumRsdArm.RSD)
    assert (rsd.n_mature, rsd.clean, rsd.clean_pending_window) == (1, 0, 1)
    assert "counts as not clean (1)" in result.comparison.line


def test_a_ticket_younger_than_the_maturity_never_decides_the_primary_outcome() -> None:
    rows, prs, reopens = _scenario()
    early = _handler().handle(_request(rows, prs, reopens, now=D1 + timedelta(days=3)))
    rsd = _arm(early, EnumRsdArm.RSD)
    assert (rsd.n_tickets, rsd.n_mature, rsd.lane_hours_mature, rsd.clean) == (
        3,
        0,
        0.0,
        0,
    )
    assert rsd.clean_fraction is None
    assert rsd.clean_per_lane_hour is None
    assert rsd.lane_hours == 6.5, (
        "its lane-hours still print; they just do not enter the primary outcome"
    )


def test_a_continuation_lane_on_a_ticket_stays_with_the_ticket_arm_and_adds_its_hours() -> (
    None
):
    rows = _lane("OMN-28006", D1, 2.0, "rsd")
    rows += [
        _claim(D1 + timedelta(hours=5), "lane-28006-fix", "OMN-28006", "none"),
        _terminal(
            D1 + timedelta(hours=9),
            "lane-28006-fix",
            "OMN-28006",
            D1 + timedelta(hours=5),
        ),
    ]
    result = _handler().handle(_request(rows, [], []))
    rsd = _arm(result, EnumRsdArm.RSD)
    assert (rsd.n_tickets, rsd.lane_hours) == (1, 6.0)
    assert result.none_only == 0
    assert result.assignment_violations == ()


def test_an_unread_source_prints_unread_and_is_never_zero() -> None:
    result = _result(prs=False, reopens=False)
    rsd = _arm(result, EnumRsdArm.RSD)
    assert (
        rsd.merged,
        rsd.not_merged,
        rsd.reds_after_handoff,
        rsd.median_claim_to_merge_hours,
        rsd.reopened_within_window,
    ) == (None,) * 5
    assert "merged=unread/3" in rsd.line
    assert "reds_after_handoff=unread" in rsd.line
    assert "reopened_7d=unread" in rsd.line
    assert result.comparison.state is EnumComparisonState.UNREAD


def test_no_verdict_is_stated_while_a_mature_ticket_has_an_unknown_fact() -> None:
    comparison = _result().comparison
    assert comparison.state is EnumComparisonState.UNKNOWN_FACTS
    assert "no verdict stated" in comparison.line
    assert "unknown facts 1" in comparison.line


def test_no_verdict_is_stated_below_the_minimum_mature_tickets_per_arm() -> None:
    rows, prs, reopens = _scenario()
    rows = [
        r for r in rows if "28012" not in r
    ]  # leave the unassigned ticket out: the share rule is tested apart
    known = [p.model_copy(update={"required_green_at_merge": True}) for p in prs]
    comparison = _handler().handle(_request(rows, known, reopens)).comparison
    assert comparison.state is EnumComparisonState.INSUFFICIENT_N
    assert (comparison.rsd_n, comparison.control_n, comparison.min_tickets_per_arm) == (
        3,
        3,
        20,
    )
    assert "no verdict stated" in comparison.line
    assert "difference_per_lane_hour=" in comparison.line


def test_fifty_tickets_picked_by_the_rule_leave_the_control_below_the_minimum() -> None:
    rows: list[str] = []
    prs: list[ModelPrFact] = []
    reopens: list[ModelReopenFact] = []
    for n in range(28100, 28150):
        ticket = f"OMN-{n}"
        arm = "control" if n % 5 == 0 else "rsd"
        rows += _lane(
            ticket, D1, 2.0, arm, extra=" | rsd-check=READY" if arm == "rsd" else ""
        )
        prs.append(_pr(ticket, n, 2.5, D1))
        reopens.append(ModelReopenFact(ticket=ticket))
    result = _handler().handle(_request(rows, prs, reopens))
    comparison = result.comparison
    assert (
        comparison.rsd_n,
        comparison.control_n,
        comparison.rsd_clean,
        comparison.control_clean,
    ) == (40, 10, 40, 10)
    assert comparison.state is EnumComparisonState.INSUFFICIENT_N
    assert result.assignment_violations == ()


def test_a_comparison_with_twenty_tickets_in_each_arm_is_reportable() -> None:
    rows: list[str] = []
    prs: list[ModelPrFact] = []
    reopens: list[ModelReopenFact] = []
    picked: dict[str, int] = {"rsd": 0, "control": 0}
    n = 29200
    while min(picked.values()) < 20:
        n += 1
        arm = "control" if n % 5 == 0 else "rsd"
        if picked[arm] == 20:
            continue
        picked[arm] += 1
        ticket = f"OMN-{n}"
        rows += _lane(
            ticket, D1, 2.0, arm, extra=" | rsd-check=READY" if arm == "rsd" else ""
        )
        prs.append(_pr(ticket, n, 2.5, D1))
        reopens.append(ModelReopenFact(ticket=ticket))
    comparison = _handler().handle(_request(rows, prs, reopens)).comparison
    assert (comparison.state, comparison.rsd_n, comparison.control_n) == (
        EnumComparisonState.REPORTABLE,
        20,
        20,
    )
    assert "counts only, no causal claim" in comparison.line
    assert comparison.difference_per_lane_hour == 0.0


def test_an_arm_the_ticket_number_does_not_pick_is_reported_and_the_ticket_stays_in_the_arm_its_number_picks() -> (
    None
):
    rows = _lane("OMN-28013", D1, 1.0, "control")  # the number picks rsd
    result = _handler().handle(_request(rows, [], []))
    assert result.assignment_violations == (
        "OMN-28013: arm=control but the ticket number picks arm=rsd",
    )
    assert (
        _arm(result, EnumRsdArm.RSD).n_tickets,
        _arm(result, EnumRsdArm.CONTROL).n_tickets,
    ) == (1, 0)
    assert result.rsd_undelivered == 1, (
        "an rsd-number ticket no rsd lane ran is counted, not dropped"
    )


def test_a_ticket_with_no_arm_cell_is_counted_in_the_arm_its_number_picks_and_flagged() -> (
    None
):
    rows = _lane("OMN-28012", D1, 1.0, None) + _lane("OMN-28015", D1, 1.0, None)
    result = _handler().handle(_request(rows, [], []))
    assert (
        _arm(result, EnumRsdArm.RSD).n_tickets,
        _arm(result, EnumRsdArm.CONTROL).n_tickets,
    ) == (1, 1)
    assert result.unassigned == 2
    assert (
        "OMN-28012: claimed after the install with no arm= cell (counted in the arm its number picks)"
        in result.assignment_violations
    )


def test_before_the_install_is_recorded_no_ticket_is_in_an_arm_and_no_verdict_is_stated() -> (
    None
):
    rows, prs, reopens = _scenario()
    uninstalled = load_config(CONTRACT_PATH).model_copy(update={"installed_at": None})
    result = _handler().handle(_request(rows, prs, reopens, config=uninstalled))
    assert (
        _arm(result, EnumRsdArm.RSD).n_tickets,
        _arm(result, EnumRsdArm.CONTROL).n_tickets,
    ) == (0, 0)
    assert result.before_install == 6
    assert result.comparison.state is EnumComparisonState.NOT_INSTALLED
    assert uninstalled.installed_at is None


def test_a_ticket_with_an_open_pull_request_is_not_merged_and_its_window_closes_a_full_window_after_its_last_merge() -> (
    None
):
    rows = _lane("OMN-28006", D1, 2.0, "rsd") + _lane("OMN-28007", D1, 2.0, "rsd")
    first = _pr("OMN-28006", 2, 2.5, D1)
    open_pr = ModelPrFact(repository="omnimarket", number=3, tickets=("OMN-28006",))
    corrective = _pr(
        "OMN-28007", 4, 2.5 + 24 * 6, D1
    )  # a later merge on a ticket that merged at hour 2.5
    first_of_two = _pr("OMN-28007", 5, 2.5, D1)
    reopens = [
        ModelReopenFact(ticket="OMN-28006"),
        ModelReopenFact(ticket="OMN-28007", reopened_at=D1 + timedelta(days=8)),
    ]
    result = _handler().handle(
        _request(rows, [first, open_pr, corrective, first_of_two], reopens)
    )
    rsd = _arm(result, EnumRsdArm.RSD)
    assert rsd.merged == 1, (
        "an open pull request keeps a ticket from counting as merged"
    )
    assert (rsd.clean, rsd.reopened_within_window) == (0, 1), (
        "the reopen on day 8 falls between the first merge and a full window after the last one (day 13): a late companion or corrective merge shortens nothing"
    )


def test_the_baseline_states_how_many_of_its_days_the_rows_cover() -> None:
    rows, prs, reopens = _scenario()
    late = _request(
        rows,
        prs,
        reopens,
        rows=ModelRowsSource(
            read_at=READ,
            basis="ledger rows",
            covers_from=ADOPTION - timedelta(days=64),
            rows=tuple(rows),
        ),
    )
    result = _handler().handle(late)
    assert result.baseline_covered_days == 4.0
    assert (
        "baseline covers 4.0 of 14 days" in result.lines[0]
    )  # 18 days of rows, less the 14-day margin
    assert _result().baseline_covered_days == 14.0


def test_a_ticket_first_claimed_before_the_baseline_window_is_in_no_group() -> None:
    rows = _lane("OMN-26000", ADOPTION - timedelta(days=30), 2.0, None)
    result = _handler().handle(_request(rows, [], []))
    assert sum(r.n_tickets for r in result.arms) == 0


def test_the_report_is_deterministic_and_prints_each_arm_and_the_comparison() -> None:
    first, second = _result(), _result()
    assert first.model_dump_json() == second.model_dump_json()
    # then the closing-row totals and one line per closing row that closed nothing
    assert len(first.lines) == 1 + 3 + 1 + 3 + 1 + 1 + len(first.unmatched_closing_rows)
    assert first.lines[1].startswith("arm=baseline n=2")
    assert first.lines[4].startswith("primary outcome")
    assert first.lines[8].startswith("rsd versions verdict")
    assert first.lines[9].startswith("rsd closing rows | ")


def test_the_node_entry_point_is_the_handler() -> None:
    assert NodeRsdArmOutcomesCompute is not HandlerRsdArmOutcomes
    assert issubclass(NodeRsdArmOutcomesCompute, HandlerRsdArmOutcomes)


def test_the_contract_declares_no_protocol_dependencies_and_reads_no_clock() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert "protocol_dependencies" not in contract
    source = (NODE_DIR / "handlers/handler_rsd_arm_outcomes.py").read_text(
        encoding="utf-8"
    )
    assert not re.search(
        r"datetime\.now|time\.time|open\(|subprocess|import requests", source
    )


def test_the_node_is_registered_as_an_entry_point() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert (
        pyproject["project"]["entry-points"]["onex.nodes"][
            "node_rsd_arm_outcomes_compute"
        ]
        == "omnimarket.nodes.node_rsd_arm_outcomes_compute"
    )


def test_the_command_prints_the_report_from_rows_and_a_watcher_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows, _, _ = _scenario()
    rows_file = tmp_path / "rows.txt"
    rows_file.write_text("\n".join(rows) + "\n", encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "last_tick": "2026-12-31T11:57:00Z",
                "merges": {
                    "omnimarket#2": {
                        "repo": "omnimarket",
                        "number": 2,
                        "title": "OMN-28006: a change",
                        "merged_at": "2026-12-21T03:30:00Z",
                    }
                },
                "prs": {
                    "omnimarket#9": {
                        "facts": {
                            "repo": "omnimarket",
                            "number": 9,
                            "title": "OMN-28007: open",
                            "state": "OPEN",
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    code = main(
        [
            "--rows",
            str(rows_file),
            "--watcher-state",
            str(state),
            "--covers-from",
            "2026-09-01T00:00:00Z",
            "--installed-at",
            "2026-12-20T23:26:00Z",
            "--now",
            "2026-12-31T12:00:00Z",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "arm=rsd n=3" in out
    assert "merged=1/3" in out
    assert "reopens unread" in out
    assert "state=unread" in out


def test_the_command_refuses_rows_it_cannot_read_and_never_prints_an_empty_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "rows.txt"
    empty.write_text("nothing here\n", encoding="utf-8")
    assert main(["--rows", str(empty), "--covers-from", "2026-09-01T00:00:00Z"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "unread ledger" in captured.err
    assert (
        main(
            [
                "--rows",
                str(tmp_path / "missing.txt"),
                "--covers-from",
                "2026-09-01T00:00:00Z",
            ]
        )
        == 2
    )


def _fake_loader(rows: list[str], code: int) -> Callable[[list[str]], int]:
    def loader(argv: list[str]) -> int:
        assert argv[:4] == ["--reader", "rsd-arm-outcomes", "--window-hours", "720"]
        print("\n".join(rows))
        return code

    return loader


@pytest.mark.parametrize(
    ("code", "source"), [(0, "source node"), (10, "source file-fallback")]
)
def test_the_command_reads_the_window_through_the_rows_loader_and_names_its_source(
    code: int,
    source: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
        runtime_rsd_arm_outcomes as runtime,
    )

    rows, _, _ = _scenario()
    monkeypatch.setattr(runtime, "rows_loader_main", _fake_loader(rows, code))
    assert (
        main(
            [
                "--ledger-window-hours",
                "720",
                "--covers-from",
                "2026-09-01T00:00:00Z",
                "--installed-at",
                "2026-12-20T23:26:00Z",
                "--now",
                "2026-12-31T12:00:00Z",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert source in out
    assert "arm=rsd n=3" in out


def test_the_command_refuses_a_window_no_source_answered(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
        runtime_rsd_arm_outcomes as runtime,
    )

    monkeypatch.setattr(runtime, "rows_loader_main", _fake_loader([], 69))
    assert main(["--ledger-window-hours", "720"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no source answered" in captured.err


def test_the_command_takes_exactly_one_row_source() -> None:
    with pytest.raises(SystemExit):
        main([])
    with pytest.raises(SystemExit):
        main(["--rows", "-", "--ledger-window-hours", "720"])


def test_a_ticket_near_the_start_of_the_rows_is_left_out_not_read_as_a_first_claim() -> (
    None
):
    rows = _lane("OMN-28006", D1, 2.0, "rsd")
    near = _handler().handle(
        _request(
            rows,
            [],
            [],
            rows=ModelRowsSource(
                read_at=READ,
                basis="ledger rows",
                covers_from=D1 - timedelta(days=3),
                rows=tuple(rows),
            ),
        )
    )
    assert near.history_excluded == 1
    assert sum(r.n_tickets for r in near.arms) == 0
    assert "too near the rows' start to tell a first claim 1" in near.lines[0]
    assert _result().history_excluded == 0


def test_before_the_reading_date_the_report_states_no_verdict() -> None:
    rows, prs, reopens = _scenario()
    result = _handler().handle(
        _request(rows, prs, reopens, now=D1 + timedelta(days=20))
    )
    assert result.comparison.state is EnumComparisonState.BEFORE_READING


def test_a_report_is_as_of_its_now_a_later_row_merge_or_reopen_is_not_read() -> None:
    rows = _lane("OMN-28006", D1, 2.0, "rsd")
    prs = [_pr("OMN-28006", 2, 2.5, D1)]
    reopens = [ModelReopenFact(ticket="OMN-28006", reopened_at=D1 + timedelta(days=3))]
    as_of = D1 + timedelta(days=2)  # the merge is before it, the reopen after it
    result = _handler().handle(_request(rows, prs, reopens, now=as_of))
    rsd = _arm(result, EnumRsdArm.RSD)
    assert (rsd.merged, rsd.reopened_within_window) == (1, 0)
    before_merge = _handler().handle(
        _request(rows, prs, reopens, now=D1 + timedelta(hours=1))
    )
    assert _arm(before_merge, EnumRsdArm.RSD).merged == 0


def test_more_unassigned_tickets_than_the_allowed_share_state_no_verdict() -> None:
    rows: list[str] = []
    prs: list[ModelPrFact] = []
    reopens: list[ModelReopenFact] = []
    for n in range(28300, 28340):
        ticket = f"OMN-{n}"
        arm = "control" if n % 5 == 0 else "rsd"
        rows += _lane(
            ticket, D1, 2.0, arm, extra=" | rsd-check=READY" if arm == "rsd" else ""
        )
        prs.append(_pr(ticket, n, 2.5, D1))
        reopens.append(ModelReopenFact(ticket=ticket))
    for n in range(28341, 28351):  # ten tickets with no arm cell: a fifth of the fifty
        rows += _lane(f"OMN-{n}", D1, 2.0, None)
    result = _handler().handle(_request(rows, prs, reopens))
    assert result.comparison.state is EnumComparisonState.UNASSIGNED_SHARE


def test_treatment_delivery_and_control_contamination_are_counted_from_the_rows() -> (
    None
):
    rsd = _lane("OMN-28006", D1, 2.0, "rsd", extra=" | rsd-check=READY")
    undelivered = _lane("OMN-28007", D1, 2.0, "rsd")
    contaminated = _lane("OMN-28010", D1, 2.0, "control", extra=" | rsd-check=READY")
    result = _handler().handle(_request(rsd + undelivered + contaminated, [], []))
    assert (result.rsd_undelivered, result.control_contaminated) == (1, 1)
    assert (
        "OMN-28010: a control-number ticket whose rows carry an rsd-check or rsd-build cell"
        in result.assignment_violations
    )


def test_an_arm_none_claim_its_work_kind_does_not_support_is_reported() -> None:
    rows = [
        _claim(D1, "lane-28011", "OMN-28011", "none"),  # no work-kind cell
        _claim(D1, "lane-28016", "OMN-28016", "none").replace(
            " | arm=none", " | arm=none | work-kind=continuation"
        ),  # a continuation that names no pr=
        _claim(D1, "lane-28017", "OMN-28017", "none").replace(
            " | arm=none", " | arm=none | work-kind=continuation | pr=omnimarket#5"
        ),
        _claim(D1, "lane-diagnose-28018", "OMN-28018", "none").replace(
            " | arm=none", " | arm=none | work-kind=open-ended"
        ),
    ]
    result = _handler().handle(_request(rows, [], []))
    flagged = [v.split(":")[0] for v in result.assignment_violations]
    assert flagged == ["OMN-28011", "OMN-28016"]


def test_rsd_arm_outcomes_intake_end_no_control_is_the_last_dealing_and_the_boundary() -> (
    None
):
    config = load_config(CONTRACT_PATH)
    assert config.intake_end == datetime(2026, 12, 31, 17, 53, 48, tzinfo=UTC)
    assert config.holdout_modulus == 5
    before = _handler().handle(
        _request(
            _lane(
                "OMN-28006",
                config.intake_end - timedelta(seconds=1),
                2.0,
                "rsd",
            ),
            [],
            [],
        )
    )
    at = _handler().handle(
        _request(_lane("OMN-28006", config.intake_end, 2.0, "rsd"), [], [])
    )
    assert _arm(before, EnumRsdArm.RSD).n_mature == 1
    assert (_arm(at, EnumRsdArm.RSD).n_tickets, _arm(at, EnumRsdArm.RSD).n_mature) == (
        0,
        0,
    )


def _recorded_pair() -> list[str]:
    return [
        *_lane("OMN-28006", D1, 2.0, "rsd", extra=" | rsd-check=READY"),
        *_lane("OMN-28010", D1, 2.0, "control"),
    ]


def _late(ticket: str, start: datetime, lane: str) -> list[str]:
    """A job of today: every number is arm=rsd and its rows carry the RSD cells."""
    return [
        _claim(start, lane, ticket, "rsd"),
        f"{_t(start + timedelta(minutes=30))} | STATUS | lane={lane} | principal=p | ticket={ticket} | rsd-build=yes | text",
        _handoff(start + timedelta(hours=1), lane, ticket),
        _terminal(
            start + timedelta(hours=3),
            lane,
            ticket,
            start,
            extra=" | rsd-check=READY",
        ),
    ]


@pytest.mark.parametrize("late_ticket", ["OMN-28010", "OMN-28900", "OMN-28905"])
def test_rsd_arm_outcomes_intake_end_a_later_job_changes_nothing_of_the_comparison(
    late_ticket: str,
) -> None:
    intake_end = load_config(CONTRACT_PATH).intake_end
    reading = intake_end + timedelta(days=25)
    recorded = _handler().handle(_request(_recorded_pair(), [], [], now=reading))
    rows = [*_recorded_pair(), *_late(late_ticket, intake_end, "lane-late")]
    with_late = _handler().handle(_request(rows, [], [], now=reading))
    assert recorded.control_contaminated == 0
    assert with_late.control_contaminated == 0
    assert with_late.arms == recorded.arms
    assert with_late.comparison == recorded.comparison
    assert with_late.assignment_violations == recorded.assignment_violations
    assert with_late.unassigned == recorded.unassigned


@pytest.mark.parametrize("ticket", ["OMN-28006", "OMN-28010"])
def test_rsd_arm_outcomes_intake_end_a_later_version_2_job_removes_no_recorded_ticket(
    ticket: str,
) -> None:
    intake_end = load_config(CONTRACT_PATH).intake_end
    reading = intake_end + timedelta(days=25)
    recorded = _handler().handle(_request(_recorded_pair(), [], [], now=reading))
    late = _claim(intake_end, "lane-late", ticket, "rsd") + " | rsd=2"
    result = _handler().handle(_request([*_recorded_pair(), late], [], [], now=reading))
    assert result.version2_excluded == 0
    assert result.arms == recorded.arms
    assert result.comparison == recorded.comparison


def test_rsd_arm_outcomes_intake_end_an_earlier_version_2_job_still_excludes() -> None:
    intake_end = load_config(CONTRACT_PATH).intake_end
    early = _claim(D1, "lane-two", "OMN-28006", "rsd") + " | rsd=2"
    result = _handler().handle(
        _request(
            [*_recorded_pair(), early], [], [], now=intake_end + timedelta(days=25)
        )
    )
    assert result.version2_excluded == 1
    assert _arm(result, EnumRsdArm.RSD).n_tickets == 0


def test_rsd_arm_outcomes_intake_end_a_recorded_job_closed_after_its_lane_name_is_reused() -> (
    None
):
    intake_end = load_config(CONTRACT_PATH).intake_end
    start = intake_end - timedelta(hours=1)
    rows = [
        _claim(start, "lane-x", "OMN-28006", "rsd"),
        _claim(intake_end, "lane-x", "OMN-28900", "rsd"),
        _terminal(
            start + timedelta(hours=3),
            "lane-x",
            "OMN-28006",
            start,
            extra=" | rsd-check=READY",
        ),
    ]
    arm = _arm(
        _handler().handle(_request(rows, [], [], now=intake_end + timedelta(days=25))),
        EnumRsdArm.RSD,
    )
    assert (arm.n_tickets, arm.lane_hours) == (1, 3.0)


def test_rsd_arm_outcomes_intake_end_a_recorded_job_that_ends_later_keeps_its_hours() -> (
    None
):
    intake_end = load_config(CONTRACT_PATH).intake_end
    start = intake_end - timedelta(hours=1)
    rows = _lane("OMN-28006", start, 3.0, "rsd", extra=" | rsd-check=READY")
    arm = _arm(
        _handler().handle(_request(rows, [], [], now=intake_end + timedelta(days=25))),
        EnumRsdArm.RSD,
    )
    assert (arm.n_tickets, arm.lane_hours) == (1, 3.0)


def test_rsd_arm_outcomes_intake_end_an_open_later_job_adds_no_hours() -> None:
    intake_end = load_config(CONTRACT_PATH).intake_end
    reading = intake_end + timedelta(days=25)
    open_job = _late("OMN-28010", intake_end, "lane-late")[:2]
    recorded = _handler().handle(_request(_recorded_pair(), [], [], now=reading))
    result = _handler().handle(
        _request([*_recorded_pair(), *open_job], [], [], now=reading)
    )
    assert result.arms == recorded.arms


def test_rsd_arm_outcomes_intake_end_a_lane_name_used_again_later_keeps_the_first_job() -> (
    None
):
    intake_end = load_config(CONTRACT_PATH).intake_end
    reading = intake_end + timedelta(days=25)
    recorded = _handler().handle(_request(_recorded_pair(), [], [], now=reading))
    rows = [*_recorded_pair(), *_late("OMN-28010", intake_end, "lane-28010")]
    assert _handler().handle(_request(rows, [], [], now=reading)).arms == recorded.arms


def test_a_ticket_first_claimed_after_the_intake_never_joins_the_primary_cohort() -> (
    None
):
    late = datetime(2027, 1, 5, 1, 0, tzinfo=UTC)
    rows = _lane("OMN-28006", late, 2.0, "rsd")
    result = _handler().handle(_request(rows, [], [], now=late + timedelta(days=60)))
    rsd = _arm(result, EnumRsdArm.RSD)
    assert (rsd.n_tickets, rsd.n_mature) == (0, 0), (
        "the cohort is fixed: age alone adds no ticket to it"
    )


def test_the_command_reads_a_history_range_through_the_loader_from_a_stamp(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
        runtime_rsd_arm_outcomes as runtime,
    )

    seen: list[list[str]] = []
    rows, _, _ = _scenario()

    def loader(argv: list[str]) -> int:
        seen.append(argv)
        print("\n".join(rows))
        return 0

    monkeypatch.setattr(runtime, "rows_loader_main", loader)
    assert (
        main(
            [
                "--ledger-since",
                "2026-09-01T00:00:00Z",
                "--installed-at",
                "2026-12-20T23:26:00Z",
                "--now",
                "2027-01-12T12:00:00Z",
            ]
        )
        == 0
    )
    assert seen == [["--reader", "rsd-arm-outcomes", "--since", "2026-09-01T00:00:00Z"]]
    out = capsys.readouterr().out
    assert "since 2026-09-01T00:00:00Z" in out
    assert "baseline covers 14.0 of 14 days" in out


def test_rows_without_a_stated_start_are_refused_the_node_never_guesses_the_coverage(
    tmp_path: Path,
) -> None:
    rows_file = tmp_path / "rows.txt"
    rows_file.write_text("\n".join(_scenario()[0]) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["--rows", str(rows_file)])


def test_a_verdict_needs_rows_that_reach_back_before_the_install() -> None:
    rows, prs, reopens = _scenario()
    short = _request(
        rows,
        prs,
        reopens,
        rows=ModelRowsSource(
            read_at=READ,
            basis="ledger rows",
            covers_from=ADOPTION - timedelta(days=3),
            rows=tuple(rows),
        ),
    )
    assert (
        _handler().handle(short).comparison.state is EnumComparisonState.ROWS_TOO_SHORT
    )


def test_a_contaminated_control_or_an_undelivered_treatment_states_no_verdict() -> None:
    rows: list[str] = []
    prs: list[ModelPrFact] = []
    reopens: list[ModelReopenFact] = []
    n = 28400
    made = {"rsd": 0, "control": 0}
    while min(made.values()) < 20:
        n += 1
        arm = "control" if n % 5 == 0 else "rsd"
        if made[arm] == 20:
            continue
        made[arm] += 1
        ticket = f"OMN-{n}"
        extra = " | rsd-check=READY" if arm == "rsd" else ""
        rows += _lane(ticket, D1, 2.0, arm, extra=extra)
        prs.append(_pr(ticket, n, 2.5, D1))
        reopens.append(ModelReopenFact(ticket=ticket))
    clean = _handler().handle(_request(rows, prs, reopens)).comparison
    assert clean.state is EnumComparisonState.REPORTABLE
    undelivered = [r.replace(" | rsd-check=READY", "") for r in rows]
    assert (
        _handler().handle(_request(undelivered, prs, reopens)).comparison.state
        is EnumComparisonState.TREATMENT_UNDELIVERED
    )
    tainted = [
        r.replace("friction=none", "friction=none | rsd-check=READY")
        if "lane-28405" in r or "lane-28410" in r or "lane-28415" in r
        else r
        for r in rows
    ]
    assert (
        _handler().handle(_request(tainted, prs, reopens)).comparison.state
        is EnumComparisonState.CONTROL_CONTAMINATED
    )


def _cohort(
    count: int = 20,
) -> tuple[list[str], list[ModelPrFact], list[ModelReopenFact]]:
    rows: list[str] = []
    prs: list[ModelPrFact] = []
    reopens: list[ModelReopenFact] = []
    made = {"rsd": 0, "control": 0}
    n = 28600
    while min(made.values()) < count:
        n += 1
        arm = "control" if n % 5 == 0 else "rsd"
        if made[arm] == count:
            continue
        made[arm] += 1
        ticket = f"OMN-{n}"
        extra = " | rsd-check=READY" if arm == "rsd" else ""
        rows += _lane(ticket, D1, 2.0, arm, extra=extra)
        prs.append(_pr(ticket, n, 2.5, D1))
        reopens.append(ModelReopenFact(ticket=ticket))
    return rows, prs, reopens


def test_a_pull_request_naming_tickets_of_both_arms_is_unknown_not_credited_to_both() -> (
    None
):
    rows, prs, reopens = _cohort()
    shared = prs[0].model_copy(update={"tickets": ("OMN-28601", "OMN-28605")})
    result = _handler().handle(_request(rows, [shared, *prs[1:]], reopens))
    assert result.arms[1].clean_unknown + result.arms[2].clean_unknown >= 1


def test_merges_more_than_a_window_apart_make_a_ticket_unknown() -> None:
    rows, prs, reopens = _cohort(22)
    late = prs[0].model_copy(
        update={"number": 9999, "merged_at": D1 + timedelta(days=10)}
    )
    result = _handler().handle(_request(rows, [*prs, late], reopens))
    assert result.arms[1].clean_unknown + result.arms[2].clean_unknown == 1
    assert result.comparison.state is EnumComparisonState.REPORTABLE, (
        "one in forty-four is inside the allowed unknown share, and the ticket left the cohort"
    )
    assert result.comparison.rsd_n + result.comparison.control_n == 43


def test_sources_read_long_before_the_report_state_no_verdict() -> None:
    rows, prs, reopens = _cohort()
    old = D1 - timedelta(days=3)
    request = _request(
        rows,
        prs,
        reopens,
        pull_requests=ModelPrSource(
            read_at=old, basis="PR watcher", pull_requests=tuple(prs)
        ),
    )
    assert (
        _handler().handle(request).comparison.state
        is EnumComparisonState.SOURCE_NOT_AS_OF
    )


def test_lanes_nobody_closed_beyond_the_share_state_no_verdict_and_no_hours_is_no_rate() -> (
    None
):
    rows, prs, reopens = _cohort()
    unclosed = [
        r.replace("| TERMINAL | lane=lane-", "| TERMINAL | lane=other-") for r in rows
    ]
    # a closing row of another lane names no claim of its own, so it delivers no rsd-check either; that gate is
    # opened here so that the open-lanes gate is the one read
    config = _request(unclosed, prs, reopens).config.model_copy(
        update={"max_rsd_undelivered_share": 1.0}
    )
    result = _handler().handle(_request(unclosed, prs, reopens, config=config))
    assert result.rsd_undelivered == 20
    assert result.comparison.state is EnumComparisonState.OPEN_LANES
    assert _arm(result, EnumRsdArm.RSD).lane_hours_mature == 0.0
    assert _arm(result, EnumRsdArm.RSD).clean_per_lane_hour is None


def test_a_measure_cell_on_a_control_ticket_is_contamination_too() -> None:
    rows = _lane("OMN-28010", D1, 2.0, "control", extra=" | rsd-measure=run")
    result = _handler().handle(_request(rows, [], []))
    assert result.control_contaminated == 1


# The baseline read (OMN-28005): the bus-fed store holds a ticket's first CLAIM only from 2026-12-17, the file ledger from months earlier. A read
# that stopped at the store reported the baseline as covered and found no ticket in it, so the command adds the file ledger's rows of the same range.
FIXTURES = Path(__file__).parent / "fixtures"
BASELINE_SINCE = "2026-10-07T23:26:00Z"  # the baseline's start (adoption less 14 days) less the contract's 60 day history margin


def _store_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
        runtime_rsd_arm_outcomes as runtime,
    )

    stored = (FIXTURES / "recorded_bus_store_rows.txt").read_text(encoding="utf-8")

    def loader(argv: list[str]) -> int:
        print(stored, end="")
        return 0

    monkeypatch.setattr(runtime, "rows_loader_main", loader)


def _file_ledger(tmp_path: Path) -> tuple[Path, str]:
    """The file ledger as the Mac holds it: archive splits of the past days and the live file, which repeats the store's rows."""
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "split-2026-12-08.md").write_text(
        (FIXTURES / "recorded_file_ledger_rows.txt").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    live = tmp_path / "live.md"
    live.write_text(
        "# the live ledger\n"
        + (FIXTURES / "recorded_bus_store_rows.txt").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return live, str(archive / "*.md")


def test_a_baseline_read_from_the_store_alone_finds_only_the_tickets_the_store_holds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _store_reading(monkeypatch)
    argv = ["--ledger-since", BASELINE_SINCE, "--now", "2026-12-21T02:00:00Z"]
    assert main(argv) == 0
    assert "arm=baseline n=3 " in capsys.readouterr().out


def test_the_command_adds_the_file_ledger_so_the_baseline_holds_the_tickets_claimed_before_the_store_began(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _store_reading(monkeypatch)
    live, glob_pattern = _file_ledger(tmp_path)
    argv = [
        "--ledger-since",
        BASELINE_SINCE,
        "--history-ledger",
        str(live),
        "--history-archive-glob",
        glob_pattern,
        "--now",
        "2026-12-21T02:00:00Z",
    ]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "baseline covers 14.0 of 14 days" in out
    assert "arm=baseline n=6 " in out, (
        "three tickets from the file ledger and three from the store; the store's rows repeated in the live file count once"
    )
    assert "plus 14 file ledger rows of the same range" in out


def test_a_history_file_asked_for_and_not_found_ends_the_read_it_never_reads_as_no_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _store_reading(monkeypatch)
    missing = str(tmp_path / "no-such-dir" / "*.md")
    assert (
        main(["--ledger-since", BASELINE_SINCE, "--history-archive-glob", missing]) == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "matches no file" in captured.err


def test_the_history_options_add_to_a_since_read_and_to_nothing_else(
    tmp_path: Path,
) -> None:
    with pytest.raises(SystemExit):
        main(["--ledger-window-hours", "720", "--history-ledger", str(tmp_path / "x")])


INSTALL_CLAIM = datetime(2026, 12, 21, 3, 32, 36, tzinfo=UTC)


def test_the_install_is_the_recorded_claim_of_the_first_labelled_lab_start_and_the_rsd_arm_counts_tickets_first_claimed_after_it() -> (
    None
):
    recorded = (FIXTURES / "recorded_install_claim_row.txt").read_text(encoding="utf-8")
    config = load_config(CONTRACT_PATH)
    assert config.installed_at == INSTALL_CLAIM, (
        "the contract records the instant of the CLAIM row, never an inferred or backdated one"
    )
    assert recorded.startswith(_t(INSTALL_CLAIM))
    assert "lane=rsdarmproof-0320" in recorded
    assert "| arm=rsd |" in recorded
    after = INSTALL_CLAIM + timedelta(minutes=20)
    before = INSTALL_CLAIM - timedelta(seconds=1)
    rows = [
        recorded.strip(),  # OMN-26938: 26938 is not divisible by 5, so the number picks rsd
        *_lane("OMN-28006", after, 1.0, "rsd"),  # first claimed after the install
        *_lane(
            "OMN-28010", after, 1.0, "control"
        ),  # first claimed after, the control number
        *_lane(
            "OMN-28011", before, 1.0, "rsd"
        ),  # first claimed a second before the install
    ]
    request = _request(rows, [], []).model_copy(update={"config": config})
    result = _handler().handle(request)
    assert (
        _arm(result, EnumRsdArm.RSD).n_tickets,
        _arm(result, EnumRsdArm.CONTROL).n_tickets,
    ) == (2, 1)
    assert result.before_install == 1


RECORDED_WATCHER_STATE = FIXTURES / "recorded_watcher_state_merged_closed.json"


def _baseline_rows(tickets: list[str]) -> str:
    rows: list[str] = []
    for ticket in tickets:
        rows += _lane(ticket, B1, 2.0, None)
    return "\n".join(rows) + "\n"


def test_a_watcher_state_lists_only_its_open_records_as_open_pull_requests() -> None:
    """Recorded from the live watcher state of 2026-12-21T04:19:36Z (fields the reader does not read stripped): 8 merges, and in prs 5 MERGED, 4 CLOSED and 1 OPEN record."""
    source = _watcher_source(RECORDED_WATCHER_STATE, NOW)
    open_prs = [p for p in source.pull_requests if p.merged_at is None]
    assert [(p.repository, p.number) for p in open_prs] == [("omnimarket", 8216)]
    merged = {(p.repository, p.number) for p in source.pull_requests if p.merged_at}
    assert merged == {
        ("omnibase_infra", 6835),
        ("omniclaude", 3405),
        ("omniclaude", 3420),
        ("omniclaude", 3422),
        ("omnimarket", 8105),
        ("omnimarket", 8119),
        ("omnimarket", 8192),
        ("omnimemory", 768),
    }
    assert (
        len(source.pull_requests) == 9
    )  # the 8 merges and the one open pull request: none listed twice


def test_the_baseline_counts_a_ticket_merged_when_its_other_records_are_merged_or_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """OMN-21478, OMN-20495 and OMN-27778 each have a MERGED record beside a CLOSED one (read as open, they made the ticket unmerged); OMN-27777 still has an OPEN one."""
    rows_file = tmp_path / "rows.txt"
    rows_file.write_text(
        _baseline_rows(["OMN-21478", "OMN-20495", "OMN-27778", "OMN-27777"]),
        encoding="utf-8",
    )
    code = main(
        [
            "--rows",
            str(rows_file),
            "--watcher-state",
            str(RECORDED_WATCHER_STATE),
            "--covers-from",
            "2026-09-01T00:00:00Z",
            "--installed-at",
            "2026-12-20T23:26:00Z",
            "--now",
            "2026-12-31T12:00:00Z",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    baseline = next(line for line in out.splitlines() if "arm=baseline" in line)
    assert "arm=baseline n=4" in baseline
    assert "merged=3/4" in baseline


def test_a_merged_record_the_watcher_has_not_yet_listed_in_its_merges_still_counts_as_merged(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "last_tick": "2026-12-31T11:57:00Z",
                "merges": {},
                "prs": {
                    "omnimarket#9": {
                        "facts": {
                            "repo": "omnimarket",
                            "number": 9,
                            "title": "OMN-28007: merged",
                            "state": "MERGED",
                            "merged_at": "2026-12-21T05:00:00Z",
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (pr,) = _watcher_source(state, NOW).pull_requests
    assert pr.merged_at == datetime(2026, 12, 21, 5, 0, tzinfo=UTC)


def test_a_watcher_record_with_no_known_state_is_refused_never_read_as_open(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "last_tick": "2026-12-31T11:57:00Z",
                "merges": {},
                "prs": {
                    "omnimarket#9": {
                        "facts": {
                            "repo": "omnimarket",
                            "number": 9,
                            "title": "OMN-28007: no state",
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    rows_file = tmp_path / "rows.txt"
    rows_file.write_text(_baseline_rows(["OMN-27001"]), encoding="utf-8")
    with pytest.raises(ValueError, match="never read as open"):
        _watcher_source(state, NOW)
    assert (
        main(
            [
                "--rows",
                str(rows_file),
                "--watcher-state",
                str(state),
                "--covers-from",
                "2026-09-01T00:00:00Z",
            ]
        )
        == 2
    )


def test_the_contract_names_the_rollout_ticket_as_excluded_from_both_arms() -> None:
    assert "OMN-28005" in load_config(CONTRACT_PATH).rollout_tickets


def test_the_rollout_tickets_and_their_children_are_in_neither_arm_nor_the_baseline() -> (
    None
):
    """OMN-28005 is a control-number ticket whose build lanes were briefed arm=rsd; its child (a hypothetical OMN-28100 here) carries the same hand-written cell."""
    rows, prs, reopens = _scenario()
    rows += _lane("OMN-28005", D1, 2.0, "rsd", extra=" | rsd-check=READY")
    rows += _lane("OMN-28100", D1, 2.0, "rsd", extra=" | rsd-check=READY")
    config = load_config(CONTRACT_PATH).model_copy(
        update={"installed_at": ADOPTION, "rollout_tickets": ("OMN-28005", "OMN-28100")}
    )
    excluded = _handler().handle(_request(rows, prs, reopens, config=config))
    counts = {r.arm: r.n_tickets for r in excluded.arms}
    assert counts == {
        EnumRsdArm.BASELINE: 2,
        EnumRsdArm.RSD: 3,
        EnumRsdArm.CONTROL: 3,
    }
    assert excluded.rollout_excluded == 2
    assert excluded.control_contaminated == 0
    assert not [v for v in excluded.assignment_violations if "OMN-28005" in v]
    # without the exclusion the same rows put OMN-28005 in the control arm, which its number picks (as does OMN-28100), and flag its rsd cell
    unexcluded = _handler().handle(
        _request(
            rows,
            prs,
            reopens,
            config=config.model_copy(update={"rollout_tickets": ()}),
        )
    )
    assert _arm(unexcluded, EnumRsdArm.CONTROL).n_tickets == 5
    assert unexcluded.rollout_excluded == 0
    assert [v for v in unexcluded.assignment_violations if "OMN-28005" in v]


# --- the ticket reduction binds a closing row to its own start (OMN-28582) ----------------------


def _pair(*ends: str, second: str = "OMN-28006") -> list[str]:
    """Two starts of one lane, an hour apart, then the closing rows."""
    return [
        _claim(D1, "lane-pair", "OMN-28006", "rsd"),
        _claim(D1 + timedelta(hours=1), "lane-pair", second, "rsd"),
        *ends,
    ]


def _end(
    hours: float,
    named: float | None,
    ticket: str = "OMN-28006",
    key: str = "closes-CLAIM",
    extra: str = "",
) -> str:
    name = "" if named is None else f" | {key}={_t(D1 + timedelta(hours=named))}"
    return f"{_t(D1 + timedelta(hours=hours))} | TERMINAL | lane=lane-pair | ticket={ticket}{name}{extra} | text"


def _of_rows(rows: list[str]) -> ModelRsdArmOutcomesResult:
    return HandlerRsdArmOutcomes().handle(_request(rows, [], []))


def _refused(result: ModelRsdArmOutcomesResult) -> dict[str, int]:
    return {c.reason.value: c.count for c in result.closing_refusals}


_LATE = " | outcome=blocked | blocker=late | rsd-check=BLOCKED"


def test_a_stale_reference_credits_no_second_hour_or_block_to_the_ticket() -> None:
    result = _of_rows(_pair(_end(2, 0), _end(5, 0, extra=_LATE)))
    arm = _arm(result, EnumRsdArm.RSD)
    assert arm.open_lanes == 1
    # 2 h of the closed start; the open one has written nothing since it began
    assert arm.lane_hours == 2.0 + 1.0
    assert arm.blocked_count == 0
    assert result.rsd_undelivered == 1
    assert _refused(result) == {"already-closed": 1}


def test_an_unknown_reference_adds_nothing_to_the_ticket() -> None:
    result = _of_rows(_pair(_end(5, 0.5, extra=_LATE)))
    arm = _arm(result, EnumRsdArm.RSD)
    assert (arm.open_lanes, arm.blocked_count) == (2, 0)
    # both starts are open and count only up to the lane's last row that was no refused end
    assert arm.lane_hours == 1.0
    assert result.rsd_undelivered == 1
    assert _refused(result) == {"unknown-claim": 1}


def test_a_wrong_ticket_adds_nothing_to_either_ticket() -> None:
    result = _of_rows(_pair(_end(5, 0, ticket="OMN-28007", extra=_LATE)))
    arm = _arm(result, EnumRsdArm.RSD)
    assert (arm.n_tickets, arm.open_lanes, arm.blocked_count) == (1, 2, 0)
    assert arm.lane_hours == 1.0
    assert _refused(result) == {"wrong-ticket": 1}


def test_the_exact_claim_a_name_points_at_gets_the_ticket_hours() -> None:
    # OMN-28010 is a control-number ticket, so each arm shows which of the two starts stayed open
    result = _of_rows(_pair(_end(3, 0, key="closes-claim"), second="OMN-28010"))
    rsd, control = (
        _arm(result, EnumRsdArm.RSD),
        _arm(result, EnumRsdArm.CONTROL),
    )
    assert (rsd.open_lanes, control.open_lanes) == (0, 1)
    assert (rsd.lane_hours, control.lane_hours) == (3.0, 2.0)
    assert result.closed_by_name == 1


def test_an_unstamped_end_takes_the_ticket_start_not_the_newest_of_the_lane() -> None:
    result = _of_rows(
        _pair(_end(3, None, extra=" | outcome=blocked"), second="OMN-28007")
    )
    arm = _arm(result, EnumRsdArm.RSD)
    assert (arm.open_lanes, arm.lane_hours) == (1, 5.0)
    assert [b.ticket for b in arm.blocked] == ["OMN-28006"]
    assert result.closed_unnamed == 1


def test_an_unknown_reference_leaves_the_start_for_the_row_that_names_it() -> None:
    result = _of_rows(_pair(_end(4, 0.5), _end(5, 1)))
    arm = _arm(result, EnumRsdArm.RSD)
    # the newer start closes after 4 h; the older one stays open up to that row
    assert (arm.open_lanes, arm.lane_hours) == (1, 9.0)
