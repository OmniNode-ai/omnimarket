# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28678 AC1: one shared comparison, and the read-first check asks it and answers as before.

``recorded_comparison_table.json`` holds contract texts and the answer the read-first handler gave for each
before the comparison was taken out of it (OMN-28678); those answers are compared byte for byte.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.enums.enum_prior_delivery_state import EnumPriorDeliveryState
from omnimarket.models.model_prior_delivery_comparison import (
    ModelAskedLabel,
    ModelLabelComparison,
    ModelPriorDeliveryComparisonRequest,
)
from omnimarket.nodes.node_rsd_read_first_effect.handlers import (
    handler_rsd_read_first as read_first,
)
from omnimarket.protocols.protocol_prior_delivery_comparison import (
    ProtocolPriorDeliveryComparison,
)

_TABLE = json.loads(
    Path(__file__).with_name("recorded_comparison_table.json").read_text("utf-8")
)
_WORDS = "the step keeps its place"
_LINE = f"AC1: {_WORDS} -- falsifier: `uv run pytest tests/x.py` fails"


def _comparison() -> ProtocolPriorDeliveryComparison:
    comparison: ProtocolPriorDeliveryComparison = (
        read_first.build_prior_delivery_container().get_service(
            ProtocolPriorDeliveryComparison
        )
    )
    return comparison


def _fake_git(case: dict[str, Any]) -> Any:
    def git(worktree: Path, deadline: float, *args: str) -> str | None:
        value = case["listed"] if args[0] == "ls-tree" else case["contract"]
        return None if value is None else str(value)

    return git


def _answer(case: dict[str, Any]) -> str:
    criterion = read_first._Criterion(case["label"], case["line"], "", ())
    try:
        read_first._refuse_unbound("OMN-1", criterion, Path(), 0.0, _comparison())
    except read_first._ProceedError as exc:
        return str(exc)
    return ""


def test_the_table_holds_enough_contracts() -> None:
    assert len({case["contract"] for case in _TABLE}) >= 20


@pytest.mark.parametrize("case", _TABLE, ids=[case["name"] for case in _TABLE])
def test_old_and_new_road_answer_byte_for_byte(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(read_first, "_git", _fake_git(case))
    assert _answer(case).encode() == case["old_answer"].encode()


def _ask(text: str | None, *asked: tuple[str, str]) -> tuple[ModelLabelComparison, ...]:
    request = ModelPriorDeliveryComparisonRequest(
        ticket="OMN-1",
        contract_text=text,
        asked=tuple(ModelAskedLabel(label=a, statement=b) for a, b in asked),
    )
    return _comparison().handle(request).labels


def test_answers_per_label_bound_not_bound_and_unreadable() -> None:
    text = (
        "requirements:\n  - acceptance:\n"
        f"      - {{id: AC1, statement: {_WORDS}}}\n"
        "      - {id: AC2, statement: other}\n"
        "dod_evidence:\n  - {id: dod-a, binds_ac: [AC1]}\n  - {id: dod-b, binds_ac: [AC1]}\n"
    )
    first, second = _ask(text, ("AC1", _LINE), ("AC2", "AC2: other"))
    assert (first.state, first.binding_ids, first.statement) == (
        EnumPriorDeliveryState.BOUND,
        ("dod-a", "dod-b"),
        _LINE,
    )
    assert second.state is EnumPriorDeliveryState.NOT_BOUND
    assert second.reason == "the contract binds only other requirements (AC1)"
    (unread,) = _ask(None, ("AC1", _LINE))
    assert unread.state is EnumPriorDeliveryState.UNREADABLE


def test_two_different_quotes_of_one_label_are_not_read() -> None:
    (only,) = _ask("dod_evidence: []\n", ("AC1", "AC1: one"), ("AC1", "AC1: two"))
    assert only.state is EnumPriorDeliveryState.UNREADABLE
    assert only.reason == "two different quotes of one label"
