# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20497 AC7: a ledger verdict row that refuses a binding at a head holds the merge.

The path is the real one: parsed ledger rows go through the ledger facts node, and its
``binding_verdicts`` go onto the PR's facts for the landing decision. The first fixture is
the row a second lane wrote before a pull request was merged over its refusal, with the
host and writer cells and the report path taken out.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers.binding_verdict_reading import refused_bindings
from omnimarket.models.model_landing_binding_verdict import (
    EnumBindingVerdict,
    ModelLandingBindingVerdictRow,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)
from omnimarket.nodes.node_pr_landing_ledger_facts_compute.handlers.handler_pr_landing_ledger_facts import (
    HandlerPrLandingLedgerFacts,
)
from omnimarket.nodes.node_pr_landing_ledger_facts_compute.models.model_landing_ledger_facts import (
    ModelLandingLedgerRow,
    ModelLandingLedgerRows,
)

pytestmark = pytest.mark.unit

# The ledger facts key a pull request as repo#n; the decision's facts name its owner too.
SHORT = "omnimarket#9191"
PR = f"OmniNode-ai/{SHORT}"
HEAD = "8e5ea3dac1e8d7d1d6e766180d1d9c9c12fcb008"
NEW_HEAD = "f7402aa63d1b74b082b174badbe07ac91dcddf36"
NOW = datetime(2026, 12, 26, 12, 21, tzinfo=UTC)

REFUSAL_ROW = (
    "2026-12-26T12:11:58Z | MSG | from=q-accept9191window-1129 "
    "| id=2026-12-26T12:11:58Z-q-accept9191window-1129 | to=orchestrator-31d9-swarm "
    "| ticket=OMN-23885 | AC7 NOT accepted. omnimarket#9191 "
    f"head={HEAD} (unchanged, nothing pushed, PR left alone). "
    "A large window keeps its whole reserve only when window >= 2*max_tokens+1024."
)


def _typed(
    verdict: str,
    *,
    ts: str = "2026-12-26T12:15:00Z",
    binding: str = "AC7",
    head: str = HEAD,
    pr: str = SHORT,
    rtype: str = "MSG",
) -> str:
    return (
        f"{ts} | {rtype} | from=second-lane | to=orchestrator-x | pr={pr} "
        f"| head={head} | binding={binding} | verdict={verdict} | read the change"
    )


def _verdicts(*lines: str) -> tuple[Any, ...]:
    rows = tuple(
        ModelLandingLedgerRow(ts=line[:20], rtype=line.split(" | ")[1], text=line)
        for line in lines
    )
    facts = HandlerPrLandingLedgerFacts().handle(
        ModelLandingLedgerRows(now=NOW, rows=rows)
    )
    return facts.binding_verdicts.get(SHORT, ())


def _leased_state() -> dict[str, Any]:
    """A live lease on the pull request whose verified fix is its present head."""
    return {
        "last_tick": 4,
        "leases": [
            {
                "pr": PR,
                "lease_id": 1,
                "brief_class": "behind",
                "engine": "claude_sonnet",
                "dispatched_at": "2026-12-26T12:10:00Z",
                "deadline_at": "2026-12-26T13:10:00Z",
                "dispatch_head": HEAD,
                "seen_heads": [HEAD],
                "last_seen_head": HEAD,
            }
        ],
        "next_lease_id": 2,
        "records": [{"pr": PR, "awaiting_head": HEAD}],
    }


def _decide(
    *lines: str, head: str = HEAD, state: dict[str, Any] | None = None
) -> tuple[list[str], list[str]]:
    """The merged heads and the skip reasons of the pull request for these ledger rows."""
    facts = ModelLandingFacts.model_validate(
        {
            "tick": 5,
            "observed_at": NOW.isoformat(),
            "prs": [
                {
                    "pr": PR,
                    "head_sha": head,
                    "state": "open",
                    "ci": "green",
                    "merge_state": "clean",
                    "created_at": "2026-12-26T10:00:00Z",
                    "binding_verdicts": [v.model_dump() for v in _verdicts(*lines)],
                }
            ],
            "state": state or {"last_tick": 4, "records": []},
        }
    )
    decision = decide_landing(facts)
    merged = [
        a.head_sha or ""
        for a in decision.actions
        if a.kind is EnumLandingActionKind.MERGE and a.subject == PR
    ]
    return merged, [str(s.reason) for s in decision.land_skips if s.pr == PR]


