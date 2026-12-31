# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_rsd_delivery_observe_compute."""

from __future__ import annotations

from omnimarket.models.rsd_delivery.model_evidence_record import ModelEvidenceRecord
from omnimarket.models.rsd_delivery.model_next_step import (
    ModelAnswer,
    ModelNextStep,
    ModelRsdDeliveryObserveComputeRequest,
    ModelRsdDeliveryObserveComputeResult,
)


class HandlerRsdDeliveryObserveCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelRsdDeliveryObserveComputeRequest,
    ) -> ModelRsdDeliveryObserveComputeResult:
        decide_next_step_value = decide_next_step(
            evidence=request.evidence,
        )
        answer_value = answer(
            evidence=request.evidence,
            request_id=request.request_id,
            decide_next_step=decide_next_step_value,
        )
        return ModelRsdDeliveryObserveComputeResult(
            answer=answer_value,
        )


def decide_next_step(evidence: ModelEvidenceRecord) -> ModelNextStep:
    """Answer the next step of one change from one frozen evidence record, by the rule of the agreed plan.

            Identity first. Answer head_disagrees when the three head readings of the identity part do not
            name one revision, when a merged change names no merge revision, or when a change that is not
            merged names one. Answer source_unread with the reason when a head reading, the people claim,
            the readings source or the proof reading is stored not_read, and when any reading
            of the record is marked stale. An unknown history is no reason here; the rule for an unknown
            history below says where it counts. Answer source_unread with the reason when the ticket candidates
            of the title are not exactly one, when the owner claim holds more than one candidate or none,
            or when no writer lane is recorded.

            Then take the first rule that fits, in this order.

            1 Merged. Give the observation merged. When the after merge part does not name exactly one
            worker, answer the typed refusal worker_count_not_one. The worker revision is not_read: the
            exception adoption_unread with the observations merged. The worker runs a revision other than
            the merge revision: no exception, the step adoption, the observations merged. The worker runs
            the merge revision: give the observation adopted. The use state is not_read: the exception
            first_use_unread with the observations merged and adopted. The use state is none_yet, or no
            recorded use counts: no exception, the step first_use, the observations merged and adopted. A
            use counts only when its worker is the recorded worker, its merge revision is the merge
            revision of the record, its job is named, its outcome qualifies, it was observed after the
            observed time of the worker revision reading, and its attesting lane is neither the writer
            lane nor the worker itself; a use attested by the writer or by the worker is no use, however
            right its identities are. A counting use gives the step merged with the observations merged
            and adopted.

            2 Closed without a merge. Give the observation closed and the typed refusal
            closed_without_merge; the change never advances.

            3 A required check still pending. The pending count above zero gives the step
            check_pending with the observation check_pending, also when another check is red already.

            4 Every required check settled, so the pending count is zero. The counts of the
            source-control source are only all checks seen, observations beside the head-bound
            projection; the projection carries the verdict and the failing names, and no repair
            follows from the counts alone. The two agree when the verdict is red and the failed count
            is above zero, or the verdict is green and the failed and pending counts are zero, or the
            verdict is pending and the pending count is above zero. First: the checks are incomplete,
            which means the list was not read whole, or the source is stored not_read, or the total is
            zero, or the passed, failed and pending counts do not add up to the total, or the verdict
            and the counts disagree: the exception source_unread, never a repair step. A total of
            zero is incomplete, never green. A failing check carries the cause test_result only when
            its red-facts record, read for its run at the head of the record, carries the typed
            outcome FAILED_CALL; a digest kind of junit alone decides nothing, and any other red
    facts state, a missing record, or a record for another head or run leaves the cause
            unclassified. Then, in this order: a failing check is unclassified: the step
            diagnose_cause with the observation check_red, never a repair, also when another red is
            classified. Otherwise failing checks carry the cause test_result: the step check_red with
            the observation check_red for the one whose check identity sorts first, by name, then
            run, then attempt, whatever the order of the entries. Otherwise a failing check carries
            the cause stale_draft_run: its next step is a new run, never a repair, so the step is
            check_pending with the observation check_pending. Otherwise only failing checks with the
            cause draft_guard are left: on a draft change they count as not run yet and the rule goes
            on; on a ready change they map to nothing and the answer is the typed refusal
            draft_guard_red_on_ready_change.

            5 Reader and proof at the head of the record, for draft and ready changes alike. A refused
            reader row at this head: the exception reader_refused with the observation reading_refused.
            Then no accepted reader row at this head from a lane that is neither the writer lane nor the
            recorded worker: the exception reader_missing with the observation reading_missing. Then the
            proof answer missing, not passed, or attesting another head: the exception proof_missing. An
            accepted reader row at this head from an independent lane with the proof answer passed at the
            same head gives the observation reading_accepted, and the check state of the same head is
            named after the reading, never before it.

            6 A draft change with all of that present: the exception draft_held with the observation
            reading_accepted.

            7 A ready change, complete with the passed count equal to the total, green, read and
            proven at the same head: the step check_green
            with the observations reading_accepted and check_green.

            The history is unknown when its source is stored not_read or its repair count is none, as
            on a first request. Where rule 4 would give the step check_red for a proven test failure, or
            rule 5 would give the exception reader_refused for a refused reading, and the history is
            unknown, answer the exception source_unread instead, with no observations and a reason that
            names the history, never a repair. An unknown history changes no other answer. An unknown
            repair count is never zero.

            The owner of every answer of the kinds observations and exception is the one owner candidate
            of the claim, and on the merged path the recorded worker. Every answer is exactly one of the
            three kinds: observations with a step, one exception of the closed list with its step of the
            contract table, or one typed refusal with its reason; never two kinds at once. The reason
            field of a refusal holds exactly its reason word, and the reason field of every other answer
            names its cause in plain words. The number of repairs of the history is carried unchanged.
            Every input this rule does not map is the typed refusal unmapped_input.

    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28839 fills it"
    )


def answer(
    evidence: ModelEvidenceRecord, request_id: str, decide_next_step: ModelNextStep
) -> ModelAnswer:
    """Give the final answer of one evidence record: the decided next step carried unchanged, and its action key.

    The action key is the SHA-256 hex digest of one line of text that joins, with one separator
    character between them, the stable facts of the answer only: the answer kind, the step when
    the kind is observations, the exception when the kind is exception, the owner, the
    repository, the number, the head revision the record agrees on, the merge revision when the
    change is merged, the name, the run and the attempt of the check the step check_red names,
    and the number of repairs of the history. A fact that is absent joins as the word none.

    Reading times, request ids, error texts, reason texts and the order of the rows never enter
    the key. Asking the same evidence twice gives the same key. One changed stable fact gives
    another key. The decided next step is placed in the answer unchanged, whatever its kind.
    """
    raise RuntimeError(
        "the body of this decision is not written yet: OMN-28839 fills it"
    )
