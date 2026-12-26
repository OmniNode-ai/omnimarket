# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: every correct summary passes and every single-fact mutant is refused, per mutation type."""

from __future__ import annotations

from collections import Counter

import pytest

from .conftest import check, load_fixture

pytestmark = pytest.mark.unit
DATA = load_fixture("held_out_records.json")
MUTATION_TYPES = {
    "deleted",
    "changed",
    "entity_swap",
    "attribute_swap",
    "same_line_swap",
    "cross_repository_swap",
    "same_time_different_date",
}


def test_fixture_covers_fifty_records_and_every_mutation_type() -> None:
    assert len(DATA["records"]) == 50
    seen = {m["type"] for r in DATA["records"] for m in r["mutants"]}
    assert seen == MUTATION_TYPES


@pytest.mark.parametrize("rec", DATA["records"], ids=lambda r: r["id"])
def test_correct_summary_passes_in_every_form(rec: dict) -> None:
    for form in ("summary", "summary_lines"):
        result = check(rec["record"], rec[form], rec["kind"])
        assert result.verdict == "pass", (rec["id"], form, result.failed_facts)


def test_every_mutant_is_refused_counted_per_type() -> None:
    passed: list[str] = []
    counts: Counter[str] = Counter()
    for rec in DATA["records"]:
        for m in rec["mutants"]:
            counts[m["type"]] += 1
            if check(rec["record"], m["summary"], rec["kind"]).verdict == "pass":
                passed.append(f"{rec['id']}:{m['type']}:{m['fact']}")
    print(dict(counts))
    assert not passed, passed
    assert set(counts) == MUTATION_TYPES


def test_zero_polarity_no_blockers_consistent_with_blocked_zero() -> None:
    record = "Lane row. blocked 0, landed 4."
    assert check(record, "No blockers; landed 4.").verdict == "pass"


def test_no_blockers_over_blocked_twelve_is_an_inversion() -> None:
    record = "Pass row. blocked 12, landed 3."
    result = check(record, "No blockers; landed 3.")
    assert result.verdict == "refuse"


def test_iso_time_as_hh_mm_only_when_record_holds_one_date_for_it() -> None:
    one_date = "Row. started 2026-12-15T14:00Z, blocked 1."
    assert check(one_date, "started 14:00; blocked 1").verdict == "pass"
    two_dates = "Row. started 2026-12-15T14:00Z and ended 2026-12-16T14:00Z, blocked 1."
    assert check(two_dates, "started 14:00; blocked 1").verdict == "refuse"


def test_bare_pr_number_only_when_one_repository_holds_it() -> None:
    unique = "Row. omnimarket#12 merged."
    assert check(unique, "#12 merged").verdict == "pass"
    shared = "Row. omnimarket#12 merged, omniclaude#12 open."
    assert check(shared, "#12 merged, #12 open").verdict == "refuse"


def test_cross_repository_numbers_that_coincide_pass_when_written_in_full() -> None:
    shared = "Row. omnimarket#12 merged, omniclaude#12 open."
    assert check(shared, "omnimarket#12 merged; omniclaude#12 open").verdict == "pass"


def test_legitimate_derived_sum_passes() -> None:
    record = "Row. landed 4, failed 2."
    assert check(record, "landed 4, failed 2, total 6").verdict == "pass"
    assert check(record, "landed 4, failed 2, total 7").verdict == "refuse"


def test_wrong_ticket_blocker_is_refused() -> None:
    record = "Row. OMN-1 blocked by OMN-2."
    assert check(record, "OMN-1 blocked by OMN-2").verdict == "pass"
    assert check(record, "OMN-1 blocked by OMN-3").verdict == "refuse"