HELD: tuple[list[str], list[str]] = ([], ["binding_refused"])


def test_refused_binding_holds_merge_on_the_row_that_was_merged_over() -> None:
    assert _decide(REFUSAL_ROW) == HELD


def test_refused_binding_holds_merge_under_a_live_lease() -> None:
    # The lease path merges the verified head by itself, so it needs the hold too.
    assert _decide(_typed("accepted"), state=_leased_state()) == ([HEAD], [])
    assert _decide(REFUSAL_ROW, state=_leased_state()) == HELD


def test_refused_binding_holds_merge_on_the_typed_cells() -> None:
    assert _decide(_typed("refused")) == HELD
    assert _decide(_typed("refused", rtype="STATUS")) == HELD


def test_refused_binding_holds_merge_until_a_newer_accepting_verdict() -> None:
    assert _decide(REFUSAL_ROW, _typed("accepted")) == ([HEAD], [])
    assert _decide(REFUSAL_ROW, _typed("accepted", pr=PR)) == ([HEAD], [])


def test_refused_binding_holds_merge_after_a_newer_refusal() -> None:
    assert (
        _decide(
            REFUSAL_ROW,
            _typed("accepted"),
            _typed("refused", ts="2026-12-26T12:16:00Z"),
        )
        == HELD
    )


def test_refused_binding_holds_merge_after_a_refusal_in_the_same_second() -> None:
    # Ledger stamps are whole seconds, so a tie is decided by the later row.
    assert _decide(_typed("accepted", ts=REFUSAL_ROW[:20]), REFUSAL_ROW) == HELD


def test_refused_binding_holds_merge_when_an_older_acceptance_is_appended_late() -> (
    None
):
    # A relayed row keeps its own stamp and lands later: the stamp decides, not the order.
    older = _typed("accepted", ts="2026-12-26T12:00:00Z")
    assert _decide(REFUSAL_ROW, older) == HELD


def test_refused_binding_holds_merge_when_another_binding_is_accepted() -> None:
    assert _decide(REFUSAL_ROW, _typed("accepted", binding="AC1")) == HELD


def test_refused_binding_holds_merge_when_an_older_acceptance_exists() -> None:
    older = _typed("accepted", ts="2026-12-26T12:00:00Z")
    assert _decide(older, REFUSAL_ROW) == HELD


def test_refused_binding_holds_merge_only_at_the_refused_head() -> None:
    assert _decide(REFUSAL_ROW, head=NEW_HEAD) == ([NEW_HEAD], [])


def test_refused_binding_holds_merge_of_the_named_pull_request_only() -> None:
    other = _typed("refused", pr="omnimarket#9192")
    assert _decide(other) == ([HEAD], [])


def test_refused_binding_holds_merge_from_a_row_of_an_earlier_tick() -> None:
    row = ModelLandingLedgerRow(ts=REFUSAL_ROW[:20], rtype="MSG", text=REFUSAL_ROW)
    facts = HandlerPrLandingLedgerFacts().handle(
        ModelLandingLedgerRows(now=NOW, rows=(), history_rows=(row,))
    )
    assert [v.head_sha for v in facts.binding_verdicts[SHORT]] == [HEAD]


@pytest.mark.parametrize(
    "line",
    [
        # Prose that only mentions or quotes a refusal is not a verdict.
        "2026-12-26T12:20:00Z | MSG | from=a | to=b | a lane wrote: AC7 NOT accepted. "
        f"omnimarket#9191 head={HEAD}",
        # A short head names no head.
        "2026-12-26T12:20:00Z | MSG | from=a | to=b | AC7 NOT accepted. "
        "omnimarket#9191 head=8e5ea3da",
        # Only MSG and STATUS rows carry verdicts.
        "2026-12-26T12:20:00Z | FRICTION | lane=a | AC7 NOT accepted. "
        f"omnimarket#9191 head={HEAD}",
        # A typed verdict with no binding says nothing about one.
        "2026-12-26T12:20:00Z | MSG | from=a | to=b "
        f"| pr={SHORT} | head={HEAD} | verdict=refused | no",
    ],
)
def test_refused_binding_holds_merge_not_on_rows_that_are_no_verdict(
    line: str,
) -> None:
    assert _decide(line) == ([HEAD], [])


