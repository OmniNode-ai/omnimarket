# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28678 AC2 (visible checks): the finding of a waiting line, over the node's public entry. Frozen."""

from __future__ import annotations

import pytest

from tests.nodes.node_prior_delivery_finding_compute.prior_delivery_fixtures import (
    TICKET,
    Case,
    acceptance,
    check,
    contract,
    item,
    line,
    pin_of,
    record,
    retirement,
)

_TWO = [acceptance("AC1"), acceptance("AC2", "the look ends in time")]
_TWO_LINE = line("AC2", "the look ends in time")
_BOTH_ITEMS = [
    item(),
    item("dod-b", ["AC2"], [record("AC2", hashed=pin_of(_TWO_LINE, "AC2"))]),
]

CASES = [
    # all labels bound
    Case("all_bound", "finding", None),
    Case(
        "two_labels_bound",
        "finding",
        None,
        text=contract(_TWO, _BOTH_ITEMS),
        proves=("AC1", "AC2"),
        quotes=(("AC1", line()), ("AC2", _TWO_LINE)),
        bound=(("AC1", ("dod-a",)), ("AC2", ("dod-b",))),
    ),
    Case(
        "appended_label_with_quote",
        "finding",
        None,
        text=contract(_TWO, _BOTH_ITEMS),
        appends=("AC2",),
        quotes=(("AC1", line()), ("AC2", _TWO_LINE)),
        bound=(("AC1", ("dod-a",)), ("AC2", ("dod-b",))),
    ),
    # base
    Case("no_base", "not_judged", "base_not_clear", bases=()),
    Case(
        "two_bases",
        "not_judged",
        "base_not_clear",
        bases=(("omnimarket", "dev"), ("omnimarket", "main")),
        detail_has=("dev", "main"),
    ),
    Case(
        "same_base_twice_is_one",
        "finding",
        None,
        bases=(("omnimarket", "dev"), ("omnimarket", "dev")),
    ),
    # asked labels and quotes
    Case("no_label", "not_judged", "no_label_asked", proves=()),
    Case(
        "appended_without_quote",
        "not_judged",
        "quote_missing",
        appends=("AC2",),
        detail_has=("AC2",),
    ),
    Case(
        "proved_without_quote",
        "not_judged",
        "quote_missing",
        quotes=(),
        detail_has=("AC1",),
    ),
    Case(
        "two_different_quotes",
        "not_judged",
        "two_quotes",
        quotes=(("AC1", line()), ("AC1", line(words="the step loses its place"))),
    ),
    # the reading of the contract
    Case(
        "reading_failed", "observation_failed", "contract_read_failed", state="failed"
    ),
    Case(
        "absent_at_commit",
        "not_bound",
        "contract_absent_at_commit",
        state="absent_at_commit",
    ),
    Case("malformed", "not_judged", "contract_unreadable", text="ticket_id: [\n"),
    Case(
        "double_ticket_id_second_fits",
        "not_judged",
        "contract_unreadable",
        text="ticket_id: OMN-999\n" + contract(),
    ),
    # identity
    Case(
        "other_ticket",
        "not_judged",
        "other_ticket",
        text=contract(ticket="OMN-8"),
        detail_has=("OMN-8", TICKET),
    ),
    Case("no_ticket_id", "not_judged", "no_ticket_id", text=contract(ticket=None)),
    # bare entries
    Case(
        "bare_entry_beside_fitting_one",
        "not_judged",
        "bare_acceptance_entry",
        text=contract(["something else", acceptance()]),
    ),
    # the comparison
    Case(
        "another_criterion",
        "not_bound",
        "unbound",
        text=contract(items=[item("dod-a", ["AC2"], [record("AC2")])]),
    ),
    Case(
        "same_label_other_words",
        "not_bound",
        "words_differ",
        text=contract([acceptance(words="the step forgets its place")]),
    ),
    Case(
        "one_of_two_bound",
        "not_bound",
        "unbound",
        text=contract(_TWO),
        proves=("AC1", "AC2"),
        quotes=(("AC1", line()), ("AC2", _TWO_LINE)),
    ),
    Case(
        "two_statements_one_differs",
        "not_bound",
        "words_differ",
        text=contract([acceptance(), acceptance("AC01", "something else")]),
    ),
    # word borders
    Case(
        "allow_no_writes",
        "not_bound",
        "words_differ",
        text=contract([acceptance(words="allow nowrites")]),
        quotes=(("AC1", line(words="allow no writes")),),
    ),
    Case(
        "rewrapped_words_agree",
        "finding",
        None,
        text=contract([acceptance(words="the step\n   keeps   its place")]),
    ),
    # which binding counts
    Case(
        "retired_only_binding",
        "not_bound",
        "retired",
        text=contract(
            items=[
                item("dod-a", ["AC1"], []),
                item("dod-b", [], [], supersedes_ac_binding=[retirement()]),
            ]
        ),
    ),
    Case(
        "unsigned_proposal",
        "not_bound",
        "proposed_only",
        text=contract(items=[item(records=[record(accepted=None)], binds=["AC1"])]),
    ),
    Case(
        "self_accepted",
        "not_bound",
        "self_accepted",
        text=contract(items=[item(records=[record(accepted="lane-a")], binds=["AC1"])]),
    ),
    Case(
        "stale_hash_fitting_words",
        "not_bound",
        "stale_hash",
        text=contract(items=[item(records=[record(hashed="0" * 64)], binds=["AC1"])]),
    ),
]


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_prior_delivery_finding(case: Case) -> None:
    check(case)
