# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_rsd_delivery_observe_compute.

Seven plain decisions each answer one word or one value from a few facts. The contract decides the
order they are read in (step_order) and the one answer each word stands for (step_words). Adapters only
apply that and the orders of the record: choose_word, render_step, claim_owner, standing, source_read,
worker_revision_read and order_fact_of.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.models.rsd_delivery.model_evidence_after_merge import (
    ModelAfterMerge,
    WorkerRevisionState,
)
from omnimarket.models.rsd_delivery.model_evidence_checks import (
    ModelChecks,
    ModelFailingCheck,
)
from omnimarket.models.rsd_delivery.model_evidence_history import ModelHistory
from omnimarket.models.rsd_delivery.model_evidence_identity import (
    ChangeState,
    ModelIdentity,
    ModelPeople,
)
from omnimarket.models.rsd_delivery.model_evidence_reading import ReadingState
from omnimarket.models.rsd_delivery.model_evidence_readings import ModelReadings
from omnimarket.models.rsd_delivery.model_evidence_record import ModelEvidenceRecord
from omnimarket.models.rsd_delivery.model_evidence_standing_orders import (
    ModelStandingOrder,
    ModelStandingOrders,
    StandingOrderKind,
)
from omnimarket.models.rsd_delivery.model_next_step import (
    AnswerKind,
    ModelAnswer,
    ModelNextStep,
    ModelRsdDeliveryObserveComputeRequest,
    ModelRsdDeliveryObserveComputeResult,
)
from omnimarket.models.rsd_delivery.model_step_words import (
    ChecksWord,
    IdentityWord,
    ModelStepTable,
    ModelStepWordRow,
    OrdersWord,
    OwnerSource,
    ReadingsWord,
    StateWord,
    StepName,
    WordKind,
)

_PACKAGE = "omnimarket.nodes.node_rsd_delivery_observe_compute"
_WORDS = (IdentityWord, OrdersWord, StateWord, ChecksWord, ReadingsWord)


class HandlerRsdDeliveryObserveCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelRsdDeliveryObserveComputeRequest,
    ) -> ModelRsdDeliveryObserveComputeResult:
        evidence = request.evidence
        identity, people = evidence.identity, evidence.people
        readings, history = evidence.readings, evidence.history
        heads = {
            reading.value
            for reading in (
                identity.head_source_one,
                identity.head_source_two,
                identity.head_after,
            )
            if reading.state is ReadingState.read
        }
        head = (next(iter(heads)) if len(heads) == 1 else None) or ""
        orders = evidence.standing_orders
        stay_draft = standing(orders, StandingOrderKind.stay_draft)
        needs_key = standing(orders, StandingOrderKind.needs_key)
        words: dict[StepName, str] = {
            StepName.identity: identity_word(
                identity=identity,
                people=people,
                readings=readings,
                checks=evidence.checks,
                history=history,
            ),
            StepName.orders: orders_word(
                state=identity.state,
                draft=identity.draft,
                source_read=source_read(orders),
                stay_draft=stay_draft is not None,
                needs_key=needs_key is not None,
                worker_revision_read=worker_revision_read(evidence.after_merge),
            ),
            StepName.state: state_word(
                identity=identity, people=people, after_merge=evidence.after_merge
            ),
            StepName.checks: checks_word(
                checks=evidence.checks,
                history=history,
                head=head,
                draft=identity.draft,
            ),
            StepName.readings: readings_word(
                readings=readings,
                history=history,
                head=head,
                writer=people.writer_lane or "",
                workers=tuple(w.worker for w in evidence.after_merge.workers),
                draft=identity.draft,
            ),
        }
        table = step_table()
        row = choose_word(table, words)
        named = named_check(checks=evidence.checks, head=head)
        deciding: dict[str, ModelStandingOrder | None] = {
            OrdersWord.held_by_order: stay_draft,
            OrdersWord.key_needed: needs_key,
        }
        order = deciding.get(row.word)
        step = render_step(
            row,
            table=table,
            people=people,
            after_merge=evidence.after_merge,
            named_check=named,
            order=order,
        )
        return ModelRsdDeliveryObserveComputeResult(
            answer=ModelAnswer(
                next_step=step,
                action_key=action_key(
                    step=step,
                    evidence=evidence,
                    named_check=named,
                    order_fact=order_fact_of(row, order),
                ),
            )
        )