def test_refused_binding_holds_merge_however_the_cells_are_cased() -> None:
    for verdict in ("Refused", "REFUSED"):
        for binding in ("ac7", "Ac7"):
            assert _decide(_typed(verdict, binding=binding)) == HELD
    # The accepting cell lifts it in any case too, for the same binding.
    lifted = _typed("Accepted", binding="ac7")
    assert _decide(REFUSAL_ROW, lifted) == ([HEAD], [])


def test_refused_binding_holds_merge_from_the_second_the_row_is_stamped() -> None:
    """A stamp after the tick's clock is no verdict yet: it could outlast every later one."""
    assert _decide(_typed("refused", ts="2026-12-26T12:21:00Z")) == HELD
    assert _decide(_typed("refused", ts="2026-12-26T12:21:01Z")) == ([HEAD], [])
    early = _typed("accepted", ts="2026-12-26T12:21:01Z")
    assert _decide(REFUSAL_ROW, early) == HELD


def test_refused_binding_holds_merge_beside_rows_that_cannot_be_read() -> None:
    """The bad rows come first: the reading goes on past each of them."""
    bad = [
        _typed("refused", rtype="TERMINAL"),
        _typed("blocked"),
        _typed("refused", ts="2026-12-26T12:59:00Z"),
    ]
    assert _decide(*bad) == ([HEAD], [])
    assert _decide(*bad, REFUSAL_ROW) == HELD


@pytest.mark.parametrize(
    "cells",
    [
        {"head": HEAD[:39]},
        {"head": HEAD + "0"},
        {"head": HEAD.upper()},
        {"head": ""},
        {"pr": "omnimarket"},
        {"pr": f"Someone/{SHORT}"},
        {"pr": f"{SHORT} and more"},
        {"binding": "AC"},
        {"binding": "AC7b"},
        {"binding": "7"},
        {"binding": "AC7, AC8"},
    ],
)
def test_refused_binding_holds_merge_not_on_a_cell_that_names_nothing(
    cells: dict[str, str],
) -> None:
    line = _typed("refused", **cells)
    row = ModelLandingLedgerRow(ts=line[:20], rtype="MSG", text=line)
    facts = HandlerPrLandingLedgerFacts().handle(
        ModelLandingLedgerRows(now=NOW, rows=(row,))
    )
    assert facts.binding_verdicts == {}


SAID = f"AC7 NOT accepted. omnimarket#9191 head={HEAD}"
LEAD = "2026-12-26T12:20:00Z | MSG | from=a | to=b"


@pytest.mark.parametrize(
    "line",
    [
        f"{LEAD} | {SAID}",
        f"2026-12-26T12:20:00Z | MSG | {SAID}",
        f"{LEAD} | {SAID} | and one more cell",
        f"{LEAD} | {SAID}. Then a sentence.",
        # The repository may be named with its owner.
        f"{LEAD} | {SAID.replace('omnimarket#', 'OmniNode-ai/omnimarket#')}",
        # An empty cell is no text, and a name may hold an underscore, a digit or a dash.
        f"{LEAD} |  | _x=1 | a-2=b | {SAID}",
        # A verdict cell of another word does not hide the sentence.
        f"{LEAD} | verdict=blocked | {SAID}",
        f"{LEAD} | {SAID}\nand a second line",
    ],
)
def test_refused_binding_holds_merge_on_the_sentence(line: str) -> None:
    assert _decide(line) == HELD


