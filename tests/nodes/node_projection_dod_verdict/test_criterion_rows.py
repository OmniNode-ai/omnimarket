# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One stored row per acceptance criterion per verification run (OMN-28271)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from omnimarket.enums.enum_check_proof_class import EnumCheckProofClass
from omnimarket.enums.enum_dod_criterion_verdict import EnumDodCriterionVerdict
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_status import EnumDodVerifyStatus
from omnimarket.models.model_dod_verify_completed_event import (
    ModelDodVerifyCompletedEvent,
)
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    derive_falsifier_items,
)
from omnimarket.nodes.node_dod_verify.services.criterion_results import (
    resolve_criterion_results,
)
from omnimarket.nodes.node_projection_dod_verdict.handlers.handler_dod_verdict_runner import (
    DodVerdictProjectionWriter,
)
from omnimarket.nodes.node_projection_dod_verdict.handlers.handler_projection_dod_verdict import (
    HandlerProjectionDodVerdict,
)
from omnimarket.nodes.node_projection_dod_verdict.models import (
    ModelDodVerdictProjectionRequest,
    ModelDodVerdictWire,
)

pytestmark = pytest.mark.unit

SAMPLE = Path(__file__).parent / "fixtures" / "criterion_row_sample.json"
CORRELATION = UUID("d4396b48-e783-4523-98b1-5f795b5f7b51")
COMMIT = "a" * 40


def _check(
    evidence_id: str,
    status: EnumEvidenceCheckStatus,
    binds: tuple[str, ...],
    *,
    proof: EnumCheckProofClass = EnumCheckProofClass.BEHAVIOR,
    drafts: tuple[str, ...] = (),
) -> ModelEvidenceCheckResult:
    return ModelEvidenceCheckResult(
        evidence_id=evidence_id,
        description=evidence_id,
        status=status,
        proof_class=proof,
        binds_ac=binds,
        draft_binds_ac=drafts,
    )


def _verdicts(
    labels: tuple[str, ...],
    checks: list[ModelEvidenceCheckResult],
    *,
    drift_refused: bool = False,
) -> dict[str, tuple[str, str | None]]:
    return {
        r.criterion_label: (r.verdict.value, r.evidence_id)
        for r in resolve_criterion_results(labels, checks, drift_refused=drift_refused)
    }


def test_criterion_rows_producer_gives_every_criterion_a_result() -> None:
    got = _verdicts(
        ("AC1", "AC2", "AC3", "AC4", "AC5", "AC6"),
        [
            _check("dod-1", EnumEvidenceCheckStatus.VERIFIED, ("ac-1",)),
            _check("dod-2", EnumEvidenceCheckStatus.VERIFIED, ("AC2",)),
            _check("dod-3", EnumEvidenceCheckStatus.FAILED, ("AC2",)),
            _check(
                "dod-4",
                EnumEvidenceCheckStatus.VERIFIED,
                ("AC4",),
                proof=EnumCheckProofClass.SURROGATE,
            ),
            _check(
                "dod-5", EnumEvidenceCheckStatus.VERIFIED, ("AC5",), drafts=("AC5",)
            ),
            _check("dod-6", EnumEvidenceCheckStatus.SKIPPED, ("AC6",)),
        ],
    )

    assert got == {
        "AC1": ("verified", "dod-1"),
        "AC2": ("failed", "dod-3"),
        "AC3": ("unproven", None),
        "AC4": ("unproven", "dod-4"),
        "AC5": ("unproven", None),
        "AC6": ("unproven", "dod-6"),
    }


def test_criterion_rows_producer_never_verifies_a_drifted_contract() -> None:
    got = _verdicts(
        ("AC1",),
        [_check("dod-1", EnumEvidenceCheckStatus.VERIFIED, ("AC1",))],
        drift_refused=True,
    )

    assert got == {"AC1": (EnumDodCriterionVerdict.UNPROVEN.value, "dod-1")}


def test_criterion_rows_producer_without_named_criteria_gives_none() -> None:
    assert resolve_criterion_results((), [], drift_refused=False) == ()


def _payload(
    *,
    correlation_id: UUID = CORRELATION,
    completed_at: datetime = datetime(2026, 12, 24, 9, 4, tzinfo=UTC),
    criteria: tuple[str, ...] = ("AC1", "AC2"),
    dry_run: bool = False,
) -> dict[str, Any]:
    """The completed event as the producer's own model publishes it."""
    checks = [_check("dod-1", EnumEvidenceCheckStatus.VERIFIED, ("AC1",))]
    return ModelDodVerifyCompletedEvent(
        correlation_id=correlation_id,
        ticket_id="OMN-28271",
        status=EnumDodVerifyStatus.VERIFIED,
        started_at=datetime(2026, 12, 24, 9, 0, tzinfo=UTC),
        completed_at=completed_at,
        contract_commit_sha=COMMIT,
        criteria_revision="sha256:" + "b" * 64,
        total_checks=1,
        verified_count=1,
        behavior_proving_count=1,
        dry_run=dry_run,
        criterion_results=resolve_criterion_results(
            criteria, checks, drift_refused=False
        ),
    ).model_dump(mode="json")


