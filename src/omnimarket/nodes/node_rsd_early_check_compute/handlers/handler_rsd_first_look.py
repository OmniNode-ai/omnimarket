# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide what one "this contract is complete now" is, and its record (OMN-28620).

Pure: the stored lines and the rule's answer are given. The first complete contract of an
assignment revision is the one first look. A later call with the same bytes from another run is
a second answer, while no correction stands; other bytes are a correction, linked and not judged.
Anything that could not be judged is ``not_judged``, never clean.

``python -m <this module> first-look`` and ``first-look-count`` take one JSON request on standard
input and write one JSON result on standard output. Nothing is read, run or stored here: the
hand-over check's node does that and asks these.
"""

from __future__ import annotations

import hashlib
import sys

import yaml

from omnimarket.models.model_binds_entry_answer import (
    EnumBindsAnswer,
    ModelBindsEntryAnswer,
)
from omnimarket.models.model_rsd_first_look import (
    EnumFirstLookBase,
    EnumFirstLookOutcome,
    EnumFirstLookPhase,
    EnumFirstLookStep,
    ModelFirstLookCall,
    ModelFirstLookCount,
    ModelFirstLookDecision,
    ModelFirstLookJudgement,
    ModelFirstLookRecord,
    ModelFirstLookRecords,
)

_CAUGHT = frozenset(
    {
        EnumBindsAnswer.MISSING_ENTRY,
        EnumBindsAnswer.INVALID_ENTRY,
        EnumBindsAnswer.NO_HOSTED_PROOF,
    }
)
_LOOKED = frozenset({EnumFirstLookOutcome.JUDGED, EnumFirstLookOutcome.NOT_JUDGED})


def _sha256_hex(text: str | None) -> str | None:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _has_doubled_id(text: str | None) -> bool:
    if text is None:
        return False
    try:
        parsed = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        return False  # the rule meets the same text and its failure is the fault
    if not isinstance(parsed, dict):
        return False
    evidence = parsed.get("dod_evidence")
    if not isinstance(evidence, list):
        return False
    seen: list[object] = []
    for entry in evidence:
        if not isinstance(entry, dict) or "id" not in entry:
            continue
        entry_id = entry["id"]
        if any(entry_id == previous for previous in seen):
            return True
        seen.append(entry_id)
    return False


def _same_bytes(call: ModelFirstLookCall, first: ModelFirstLookRecord) -> bool:
    return (
        _sha256_hex(call.head_text) == first.head_sha256
        and _sha256_hex(call.base_text) == first.base_sha256
        and call.base_state is first.base_state
    )


def _is_second_answer(
    call: ModelFirstLookCall,
    first: ModelFirstLookRecord,
    later: tuple[ModelFirstLookRecord, ...],
) -> bool:
    """Another run, the same bytes, and no correction yet."""
    answered = {first.run_id} | {
        r.run_id for r in later if r.phase is EnumFirstLookPhase.SECOND_ANSWER
    }
    return (
        first.outcome is EnumFirstLookOutcome.JUDGED
        and _same_bytes(call, first)
        and call.run_id not in answered
        and not any(r.phase is EnumFirstLookPhase.CORRECTION for r in later)
    )


def _asks_rule(request: ModelFirstLookJudgement) -> bool:
    """Only a first look and a second answer judge; nothing else asks the rule."""
    call = request.call
    if not call.complete or call.head_text is None:
        return False
    if call.base_state is EnumFirstLookBase.UNREAD:
        return False
    return request.first is None or _is_second_answer(
        call, request.first, request.later
    )


class HandlerRsdFirstLook:
    """One first-look judgement in, its record and the next step out."""

    def handle(self, request: ModelFirstLookJudgement) -> ModelFirstLookDecision:
        call, first = request.call, request.first
        record = self._look(request)
        if request.judged is None and request.fault is None and _asks_rule(request):
            return ModelFirstLookDecision(
                record=record, step=EnumFirstLookStep.ASK_RULE
            )
        if first is None:
            if record.outcome in _LOOKED:
                step = EnumFirstLookStep.CLAIM
            elif record.outcome is EnumFirstLookOutcome.MISSING:
                step = EnumFirstLookStep.APPEND
            else:
                step = EnumFirstLookStep.NOTHING
            return ModelFirstLookDecision(record=record, step=step)
        if not call.complete or call.head_text is None:
            return ModelFirstLookDecision(record=record, step=EnumFirstLookStep.NOTHING)
        link = {"first_invocation_id": first.invocation_id}
        if record.head_sha256 != first.head_sha256:
            linked = any(
                r.phase is EnumFirstLookPhase.CORRECTION
                and r.head_sha256 == record.head_sha256
                for r in request.later
            )
            correction = record.model_copy(
                update={
                    **link,
                    "phase": EnumFirstLookPhase.CORRECTION,
                    "outcome": EnumFirstLookOutcome.LINKED,
                    "reason": "",
                    "judged": (),
                }
            )
            return ModelFirstLookDecision(
                record=correction,
                step=EnumFirstLookStep.NOTHING if linked else EnumFirstLookStep.APPEND,
            )
        if _is_second_answer(call, first, request.later):
            return ModelFirstLookDecision(
                record=record.model_copy(
                    update={**link, "phase": EnumFirstLookPhase.SECOND_ANSWER}
                ),
                step=EnumFirstLookStep.APPEND,
            )
        return ModelFirstLookDecision(record=first, step=EnumFirstLookStep.NOTHING)

    def _look(self, request: ModelFirstLookJudgement) -> ModelFirstLookRecord:
        call = request.call

        outcome: EnumFirstLookOutcome
        reason: str
        judged: tuple[ModelBindsEntryAnswer, ...] = ()

        if not call.complete:
            outcome = EnumFirstLookOutcome.DRAFT
            reason = "draft"
        elif call.head_text is None:
            outcome = EnumFirstLookOutcome.MISSING
            reason = "no contract"
        elif call.base_state is EnumFirstLookBase.UNREAD:
            outcome = EnumFirstLookOutcome.NOT_JUDGED
            reason = "base unread"
        elif _has_doubled_id(call.head_text) or _has_doubled_id(call.base_text):
            outcome = EnumFirstLookOutcome.NOT_JUDGED
            reason = "doubled id"
        elif request.fault is not None:
            outcome = EnumFirstLookOutcome.NOT_JUDGED
            reason = "observer fault: " + request.fault
        elif not request.judged:
            outcome = EnumFirstLookOutcome.NOT_JUDGED
            reason = "no judged entry"
        else:
            outcome = EnumFirstLookOutcome.JUDGED
            reason = ""
            judged = request.judged

        return ModelFirstLookRecord(
            invocation_id=request.invocation_id,
            phase=EnumFirstLookPhase.FIRST_LOOK,
            outcome=outcome,
            reason=reason,
            at=request.at,
            ticket_id=call.ticket_id,
            run_id=call.run_id,
            assignment_revision=call.assignment_revision,
            rule_commit=call.rule_commit,
            base_state=call.base_state,
            base_sha256=_sha256_hex(call.base_text),
            head_sha256=_sha256_hex(call.head_text),
            scope=call.scope,
            scope_sha256=hashlib.sha256(
                "\n".join(call.scope).encode("utf-8")
            ).hexdigest(),
            judged=judged,
            first_invocation_id=None,
        )


def count_catches(
    records: tuple[ModelFirstLookRecord, ...],
) -> ModelFirstLookCount:
    first_looks_records = tuple(
        record
        for record in records
        if record.phase is EnumFirstLookPhase.FIRST_LOOK and record.outcome in _LOOKED
    )

    not_judged = sum(
        1
        for record in first_looks_records
        if record.outcome is EnumFirstLookOutcome.NOT_JUDGED
    )

    second_answers = tuple(
        record for record in records if record.phase is EnumFirstLookPhase.SECOND_ANSWER
    )
    corrections = tuple(
        record for record in records if record.phase is EnumFirstLookPhase.CORRECTION
    )

    def has_second_answer(first_look: ModelFirstLookRecord) -> bool:
        return any(
            second.first_invocation_id == first_look.invocation_id
            for second in second_answers
        )

    without_second_answer = sum(
        1 for record in first_looks_records if not has_second_answer(record)
    )

    catches = 0
    for first_look in first_looks_records:
        if first_look.outcome is not EnumFirstLookOutcome.JUDGED:
            continue
        if not any(entry.answer in _CAUGHT for entry in first_look.judged):
            continue
        if not any(
            second.first_invocation_id == first_look.invocation_id
            and second.judged == first_look.judged
            for second in second_answers
        ):
            continue
        if not any(
            correction.first_invocation_id == first_look.invocation_id
            for correction in corrections
        ):
            continue
        catches += 1

    return ModelFirstLookCount(
        first_looks=len(first_looks_records),
        not_judged=not_judged,
        without_second_answer=without_second_answer,
        catches=catches,
    )


def run(operation: str, text: str, handler: HandlerRsdFirstLook) -> int:
    if operation == "first-look":
        result = handler.handle(
            ModelFirstLookJudgement.model_validate_json(text)
        ).model_dump_json()
    else:
        result = count_catches(
            ModelFirstLookRecords.model_validate_json(text).records
        ).model_dump_json()
    sys.stdout.write(result + "\n")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] in (["first-look"], ["first-look-count"]):
        handler = HandlerRsdFirstLook()
        raise SystemExit(run(sys.argv[1], sys.stdin.read(), handler))