@pytest.mark.parametrize(
    "line",
    [
        # Its place in the row counts: the text opens with it, on the row's first line.
        f"{LEAD} | read it | {SAID}",
        f"{LEAD}\n | {SAID}",
        f"{LEAD}\n{SAID}",
        # Another owner's repository, a longer head, another wording.
        f"{LEAD} | {SAID.replace('omnimarket#', 'Someone/omnimarket#')}",
        f"{LEAD} | {SAID}a",
        f"{LEAD} | {SAID.replace('NOT', 'not')}",
        f"{LEAD} | {SAID.replace('NOT ', '')}",
        f"{LEAD} | {SAID.replace('AC7', 'AC')}",
    ],
)
def test_refused_binding_holds_merge_not_on_another_sentence(line: str) -> None:
    assert _decide(line) == ([HEAD], [])


def _row(binding: str, verdict: str, at: str, head: str = HEAD) -> Any:
    return ModelLandingBindingVerdictRow.model_validate(
        {
            "head_sha": head,
            "binding": binding,
            "verdict": verdict,
            "at": f"2026-12-26T{at}:00Z",
        }
    )


def test_refused_binding_holds_merge_facts_name_every_verdict_in_ledger_order() -> None:
    def ledger(line: str) -> ModelLandingLedgerRow:
        return ModelLandingLedgerRow(ts=line[:20], rtype="MSG", text=line)

    first = _typed("refused", pr="omnimarket#9192", ts="2026-12-26T12:01:00Z")
    rows = (
        _typed("accepted", ts="2026-12-26T12:18:00Z", binding="AC12"),
        _typed("refused", ts="2026-12-26T12:03:00Z", head=NEW_HEAD),
        _typed("refused", pr="omnibase_core#7", ts="2026-12-26T12:04:00Z"),
    )
    facts = HandlerPrLandingLedgerFacts().handle(
        ModelLandingLedgerRows(
            now=NOW,
            history_rows=(ledger(first), ledger(REFUSAL_ROW)),
            rows=tuple(ledger(line) for line in rows),
        )
    )
    said = _row("AC7", "refused", "12:11").model_copy(
        update={"at": datetime(2026, 12, 26, 12, 11, 58, tzinfo=UTC)}
    )
    assert list(facts.binding_verdicts.items()) == [
        ("omnibase_core#7", (_row("AC7", "refused", "12:04"),)),
        (
            SHORT,
            (
                said,
                _row("AC12", "accepted", "12:18"),
                _row("AC7", "refused", "12:03", NEW_HEAD),
            ),
        ),
        ("omnimarket#9192", (_row("AC7", "refused", "12:01"),)),
    ]


def test_refused_binding_holds_merge_names_each_refused_binding_once_and_sorted() -> (
    None
):
    rows = [
        _row("AC9", "refused", "12:01"),
        _row("AC2", "refused", "12:02"),
        _row("AC2", "refused", "12:03"),
        _row("AC3", "refused", "12:01"),
        _row("AC3", "accepted", "12:02"),
        _row("AC4", "refused", "12:01", NEW_HEAD),
    ]
    assert refused_bindings(iter(rows), HEAD) == ("AC2", "AC9")
    assert refused_bindings(rows, NEW_HEAD) == ("AC4",)
    assert refused_bindings((), HEAD) == ()


def test_refused_binding_holds_merge_verdict_row_takes_these_values_only() -> None:
    good = _row("AC7", "refused", "12:01").model_dump()
    assert good == {
        "head_sha": HEAD,
        "binding": "AC7",
        "verdict": EnumBindingVerdict.REFUSED,
        "at": datetime(2026, 12, 26, 12, 1, tzinfo=UTC),
    }
    assert [v.value for v in EnumBindingVerdict] == ["accepted", "refused"]
    wrong: list[dict[str, Any]] = [
        {"head_sha": HEAD[:39]},
        {"binding": "AC"},
        {"binding": "xAC7"},
        {"binding": "AC7x"},
        {"verdict": "blocked"},
        {"note": "more"},
    ]
    for change in wrong:
        with pytest.raises(ValidationError):
            ModelLandingBindingVerdictRow.model_validate({**good, **change})
    for name in good:
        with pytest.raises(ValidationError):
            ModelLandingBindingVerdictRow.model_validate(
                {k: v for k, v in good.items() if k != name}
            )
    with pytest.raises(ValidationError):
        _row("AC7", "refused", "12:01").binding = "AC8"
