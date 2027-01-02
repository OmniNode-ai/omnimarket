# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builders for the checks of the prior-delivery look (OMN-28678): contracts, quoted lines and the public entry."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

import yaml

from omnimarket.enums.enum_prior_delivery_look import (
    EnumPriorDeliveryContractState,
)
from omnimarket.models.model_prior_delivery_comparison import (
    ModelAskedLabel,
    ModelPriorDeliveryComparisonRequest,
)
from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryAnswer,
    ModelPriorDeliveryBase,
    ModelPriorDeliveryContract,
    ModelPriorDeliveryFindingComputeRequest,
    ModelPriorDeliveryQuote,
    ModelPriorDeliveryVerdict,
)
from omnimarket.nodes.node_prior_delivery_comparison_compute import (
    HandlerPriorDeliveryComparison,
)
from omnimarket.nodes.node_prior_delivery_finding_compute import (
    HandlerPriorDeliveryFindingCompute,
)
from omnimarket.occ_contract_pin import criteria_by_label, criterion_hash

TICKET = "OMN-7"
COMMIT = "c0ffee".ljust(40, "0")
WORDS = "the step keeps its place"


def line(label: str = "AC1", words: str = WORDS) -> str:
    return (
        f"{label}: {words} -- falsifier: `uv run pytest x.py` fails at the merge base"
    )


def pin_of(quoted: str, label: str = "AC1") -> str:
    """The recorded criterion hash of a quoted line, by the pin convention."""
    text = criteria_by_label(f"## Acceptance criteria\n- [ ] {quoted}")[label]
    return criterion_hash(text)


def record(
    label: str = "AC1",
    proposed: str = "lane-a",
    accepted: str | None = "lane-b",
    hashed: str | None = None,
) -> dict[str, str]:
    out = {"label": label, "proposed_by": proposed}
    out["criterion_hash"] = hashed or pin_of(line())
    if accepted is not None:
        out["accepted_by"] = accepted
    return out


def item(
    item_id: str = "dod-a",
    binds: list[str] | None = None,
    records: list[dict[str, str]] | None = None,
    **more: Any,
) -> dict[str, Any]:
    out: dict[str, Any] = {"id": item_id, **more}
    if binds is None and records is None:
        binds, records = ["AC1"], [record()]
    if binds is not None:
        out["binds_ac"] = binds
    if records is not None:
        out["ac_bindings"] = records
    return out


def retirement(
    target: str = "dod-a",
    label: str = "AC1",
    kind: str = "no_longer_applicable",
    by: str | None = None,
) -> dict[str, str]:
    out = {
        "item": target,
        "label": label,
        "reason_kind": kind,
        "reason": "replaced by a later item",
        "retired_by": "lane-c",
        "retired_at": "2026-12-01T00:00:00Z",
    }
    if by:
        out["superseded_by"] = by
    return out


def acceptance(
    label: str = "AC1", words: str = WORDS, statement: str | None = None
) -> dict[str, str]:
    return {"id": label, "statement": statement or f"{label}: {words}"}


def contract(
    entries: list[Any] | None = None,
    items: list[dict[str, Any]] | None = None,
    ticket: str | None = TICKET,
) -> str:
    document: dict[str, Any] = {}
    if ticket is not None:
        document["ticket_id"] = ticket
    document["requirements"] = [
        {"id": "r1", "acceptance": entries if entries is not None else [acceptance()]}
    ]
    document["dod_evidence"] = items if items is not None else [item()]
    return str(yaml.safe_dump(document, sort_keys=False, width=10_000))


@dataclass(frozen=True)
class Case:
    """One input of the finding decision and the answer written by hand."""

    name: str
    verdict: str
    reason: str | None
    text: str | None = field(default_factory=contract)
    proves: tuple[str, ...] = ("AC1",)
    appends: tuple[str, ...] = ()
    quotes: tuple[tuple[str, str], ...] = (("AC1", line()),)
    bases: tuple[tuple[str, str], ...] = (("omnimarket", "dev"),)
    state: str = "text"
    ticket: str = TICKET
    detail_has: tuple[str, ...] = ()
    bound: tuple[tuple[str, tuple[str, ...]], ...] | None = None
    also: tuple[str, ...] = ()  # other accepted reasons


def compare(
    ticket: str, text: str, quotes: list[ModelPriorDeliveryQuote]
) -> tuple[ModelPriorDeliveryAnswer, ...]:
    """The shared comparison's answers, as the step asks for them."""
    asked = tuple(ModelAskedLabel(label=q.label, statement=q.statement) for q in quotes)
    result = HandlerPriorDeliveryComparison().handle(
        ModelPriorDeliveryComparisonRequest(
            ticket=ticket, contract_text=text, asked=asked
        )
    )
    return tuple(
        ModelPriorDeliveryAnswer(
            label=a.label,
            state=a.state.value,
            reason=a.reason,
            binding_ids=a.binding_ids,
        )
        for a in result.labels
    )


def request(case: Case) -> ModelPriorDeliveryFindingComputeRequest:
    text = case.text if case.state == "text" else None
    asked = tuple(dict.fromkeys((*case.proves, *case.appends)))
    quotes = tuple(
        ModelPriorDeliveryQuote(label=a, statement=b) for a, b in case.quotes
    )
    answers = (
        compare(case.ticket, text, [q for q in quotes if q.label in asked])
        if text is not None
        else ()
    )
    return ModelPriorDeliveryFindingComputeRequest(
        ticket=case.ticket,
        bases=tuple(
            ModelPriorDeliveryBase(repository=a, base=b) for a, b in case.bases
        ),
        proves=case.proves,
        appends=case.appends,
        quotes=quotes,
        contract=ModelPriorDeliveryContract(
            state=EnumPriorDeliveryContractState(case.state),
            path=f"contracts/{case.ticket}.yaml",
            commit=None if case.state == "failed" else COMMIT,
            sha256=hashlib.sha256(text.encode()).hexdigest()
            if text is not None
            else None,
            text=text,
            unavailable="time" if case.state == "failed" else None,
        ),
        answers=answers,
    )


def judge(case: Case) -> ModelPriorDeliveryVerdict:
    return HandlerPriorDeliveryFindingCompute().handle(request(case)).judge_line


def check(case: Case) -> None:
    got = judge(case)
    reason = got.reason.value if got.reason else None
    assert got.verdict.value == case.verdict, f"{case.name}: {got}"
    assert reason in (case.reason, *case.also), f"{case.name}: {got}"
    for part in case.detail_has:
        assert part in got.detail, f"{case.name}: {part!r} not in {got.detail!r}"
    if case.verdict != "finding":
        assert got.bound == (), f"{case.name}: {got.bound}"
        return
    asked = tuple(dict.fromkeys((*case.proves, *case.appends)))
    assert tuple(b.label for b in got.bound) == asked, f"{case.name}: {got.bound}"
    for label_name, ids in case.bound or (("AC1", ("dod-a",)),):
        found = next(b for b in got.bound if b.label == label_name)
        assert found.binding_ids == ids, f"{case.name}: {found}"
        assert found.statement == dict(case.quotes)[label_name]
