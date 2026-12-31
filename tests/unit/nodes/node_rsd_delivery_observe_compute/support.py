# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builders of invented evidence records for the next-step checks (OMN-28839).

Every repository, lane, worker and revision here is invented; nothing names a real
host, lane, person or repository. The answers were fixed from the agreed plan and
its amendments before any decision body existed.
"""

from __future__ import annotations

from datetime import UTC, datetime

from omnimarket.models.rsd_delivery.model_evidence_after_merge import (
    ModelAfterMerge,
    ModelRealUse,
    ModelWorkerRevision,
    UseOutcome,
    UseReading,
    WorkerRevisionState,
)
from omnimarket.models.rsd_delivery.model_evidence_checks import (
    CheckVerdict,
    ModelChecks,
    ModelFailingCheck,
    RedCause,
)
from omnimarket.models.rsd_delivery.model_evidence_history import ModelHistory
from omnimarket.models.rsd_delivery.model_evidence_identity import (
    ChangeState,
    ModelIdentity,
    ModelPeople,
)
from omnimarket.models.rsd_delivery.model_evidence_reading import (
    ModelSourceReading,
    ReadingState,
)
from omnimarket.models.rsd_delivery.model_evidence_readings import (
    ModelProofAnswer,
    ModelReaderRow,
    ModelReadings,
    ReaderVerdict,
)
from omnimarket.models.rsd_delivery.model_evidence_record import ModelEvidenceRecord
from omnimarket.models.rsd_delivery.model_next_step import (
    ModelRsdDeliveryObserveComputeRequest,
)
from omnimarket.nodes.node_rsd_delivery_observe_compute.handlers.handler_rsd_delivery_observe_compute import (
    HandlerRsdDeliveryObserveCompute,
)

HEAD = "f" * 40
OLD_HEAD = "e" * 40
MERGE = "d" * 40
BASE = "c" * 40
AT = datetime(2026, 12, 31, 3, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 31, 3, 30, 0, tzinfo=UTC)
EVEN_LATER = datetime(2026, 12, 31, 4, 0, 0, tzinfo=UTC)
WRITER = "lane-writer"
OWNER = "lane-owner"
READER = "lane-reader"
WORKER = "worker-run"


def read(
    value: str | None,
    at: datetime = AT,
    stale: bool = False,
) -> ModelSourceReading:
    return ModelSourceReading(
        value=value,
        state=ReadingState.read,
        read_at=at,
        error=None,
        stale=stale,
    )


def not_read(at: datetime = AT, error: str = "query refused") -> ModelSourceReading:
    return ModelSourceReading(
        value=None,
        state=ReadingState.not_read,
        read_at=at,
        error=error,
        stale=False,
    )


def identity(
    head: str = HEAD,
    second_head: str | None = None,
    head_after: str | None = None,
    ticket: tuple[str, ...] = ("OMN-1",),
    draft: bool = False,
    state: ChangeState = ChangeState.open,
    merge_revision: str | None = None,
    base: str = BASE,
) -> ModelIdentity:
    return ModelIdentity(
        head_source_one=read(head),
        head_source_two=read(second_head if second_head is not None else head),
        head_after=read(head_after if head_after is not None else head, at=LATER),
        base=base,
        ticket_candidates=ticket,
        draft=draft,
        state=state,
        merge_revision=merge_revision,
    )


def people(
    writer: str | None = WRITER,
    owners: tuple[str, ...] = (OWNER,),
    source: ModelSourceReading | None = None,
) -> ModelPeople:
    return ModelPeople(
        source=source if source is not None else read("claimed"),
        writer_lane=writer,
        owner_candidates=owners,
    )


def failing(
    name: str,
    run: str | None = "r1",
    attempt: int | None = 1,
    head: str = HEAD,
    cause: RedCause | None = RedCause.test_result,
    source_name: str | None = "checks-page",
    digest_kind: str | None = "junit",
    red_outcome: str | None = "FAILED_CALL",
) -> ModelFailingCheck:
    return ModelFailingCheck(
        name=name,
        run=run,
        attempt=attempt,
        head=head,
        cause=cause,
        cause_source=source_name,
        digest_kind=digest_kind,
        red_outcome=red_outcome,
    )


def checks(
    total: int = 3,
    passed: int = 3,
    failed: int = 0,
    pending: int = 0,
    verdict: CheckVerdict = CheckVerdict.green,
    entries=(),
    read_whole: bool = True,
    source: ModelSourceReading | None = None,
    stale: bool = False,
) -> ModelChecks:
    return ModelChecks(
        source=source if source is not None else read("checks", stale=stale),
        read_whole=read_whole,
        total=total,
        passed=passed,
        failed=failed,
        pending=pending,
        projection_verdict=verdict,
        failing=tuple(entries),
    )


def reader_row(
    lane: str = READER,
    verdict: ReaderVerdict = ReaderVerdict.accepted,
    head: str = HEAD,
) -> ModelReaderRow:
    return ModelReaderRow(lane=lane, verdict=verdict, head=head)


def proof(
    passed: bool | None = True,
    head: str | None = HEAD,
    source: ModelSourceReading | None = None,
) -> ModelProofAnswer:
    return ModelProofAnswer(
        source=source if source is not None else read("proof"),
        head=head,
        passed=passed,
        reasons=("matched",),
    )


def readings(
    rows=(),
    proof_answer: ModelProofAnswer | None = None,
    source: ModelSourceReading | None = None,
) -> ModelReadings:
    return ModelReadings(
        source=source if source is not None else read("rows"),
        rows=tuple(rows),
        proof=proof_answer if proof_answer is not None else proof(),
    )


def worker(
    worker_name: str = WORKER,
    state: WorkerRevisionState = WorkerRevisionState.read,
    revision: str | None = MERGE,
    at: datetime = LATER,
) -> ModelWorkerRevision:
    return ModelWorkerRevision(
        worker=worker_name,
        state=state,
        revision=revision,
        observed_at=at,
    )


def use(
    worker_name: str = WORKER,
    merge: str = MERGE,
    job: str = "job-7",
    at: datetime = EVEN_LATER,
    attested_by: str = READER,
    outcome: UseOutcome = UseOutcome.qualifies,
) -> ModelRealUse:
    return ModelRealUse(
        worker=worker_name,
        merge_revision=merge,
        job=job,
        observed_at=at,
        attested_by_lane=attested_by,
        outcome=outcome,
    )


def after_merge(
    workers=(),
    use_state: UseReading = UseReading.none_yet,
    uses=(),
) -> ModelAfterMerge:
    return ModelAfterMerge(
        workers=tuple(workers),
        use_state=use_state,
        uses=tuple(uses),
    )


def history(
    repairs: int | None = 0,
    source: ModelSourceReading | None = None,
) -> ModelHistory:
    return ModelHistory(
        source=source if source is not None else read("history", at=LATER),
        previous_event_id="evt-1",
        previous_state="awaiting_checks",
        repairs=repairs,
    )


def record(
    repo: str = "example/factory",
    number: int = 51,
    identity_part: ModelIdentity | None = None,
    people_part: ModelPeople | None = None,
    checks_part: ModelChecks | None = None,
    readings_part: ModelReadings | None = None,
    after_merge_part: ModelAfterMerge | None = None,
    history_part: ModelHistory | None = None,
) -> ModelEvidenceRecord:
    return ModelEvidenceRecord(
        repo=repo,
        number=number,
        identity=identity_part if identity_part is not None else identity(),
        people=people_part if people_part is not None else people(),
        checks=checks_part if checks_part is not None else checks(),
        readings=readings_part
        if readings_part is not None
        else readings(rows=[reader_row()]),
        after_merge=after_merge_part if after_merge_part is not None else after_merge(),
        history=history_part if history_part is not None else history(),
    )


def merged_record(**over) -> ModelEvidenceRecord:
    """A merged change with one worker running the merge revision."""
    parts = {
        "identity_part": identity(state=ChangeState.merged, merge_revision=MERGE),
        "after_merge_part": after_merge(
            workers=[worker()], use_state=UseReading.none_yet
        ),
    }
    parts.update(over)
    return record(**parts)


def ask(evidence: ModelEvidenceRecord, request_id: str = "req-1"):
    request = ModelRsdDeliveryObserveComputeRequest(
        evidence=evidence,
        request_id=request_id,
    )
    return HandlerRsdDeliveryObserveCompute().handle(request).answer
