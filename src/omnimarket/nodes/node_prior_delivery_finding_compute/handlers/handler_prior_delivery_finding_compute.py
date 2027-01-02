# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_prior_delivery_finding_compute."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from omnimarket.enums.enum_prior_delivery_look import (
    EnumPriorDeliveryContractState,
    EnumPriorDeliveryLabelState,
    EnumPriorDeliveryReason,
    EnumPriorDeliveryVerdict,
)
from omnimarket.models.model_criteria_pins import bare_criterion_digest
from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryAnswer,
    ModelPriorDeliveryBase,
    ModelPriorDeliveryBoundLabel,
    ModelPriorDeliveryContract,
    ModelPriorDeliveryFindingComputeRequest,
    ModelPriorDeliveryFindingComputeResult,
    ModelPriorDeliveryQuote,
    ModelPriorDeliveryVerdict,
)
from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    _self_accepted_binding_records,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_parse import (
    UnreadableError,
    load_document,
)
from omnimarket.occ_contract_pin import (
    canonical_ac_label,
    criteria_by_label,
    criterion_hash,
)
from omnimarket.occ_criterion_units import DEFAULT_CRITERION_POLICY


class HandlerPriorDeliveryFindingCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelPriorDeliveryFindingComputeRequest,
    ) -> ModelPriorDeliveryFindingComputeResult:
        judge_line_value = judge_line(
            ticket=request.ticket,
            bases=request.bases,
            proves=request.proves,
            appends=request.appends,
            quotes=request.quotes,
            contract=request.contract,
            answers=request.answers,
        )
        return ModelPriorDeliveryFindingComputeResult(
            judge_line=judge_line_value,
        )