def load_step_table(contract: Mapping[str, Any]) -> ModelStepTable:
    """The table of the contract; a table that does not fit the words is refused."""
    rows = [ModelStepWordRow.model_validate(row) for row in contract["step_words"]]
    named = [row.word for row in rows]
    words = [word.value for enum in _WORDS for word in enum]
    twice = sorted({word for word in named if named.count(word) > 1})
    if twice:
        raise ValueError(f"two rows for one word: {twice}")
    if set(words) - set(named):
        raise ValueError(f"words without a row: {sorted(set(words) - set(named))}")
    if set(named) - set(words):
        raise ValueError(f"rows without a word: {sorted(set(named) - set(words))}")
    order = tuple(StepName(name) for name in contract["step_order"])
    if sorted(order) != sorted(StepName):
        raise ValueError(f"the order leaves a decision out or names it twice: {order}")
    steps = contract["named_exceptions"]["steps"]
    table = ModelStepTable(
        order=order,
        rows={row.word: row for row in rows},
        exception_steps=steps,
        owner_none_line=contract["owner_none_line"],
    )
    missing = [
        row.exception
        for row in rows
        if row.exception is not None and row.exception not in table.exception_steps
    ]
    if missing:
        raise ValueError(f"exceptions without a step: {missing}")
    return table


@lru_cache(maxsize=1)
def step_table() -> ModelStepTable:
    """The table of this node's packaged contract."""
    keys = ("step_order", "step_words", "named_exceptions", "owner_none_line")
    return load_step_table(
        {key: packaged_contract_value(_PACKAGE, key) for key in keys}
    )


def choose_word(
    table: ModelStepTable, words: Mapping[StepName, str]
) -> ModelStepWordRow:
    """The row of the first word, in the contract's order, that does not go on."""
    for name in table.order:
        row = table.rows[words[name]]
        if row.kind is not WordKind.goes_on:
            return row
    raise ValueError(f"no word stops: {dict(words)}")


def claim_owner(people: ModelPeople) -> str | None:
    """The one different nonblank owner candidate of a claim that was read, else none."""
    if people.source.state is not ReadingState.read:
        return None
    candidates = {owner for owner in people.owner_candidates if owner.strip()}
    return candidates.pop() if len(candidates) == 1 else None


def standing(
    orders: ModelStandingOrders, kind: StandingOrderKind
) -> ModelStandingOrder | None:
    """The order of this kind that decides: not revoked, the greatest (given_at, source_id).

    None when the source was not read or is stale, or no such order stands.
    """
    if not source_read(orders):
        return None
    of_kind = [
        order
        for order in orders.orders or ()
        if order.kind is kind and not order.revoked
    ]
    return max(
        of_kind, key=lambda order: (order.given_at, order.source_id), default=None
    )


def source_read(orders: ModelStandingOrders) -> bool:
    """The state of the orders source is read and it is not stale."""
    return orders.source.state is ReadingState.read and not orders.source.stale


def worker_revision_read(after_merge: ModelAfterMerge) -> bool:
    """Any recorded worker whose state is not not_read and whose revision is not blank."""
    return any(
        worker.state is not WorkerRevisionState.not_read
        and (worker.revision or "").strip()
        for worker in after_merge.workers
    )


def order_fact_of(
    row: ModelStepWordRow, order: ModelStandingOrder | None
) -> str | None:
    """The kind and text of the deciding order, only when the row takes its reason from it."""
    if not row.reason_from_order or order is None:
        return None
    return json.dumps(
        [order.kind.value, order.text], ensure_ascii=True, separators=(",", ":")
    )


