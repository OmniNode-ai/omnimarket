"""Boundary examples count for a criterion in every spelling the closing gate accepts."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    _criteria_without_example,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    ModelRsdBoundaryExample,
)

pytestmark = pytest.mark.unit


def _example(criterion: str, **overrides: str) -> ModelRsdBoundaryExample:
    fields: dict[str, str] = {
        "criterion": criterion,
        "caller": "runtime_rsd_handover_check.main",
        "input": "value.txt=2",
        "observed_answer": "RSD-HANDOVER READY owed=0",
    }
    fields.update(overrides)
    return ModelRsdBoundaryExample(**fields)


@pytest.mark.parametrize("spelling", ["AC-1", "AC-01", "Ac1", " AC1 "])
def test_example_spellings_count_for_delivered_ac1(spelling: str) -> None:
    assert _criteria_without_example(("AC1",), (_example(spelling),)) == ()


@pytest.mark.parametrize("other", ["AC10", "AC1a"])
def test_other_labels_do_not_count_for_ac1(other: str) -> None:
    assert _criteria_without_example(("AC1",), (_example(other),)) == ("AC1",)


def test_example_in_the_other_spelling_covers_the_delivered_label() -> None:
    assert _criteria_without_example(("AC-01",), (_example("AC1"),)) == ()


def test_missing_label_reported_exactly_as_delivered() -> None:
    assert _criteria_without_example(("AC-01",), ()) == ("AC-01",)
    assert _criteria_without_example(("AC-01",), (_example("AC2"),)) == ("AC-01",)


@pytest.mark.parametrize("field", ["caller", "input", "observed_answer"])
@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_field_still_does_not_count(field: str, blank: str) -> None:
    assert _criteria_without_example(
        ("AC1",), (_example("AC1", **{field: blank}),)
    ) == ("AC1",)