def judge_line(
    *,
    ticket: str,
    bases: tuple[ModelPriorDeliveryBase, ...],
    proves: tuple[str, ...],
    appends: tuple[str, ...],
    quotes: tuple[ModelPriorDeliveryQuote, ...],
    contract: ModelPriorDeliveryContract,
    answers: tuple[ModelPriorDeliveryAnswer, ...],
) -> ModelPriorDeliveryVerdict:
    """The finding of one waiting line, or why there is none."""
    distinct_bases: list[tuple[str, str]] = []
    for base in bases:
        pair = (base.repository, base.base)
        if pair not in distinct_bases:
            distinct_bases.append(pair)
    if len(distinct_bases) != 1:
        return ModelPriorDeliveryVerdict(
            verdict=EnumPriorDeliveryVerdict.NOT_JUDGED,
            reason=EnumPriorDeliveryReason.BASE_NOT_CLEAR,
            detail=f"distinct bases: {distinct_bases!r}",
            bound=(),
        )

    asked: list[str] = []
    for label in (*proves, *appends):
        if label not in asked:
            asked.append(label)
    if not asked:
        return ModelPriorDeliveryVerdict(
            verdict=EnumPriorDeliveryVerdict.NOT_JUDGED,
            reason=EnumPriorDeliveryReason.NO_LABEL_ASKED,
            detail="no label asked",
            bound=(),
        )

    quotes_by_label: dict[str, list[ModelPriorDeliveryQuote]] = {}
    for quote in quotes:
        quotes_by_label.setdefault(quote.label, []).append(quote)

    for label in asked:
        statements: list[str] = []
        for quote in quotes_by_label.get(label, []):
            if quote.statement not in statements:
                statements.append(quote.statement)
        if len(statements) > 1:
            return ModelPriorDeliveryVerdict(
                verdict=EnumPriorDeliveryVerdict.NOT_JUDGED,
                reason=EnumPriorDeliveryReason.TWO_QUOTES,
                detail=f"label {label!r} has two quotes: {statements!r}",
                bound=(),
            )

    missing: list[str] = [label for label in asked if label not in quotes_by_label]
    if missing:
        return ModelPriorDeliveryVerdict(
            verdict=EnumPriorDeliveryVerdict.NOT_JUDGED,
            reason=EnumPriorDeliveryReason.QUOTE_MISSING,
            detail=f"missing quotes for labels: {missing!r}",
            bound=(),
        )

    if contract.state is EnumPriorDeliveryContractState.FAILED:
        return ModelPriorDeliveryVerdict(
            verdict=EnumPriorDeliveryVerdict.OBSERVATION_FAILED,
            reason=EnumPriorDeliveryReason.CONTRACT_READ_FAILED,
            detail=contract.unavailable or "",
            bound=(),
        )
    if contract.state is EnumPriorDeliveryContractState.ABSENT:
        return ModelPriorDeliveryVerdict(
            verdict=EnumPriorDeliveryVerdict.NOT_BOUND,
            reason=EnumPriorDeliveryReason.CONTRACT_ABSENT,
            detail=f"contract absent at {contract.path!r}",
            bound=(),
        )

    document, refusal_reason, refusal_detail = read_contract(ticket, contract)
    if refusal_reason is not None:
        return ModelPriorDeliveryVerdict(
            verdict=EnumPriorDeliveryVerdict.NOT_JUDGED,
            reason=refusal_reason,
            detail=refusal_detail,
            bound=(),
        )

    if "dod_evidence" not in document or not isinstance(document["dod_evidence"], list):
        return ModelPriorDeliveryVerdict(
            verdict=EnumPriorDeliveryVerdict.NOT_JUDGED,
            reason=EnumPriorDeliveryReason.CONTRACT_UNREADABLE,
            detail="dod_evidence is missing or not a list",
            bound=(),
        )
    items: list[Mapping[str, Any]] = [
        item for item in document["dod_evidence"] if isinstance(item, Mapping)
    ]

    answers_by_label: dict[str, ModelPriorDeliveryAnswer] = {}
    for incoming_answer in answers:
        answers_by_label.setdefault(incoming_answer.label, incoming_answer)

    for label in asked:
        looked_up_answer = answers_by_label.get(label)
        if (
            looked_up_answer is None
            or looked_up_answer.state is EnumPriorDeliveryLabelState.UNREADABLE
        ):
            return ModelPriorDeliveryVerdict(
                verdict=EnumPriorDeliveryVerdict.NOT_JUDGED,
                reason=EnumPriorDeliveryReason.CONTRACT_UNREADABLE,
                detail=f"label {label!r} has no readable answer",
                bound=(),
            )

    for label in asked:
        bound_answer = answers_by_label[label]
        if (
            bound_answer.state is EnumPriorDeliveryLabelState.NOT_BOUND
            and bound_answer.reason == "the contract holds other words for it"
        ):
            return ModelPriorDeliveryVerdict(
                verdict=EnumPriorDeliveryVerdict.NOT_BOUND,
                reason=EnumPriorDeliveryReason.WORDS_DIFFER,
                detail=f"label {label!r}: the contract holds other words for it",
                bound=(),
            )

    for label in asked:
        checked_answer = answers_by_label[label]
        if checked_answer.state is EnumPriorDeliveryLabelState.NOT_BOUND:
            reason = (
                EnumPriorDeliveryReason.RETIRED
                if _is_retired(items, label)
                else EnumPriorDeliveryReason.UNBOUND
            )
            return ModelPriorDeliveryVerdict(
                verdict=EnumPriorDeliveryVerdict.NOT_BOUND,
                reason=reason,
                detail=f"label {label!r} is not bound: {checked_answer.reason}",
                bound=(),
            )

    quoted_by_label: dict[str, str] = {}
    for label in asked:
        quoted_by_label[label] = quotes_by_label[label][0].statement

    for label in asked:
        statements = _label_statements(document, label)
        quoted_line = quoted_by_label[label]
        if not statements or any(
            _criterion_words(statement, label) != _criterion_words(quoted_line, label)
            for statement in statements
        ):
            return ModelPriorDeliveryVerdict(
                verdict=EnumPriorDeliveryVerdict.NOT_BOUND,
                reason=EnumPriorDeliveryReason.WORDS_DIFFER,
                detail=f"label {label!r}: contract words differ from the quote",
                bound=(),
            )

    bound: list[ModelPriorDeliveryBoundLabel] = []
    for label in asked:
        quoted_line = quoted_by_label[label]
        binding_ids, claim_reason = label_claims(label, quoted_line, items)
        if claim_reason is not None:
            verdict = (
                EnumPriorDeliveryVerdict.NOT_JUDGED
                if claim_reason is EnumPriorDeliveryReason.VERIFIER_CANNOT_ASK
                else EnumPriorDeliveryVerdict.NOT_BOUND
            )
            return ModelPriorDeliveryVerdict(
                verdict=verdict,
                reason=claim_reason,
                detail=f"label {label!r}: {claim_reason.name}",
                bound=(),
            )
        bound.append(
            ModelPriorDeliveryBoundLabel(
                label=label,
                binding_ids=binding_ids,
                statement=quoted_line,
            )
        )

    return ModelPriorDeliveryVerdict(
        verdict=EnumPriorDeliveryVerdict.FINDING,
        reason=None,
        detail=f"all asked labels bound: {asked!r}",
        bound=tuple(bound),
    )