def render_step(
    row: ModelStepWordRow,
    *,
    table: ModelStepTable,
    people: ModelPeople,
    after_merge: ModelAfterMerge,
    named_check: ModelFailingCheck | None,
    order: ModelStandingOrder | None = None,
) -> ModelNextStep:
    """The whole answer of one stopping row.

    A row's own reason is formatted with the named check. A row with reason_from_order takes the
    deciding order's text as it is: the text is data and is never formatted.
    """
    owner: str | None = None
    if row.owner is OwnerSource.claim:
        owner = claim_owner(people)
    elif row.owner is OwnerSource.worker and len(after_merge.workers) == 1:
        name = after_merge.workers[0].worker
        owner = name if name.strip() else None
    if row.reason_from_order:
        if order is None:
            raise ValueError(f"row {row.word} reads an order and none stands")
        reason = order.text
    else:
        reason = row.reason or ""
        if named_check is not None:
            reason = reason.format(
                name=named_check.name,
                run=named_check.run,
                attempt=named_check.attempt,
            )
    if row.owner is OwnerSource.claim and owner is None:
        reason = f"{reason}; {table.owner_none_line}"
    refusal = row.kind is WordKind.refusal
    return ModelNextStep(
        kind=AnswerKind(row.kind.value),
        observations=row.observations,
        step=row.step,
        exception=row.exception,
        exception_step=(
            None if row.exception is None else table.exception_steps[row.exception]
        ),
        owner=owner,
        reason=reason,
        refusal_reason=reason if refusal else None,
    )


def identity_word(
    identity: ModelIdentity,
    people: ModelPeople,
    readings: ModelReadings,
    checks: ModelChecks,
    history: ModelHistory,
) -> IdentityWord:
    """Take the first that fits. heads_differ: the values of the head readings that were
    read are not all the same. merge_revision_mismatch: the change is merged and
    names no merge revision, or is not merged and names one. head_unread: one of the
    three head readings is not_read or empty. claim_unread: the change is open and
    the claim source is not_read. readings_unread: the change is open and the
    readings source is not_read. proof_unread: the change is open and the proof
    source is not_read. reading_stale: a head, the checks or the history is marked
    stale, or the change is open and the claim, the readings or the proof is marked
    stale. ticket_not_single: not exactly one nonblank ticket candidate.
    owner_ambiguous: the change is open and has more than one different nonblank
    owner candidate. Otherwise passes. A source that was read and holds no value is
    read: never look at the value of the claim, the readings or the proof. An unread
    checks source or an unread history is no reason here. White space counts as empty
    for every id.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28849 fills it"
    )


def orders_word(
    state: ChangeState,
    draft: bool,
    source_read: bool,
    stay_draft: bool,
    needs_key: bool,
    worker_revision_read: bool,
) -> OrdersWord:
    """Take the first that fits. An order counts only when its source was read. An open
    change that is a draft: orders_unread when the source was not read,
    held_by_order when an order to stay a draft stands, otherwise no_order. A merged
    change: key_needed when the source was read, an order that needs a key stands
    and no worker revision was read, otherwise no_order. Every other change, also an
    open one that is ready: no_order.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28849 fills it"
    )


