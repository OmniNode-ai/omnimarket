# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2: recall and precision per kind and field, with the upper bound printed."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_record_summary_fact_check_compute.extraction_measure import (
    MIN_CRITICAL_INSTANCES,
    ModelLabelledRecord,
    format_table,
    measure_extraction,
    miss_rate_upper_bound,
    table_violations,
)

from .conftest import RULES, load_fixture

pytestmark = pytest.mark.unit
LABELS = load_fixture("held_out_records.json")
RECORDS = tuple(
    ModelLabelledRecord(
        id=r["id"], kind=r["kind"], record=r["record"], facts=tuple(r["facts"])
    )
    for r in LABELS["records"]
)


def test_held_out_set_has_at_least_ten_records_per_kind_and_fifty_in_all() -> None:
    per_kind: dict[str, int] = {}
    for r in RECORDS:
        per_kind[r.kind] = per_kind.get(r.kind, 0) + 1
    assert len(RECORDS) >= 50
    assert min(per_kind.values()) >= 10
    assert len(per_kind) == 5


def test_table_meets_the_bars_and_prints_the_upper_bound() -> None:
    table = measure_extraction(RECORDS, RULES)
    print(format_table(table))
    assert table_violations(table, RULES) == []
    assert all(0.0 < m.miss_upper_bound <= 1.0 for m in table if m.instances)


def test_critical_fields_with_fewer_than_59_instances_are_unvalidated() -> None:
    table = measure_extraction(RECORDS, RULES)
    thin = [m for m in table if m.critical and m.instances < MIN_CRITICAL_INSTANCES]
    assert thin, "the held-out set is too small for any validated critical cell"
    assert all(m.unvalidated for m in thin)
    assert all(
        not m.unvalidated for m in table if m.instances >= MIN_CRITICAL_INSTANCES
    )


def test_a_rule_set_that_misses_a_critical_field_fails_the_table() -> None:
    broken = RULES.model_copy(update={"pr_states": ()})
    violations = table_violations(measure_extraction(RECORDS, broken), broken)
    assert any("pr_state: recall" in v for v in violations)


def test_an_unmarked_thin_critical_cell_is_a_violation() -> None:
    table = measure_extraction(RECORDS, RULES)
    unmarked = tuple(m.model_copy(update={"unvalidated": False}) for m in table)
    assert any("not unvalidated" in v for v in table_violations(unmarked, RULES))


def test_upper_bound_is_the_published_values() -> None:
    assert abs(miss_rate_upper_bound(0, 59) - 0.0487) < 0.001
    assert 0.25 < miss_rate_upper_bound(0, 10) < 0.27