def test_criterion_rows_fold_builds_the_recorded_sample_row() -> None:
    """The sample the later readers (the beta board) are written against."""
    event = ModelDodVerdictWire.model_validate(_payload())
    result = HandlerProjectionDodVerdict().handle(
        ModelDodVerdictProjectionRequest(event=event)
    )

    built = [row.model_dump(mode="json") for row in result.criterion_rows]

    assert result.criterion_refusal is None
    assert built == json.loads(SAMPLE.read_text(encoding="utf-8"))


class _Db:
    """Holds what the writer inserts, keyed as the table's primary key is."""

    def __init__(self) -> None:
        self.runs: dict[tuple[Any, ...], tuple[Any, ...]] = {}
        self.criteria: dict[tuple[Any, ...], dict[str, Any]] = {}

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def execute(self, query: str, *args: Any) -> list[dict[str, Any]]:
        if "dod_verify_criterion_verdicts" in query:
            written = []
            for row in json.loads(args[0]):
                key = (
                    row["ticket_id"],
                    row["correlation_id"],
                    row["completed_at"],
                    row["criterion_label"],
                )
                if key not in self.criteria:
                    self.criteria[key] = row
                    written.append({"criterion_label": row["criterion_label"]})
            return written
        self.runs[(args[0], args[1], args[2])] = args
        return [
            {
                "ticket_id": args[0],
                "correlation_id": args[1],
                "completed_at": args[2],
                "outcome": args[15],
                "outcome_refusal": args[16],
            }
        ]


def _project(db: _Db, payload: dict[str, Any]) -> dict[str, Any]:
    """One message through the runtime's entry, with the database replaced."""
    writer = DodVerdictProjectionWriter()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writer, "_db", db)
        return writer.project_request(ModelProjectionRequest(payload=payload))


def test_criterion_rows_replay_adds_no_row_and_a_later_run_keeps_the_old() -> None:
    db = _Db()

    first = _project(db, _payload())
    replay = _project(db, _payload())
    later = _payload(
        correlation_id=UUID("11111111-1111-4111-8111-111111111111"),
        completed_at=datetime(2026, 12, 24, 10, 0, tzinfo=UTC),
    )
    second = _project(db, later)

    assert first["criterion_rows_written"] == 2
    assert replay["criterion_rows_written"] == 0
    assert second["criterion_rows_written"] == 2
    assert len(db.criteria) == 4


def test_criterion_rows_replay_refuses_an_event_without_results() -> None:
    db = _Db()
    # A run that names no criterion publishes no criterion_results field.
    payload = _payload(criteria=())
    assert "criterion_results" not in payload

    report = _project(db, payload)

    assert report["criterion_rows_refusal"] == "no_criterion_results"
    assert report["criterion_rows_written"] == 0
    assert db.criteria == {}


def test_criterion_rows_replay_stores_no_row_for_a_rehearsal() -> None:
    db = _Db()

    report = _project(db, _payload(dry_run=True))

    assert report["criterion_rows_written"] == 0
    assert db.criteria == {}


class _Collector:
    """The collector seam the verifier's suites replace with a stub."""

    lookup_failure_cause = None
    lookup_failure_code = None

    def __init__(self, contract: dict[str, Any]) -> None:
        _, self.acceptance_summary = derive_falsifier_items(
            contract,
            contract["dod_evidence"],
            repo_candidates=(),
            path_exists=lambda _repo, _path: False,
            declared_runner=lambda _repo, _path: None,
        )

    def collect(self, **_kwargs: Any) -> list[ModelEvidenceCheckResult]:
        return [_check("dod-1", EnumEvidenceCheckStatus.VERIFIED, ("AC1",))]


def test_criterion_rows_from_a_verification_run_of_a_two_criterion_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contract to stored row: the criterion no item binds is there, unproven."""
    contract = {
        "requirements": [
            {
                "id": "r1",
                "acceptance": [
                    {"id": "AC1", "statement": "first"},
                    {"id": "AC2", "statement": "second"},
                ],
            }
        ],
        "dod_evidence": [{"id": "dod-1", "binds_ac": ["AC1"]}],
    }
    handler = HandlerDodVerify()
    monkeypatch.setattr(handler, "_make_collector", lambda: _Collector(contract))
    command = ModelDodVerifyStartCommand(
        correlation_id=CORRELATION,
        ticket_id="OMN-28271",
        execution_audience=EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE,
        requested_at=datetime(2026, 12, 24, 9, 0, tzinfo=UTC),
    )

    state = handler._handle_typed(command)
    published = state.model_dump(mode="json")
    result = HandlerProjectionDodVerdict().handle(
        ModelDodVerdictProjectionRequest(
            event=ModelDodVerdictWire.model_validate(published)
        )
    )

    assert [
        (r.criterion_label, r.verdict.value, r.evidence_id)
        for r in result.criterion_rows
    ] == [("AC1", "verified", "dod-1"), ("AC2", "unproven", None)]
    completed = handler.make_completed_event(state)
    assert completed.criterion_results == state.criterion_results