def state_word(
    identity: ModelIdentity,
    people: ModelPeople,
    after_merge: ModelAfterMerge,
) -> StateWord:
    """An open change: open. Closed without a merge: closed. A merged change: take the
    first that fits. worker_count: not exactly one worker is recorded. worker_unread:
    the worker's name is blank, its state is not_read, it names no revision, its
    state says another revision while it names the merge revision, or it names the
    merge revision while contains_merge is false. The worker has adopted when its
    revision is the merge revision or contains_merge is true. not_adopted:
    contains_merge is false. worker_unread also: neither the same revision nor a
    value in contains_merge. use_unread: the use state is not_read, or adopted_at or
    expected_job is empty, or a use is recorded and no writer lane is. A writer lane
    is recorded only when the claim source was read, is not stale and names a
    nonblank writer lane. used: the use state is read and at least one use counts.
    Otherwise use_missing. A use counts only when all hold: its worker is the
    recorded worker; its merge revision is the merge revision of the change; its job
    is the expected job; its outcome qualifies; it was observed later than
    adopted_at; its attesting lane is not blank and is neither the writer lane nor
    the name of the worker. White space counts as empty for every id.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28849 fills it"
    )


def checks_word(
    checks: ModelChecks,
    history: ModelHistory,
    head: str,
    draft: bool,
) -> ChecksWord:
    """Take the first that fits. pending: the source was read and the pending count is
    above zero, also when a check is red already. checks_unread: the source is not_read.
    checks_incomplete: the list was not read whole, or the total is zero, or passed,
    failed and pending do not add up to the total, or the verdict is neither red with a
    failed count above zero nor green with a failed count of zero, or the failing list
    is not complete: its number of entries, the number of DIFFERENT valid failing checks
    (name, run and attempt together) and the failed count are not all the same; a
    failing check with a blank name, or with a present attempt that is not above zero,
    is not valid. With a failed count of zero: settled. A failing check is unclassified
    when it has no cause or the cause unclassified, when its head is not the given head,
    or when its cause is test_result and it is not proven. A test result is proven when
    run, job and cause source are not blank, the red outcome is FAILED_CALL, facts_job
    is the job and facts_head is the given head. cause_unclassified: any failing check
    is unclassified. When a failing check has the cause test_result: history_unknown if
    the history is not_read or its repairs are none, otherwise test_failure.
    rerun_needed: a failing check has the cause stale_draft_run. Only draft_guard is
    left: settled on a draft, guard_on_ready on a ready change. White space counts as
    empty for every id.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28849 fills it"
    )


def readings_word(
    readings: ModelReadings,
    history: ModelHistory,
    head: str,
    writer: str,
    workers: tuple[str, ...],
    draft: bool,
) -> ReadingsWord:
    """Only reader rows at the given head count. Take the first that fits. A row at this
    head refuses, whoever wrote it: refused_history_unknown if the history is
    not_read or its repairs are none, otherwise refused. writer_unknown: a row at
    this head accepts from a nonblank lane that is none of the workers, and no writer
    lane is recorded: writer is empty. missing: no row at this head accepts from a
    nonblank lane that is neither the writer nor one of the workers. proof_missing:
    the proof did not pass, or names another head. held: the change is a draft.
    Otherwise green. White space counts as empty for every id.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28849 fills it"
    )


def named_check(
    checks: ModelChecks,
    head: str,
) -> ModelFailingCheck | None:
    """Among the failing checks whose cause is test_result and whose test result is proven
    (run, job and cause source not blank, red outcome FAILED_CALL, facts_job is the job,
    its head is the given head, facts_head is the given head), the one that sorts first
    by name, then run, then attempt, whatever the order of the list; a missing run sorts
    as empty text, a missing attempt as zero. None when there is none. White space
    counts as empty for every id.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28849 fills it"
    )


def action_key(
    step: ModelNextStep,
    evidence: ModelEvidenceRecord,
    named_check: ModelFailingCheck | None,
    order_fact: str | None,
) -> str:
    """The SHA-256 hex digest of one line that joins, with the separator character
    U+001F, exactly these facts in this order: answer kind; step; exception; owner;
    repository; number; the head revision when all three heads agree; the merge
    revision whenever the record names one, also when it contradicts the state;
    name, run and attempt of the named check when the step is check_red; the number
    of repairs. A fact that is absent joins as the word none. The line is encoded as
    UTF-8 with no newline at its end; an enum enters as its exact value and a number
    as a decimal integer. Nothing else enters: no clock, no request id, no error, no
    reason text, no order of rows. When an order fact is given it joins as one more,
    last fact; when none is given nothing is added.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28849 fills it"
    )
