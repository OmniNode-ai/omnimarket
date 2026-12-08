# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reducer's judge: the file judge's guards, composed as one verdict (OMN-22915, L10; OMN-19609).

The guards are the checks the file judge runs, ported as pure functions with their refusal rule names
unchanged: the row grammar (``omnimarket.handlers.ledger_row_grammar``), then the state guards in the
file judge's order: the ruling guard, the friction guard, the operator-question guard, the grammar's
state half (ids, hold surfaces, the CLAIM a TERMINAL closes) and the ruling citation. The shadow judge,
the guard replay and the database writer judge with this one function, so they cannot drift apart.

``existing`` is the ledger text before the row. The few reads that reach past it (a FRICTION row of the
lane, the stamps of RULING rows, the operator-question history) go through ``history``; without one
they read ``existing`` alone.
"""

from __future__ import annotations

from typing import Protocol

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.nodes.node_work_ledger_reducer_compute.logic import (
    work_ledger_friction_guard as friction_guard,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.logic import (
    work_ledger_question_guard as question_guard,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.logic import (
    work_ledger_ruling_guard as ruling_guard,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.logic.work_ledger_ruling_citation import (
    ruling_citation_refusal,
    ruling_stamps_in,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.models.model_work_ledger_judge import (
    EnumJudgeVerdict,
    ModelJudgeVerdict,
)

_RULE_SEPARATOR = " -- "


def rule_of(refusal: str) -> str:
    """The refusal's rule name: the text before the first separator, the reason's own words after."""
    return refusal.split(_RULE_SEPARATOR, 1)[0]


class JudgeHistory(Protocol):
    """The reads of the state guards that reach past the text the judge is handed."""

    def has_friction_row(self, lane: str) -> bool:
        """Whether a FRICTION row of ``lane`` is on the ledger outside ``existing``."""
        ...

    def ruling_stamps(self) -> frozenset[str]:
        """The stamp of every RULING row on the ledger."""
        ...

    def question_rows(self) -> str:
        """The MSG, ACK, RULING and OPERATOR-CONSENT rows on the ledger, oldest first."""
        ...


def _refusal(
    row: str, existing: str, ledger_name: str, history: JudgeHistory | None
) -> str | None:
    payload = grammar.refusal_for_payload(row, ledger_name)
    if payload is not None:
        return payload
    ruling = ruling_guard.refusal_for_payload(row, existing, ledger_name)
    if ruling is not None:
        return ruling
    friction = friction_guard.refusal_for_payload(
        row,
        existing,
        ledger_name,
        archived_friction=None if history is None else history.has_friction_row,
    )
    if friction is not None:
        return friction
    if grammar.governs(ledger_name) and "operator" in row:
        question = question_guard.refusal_for_payload(
            row,
            existing if history is None else history.question_rows(),
            ledger_name,
        )
        if question is not None:
            return question
    state = grammar.refusal_for_state(row, existing, ledger_name)
    if state is not None:
        return state
    if not grammar.governs(ledger_name):
        return None
    return ruling_citation_refusal(
        row,
        (lambda: ruling_stamps_in(existing))
        if history is None
        else (lambda: history.ruling_stamps() | ruling_stamps_in(existing)),
        ledger_name,
    )


def judge_row(
    row: str,
    existing: str,
    ledger_name: str,
    *,
    history: JudgeHistory | None = None,
) -> ModelJudgeVerdict:
    """Accept or refuse ``row`` appended to the ledger text ``existing``; pure given ``history``."""
    refusal = _refusal(row, existing, ledger_name, history)
    if refusal is None:
        return ModelJudgeVerdict(verdict=EnumJudgeVerdict.ACCEPT)
    return ModelJudgeVerdict(
        verdict=EnumJudgeVerdict.REFUSE, rule=rule_of(refusal), reason=refusal
    )


def verdict_difference(
    first: ModelJudgeVerdict, second: ModelJudgeVerdict, *, names: tuple[str, str]
) -> str | None:
    """How two verdicts differ, naming each side, or None when they are the same verdict and rule."""
    a_name, b_name = names
    if first.verdict is not second.verdict:
        accepted, refused, refusing = (
            (a_name, b_name, second)
            if first.verdict is EnumJudgeVerdict.ACCEPT
            else (b_name, a_name, first)
        )
        return f"{accepted} accepted; {refused} refused under {refusing.rule}"
    if first.verdict is EnumJudgeVerdict.REFUSE and first.rule != second.rule:
        return f"both refused; {a_name} rule {first.rule}, {b_name} rule {second.rule}"
    return None


__all__: list[str] = ["JudgeHistory", "judge_row", "rule_of", "verdict_difference"]