def label_claims(
    label: str, quoted: str, items: list[Mapping[str, Any]]
) -> tuple[tuple[str, ...], EnumPriorDeliveryReason | None]:
    """Which evidence items count for one asked label. Returns (ids of the counting items in contract order, None), or ((), reason) when no claim counts."""
    target = canonical_ac_label(label)

    criteria = criteria_by_label(f"## Acceptance criteria\n- [ ] {quoted}")
    expected_hash = criterion_hash(criteria[target]) if target in criteria else None

    retirements = resolve_retirements(items)
    applied = {
        (entry.item, canonical_ac_label(entry.label)) for entry in retirements.applied
    }
    retired_if_absent = {
        (entry.item, canonical_ac_label(entry.label))
        for entry in retirements.retired_if_absent
    }

    self_accepted_by_item: dict[str, list[str]] = {}
    for record_item_id, record_label, shown in _self_accepted_binding_records(items):
        if canonical_ac_label(record_label) == target:
            self_accepted_by_item.setdefault(record_item_id, []).append(shown)

    counting: list[str] = []
    seen: set[str] = set()
    has_claim = False
    causes: set[EnumPriorDeliveryReason] = set()

    for item in items:
        evidence_id: Any = item.get("id")
        if not isinstance(evidence_id, str):
            continue
        binds_ac: Any = item.get("binds_ac") or []
        ac_bindings: Any = item.get("ac_bindings") or []

        matching_bindings: list[Mapping[str, Any]] = [
            record
            for record in ac_bindings
            if isinstance(record, Mapping)
            and canonical_ac_label(str(record.get("label", ""))) == target
        ]
        is_claim = any(
            canonical_ac_label(str(value)) == target for value in binds_ac
        ) or bool(matching_bindings)
        if not is_claim:
            continue
        has_claim = True

        fails = False

        if (evidence_id, target) in retired_if_absent:
            causes.add(EnumPriorDeliveryReason.VERIFIER_CANNOT_ASK)
            fails = True

        if (evidence_id, target) in applied:
            causes.add(EnumPriorDeliveryReason.RETIRED)
            fails = True

        if evidence_id in self_accepted_by_item:
            if any(shown != "<none>" for shown in self_accepted_by_item[evidence_id]):
                causes.add(EnumPriorDeliveryReason.SELF_ACCEPTED)
            else:
                causes.add(EnumPriorDeliveryReason.PROPOSED_ONLY)
            fails = True

        if matching_bindings:
            for record in matching_bindings:
                record_hash: Any = record.get("criterion_hash")
                if (
                    record_hash is None
                    or expected_hash is None
                    or bare_criterion_digest(record_hash) != expected_hash
                ):
                    causes.add(EnumPriorDeliveryReason.STALE_HASH)
                    fails = True
                    break

        if not fails and evidence_id not in seen:
            seen.add(evidence_id)
            counting.append(evidence_id)

    if counting:
        return tuple(counting), None

    if not has_claim:
        return (), EnumPriorDeliveryReason.UNBOUND

    for reason in (
        EnumPriorDeliveryReason.VERIFIER_CANNOT_ASK,
        EnumPriorDeliveryReason.SELF_ACCEPTED,
        EnumPriorDeliveryReason.PROPOSED_ONLY,
        EnumPriorDeliveryReason.STALE_HASH,
        EnumPriorDeliveryReason.RETIRED,
    ):
        if reason in causes:
            return (), reason

    return (), EnumPriorDeliveryReason.UNBOUND


def read_contract(
    ticket: str, contract: ModelPriorDeliveryContract
) -> tuple[dict[Any, Any], EnumPriorDeliveryReason | None, str]:
    """The contract's mapping and None, or ({}, reason, detail) when it cannot be judged."""
    try:
        record = ModelRsdRecordedContract(
            expected_ticket=ticket,
            commit=contract.commit,
            path=contract.path,
            sha256=contract.sha256,
            text=contract.text,
        )
        mapping = load_document(record)
    except (ValidationError, UnreadableError) as exc:
        return {}, EnumPriorDeliveryReason.CONTRACT_UNREADABLE, str(exc)

    if "ticket_id" not in mapping:
        return (
            {},
            EnumPriorDeliveryReason.NO_TICKET_ID,
            f"no ticket_id for ticket {ticket}",
        )

    if mapping["ticket_id"] != ticket:
        return (
            {},
            EnumPriorDeliveryReason.OTHER_TICKET,
            f"ticket_id {mapping['ticket_id']} does not match ticket {ticket}",
        )

    if "requirements" in mapping:
        requirements = mapping["requirements"]
        if not isinstance(requirements, list):
            return (
                {},
                EnumPriorDeliveryReason.CONTRACT_UNREADABLE,
                "requirements is not a list",
            )
        for requirement in requirements:
            if not isinstance(requirement, dict):
                return (
                    {},
                    EnumPriorDeliveryReason.CONTRACT_UNREADABLE,
                    "requirement is not a mapping",
                )
            if "acceptance" not in requirement or not isinstance(
                requirement["acceptance"], list
            ):
                return (
                    {},
                    EnumPriorDeliveryReason.CONTRACT_UNREADABLE,
                    "acceptance is not a list",
                )
            for entry in requirement["acceptance"]:
                if isinstance(entry, str):
                    return (
                        {},
                        EnumPriorDeliveryReason.BARE_ACCEPTANCE_ENTRY,
                        f"bare acceptance entry: {entry}",
                    )
                if isinstance(entry, dict):
                    if not entry.get("id"):
                        return (
                            {},
                            EnumPriorDeliveryReason.BARE_ACCEPTANCE_ENTRY,
                            "acceptance entry has no id",
                        )
                else:
                    return (
                        {},
                        EnumPriorDeliveryReason.CONTRACT_UNREADABLE,
                        "acceptance entry is not a mapping",
                    )

    return mapping, None, ""


def _is_retired(items: list[Mapping[str, Any]], label: str) -> bool:
    """True when a retirement is what left the label without a binding."""
    target: str = canonical_ac_label(label)
    retired: set[tuple[str, str]] = {
        (entry.item, canonical_ac_label(entry.label))
        for entry in resolve_retirements(items).applied
    }
    for item in items:
        item_id: Any = item.get("id")
        if not isinstance(item_id, str):
            continue
        binds_ac: Any = item.get("binds_ac")
        if not isinstance(binds_ac, list):
            continue
        for bound_label in binds_ac:
            if (
                isinstance(bound_label, str)
                and canonical_ac_label(bound_label) == target
            ) and (item_id, target) in retired:
                return True
    return False


def _criterion_words(text: str, label: str) -> str:
    """A criterion's words before its falsifier, as whole text, with single spaces."""
    lowered = text.lower()
    cut = -1
    for marker in DEFAULT_CRITERION_POLICY.falsifier_markers:
        if marker:
            index = lowered.rfind(marker.lower())
            if index > cut:
                cut = index
    if cut >= 0:
        text = text[:cut]
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.replace("`", "").replace("**", "").replace("__", "")
    text = re.sub(r"\s+", " ", text).strip()
    if label and text.lower().startswith(label.lower()):
        following = text[len(label) : len(label) + 1]
        if not following.isdigit():
            text = text[len(label) :]
    return text.strip(" :-\u2013\u2014.;,(")


def _label_statements(document: dict[Any, Any], label: str) -> list[str]:
    """Every acceptance statement the contract's requirements hold for one label."""
    target: str = canonical_ac_label(label)
    requirements: Any = document.get("requirements", [])
    if not isinstance(requirements, list):
        return []
    statements: list[str] = []
    for requirement in requirements:
        if not isinstance(requirement, dict):
            continue
        acceptance: Any = requirement.get("acceptance", [])
        if not isinstance(acceptance, list):
            continue
        for entry in acceptance:
            if not isinstance(entry, dict):
                continue
            entry_id: Any = entry.get("id")
            if not isinstance(entry_id, str):
                continue
            if canonical_ac_label(entry_id) != target:
                continue
            statement: Any = entry.get("statement")
            if isinstance(statement, str):
                statements.append(statement)
    return statements
