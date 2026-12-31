# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT


from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.models.rsd_delivery.model_evidence_after_merge import UseReading
from omnimarket.models.rsd_delivery.model_evidence_reading import ReadingState
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerOpenClaim,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ModelSourceReads,
    ModelTimedRead,
    collect,
    people,
    proof_answer,
    unobserved_workers,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
    ModelProofReason,
)

pytestmark = pytest.mark.unit


def _collect(ports: Mock) -> ModelSourceReads:
    return collect(ports, "example/project", 17, UUID(int=440))


def _claim(ports: Mock, lane: str, index: int, pr: str) -> ModelWorkLedgerOpenClaim:
    row = ModelWorkLedgerRowRecord(
        row_id=str(index),
        row_ts=ports.now(),
        row_type="CLAIM",
        row_lane=lane,
        text="",
        raw_row="",
        source="bus",
    )
    return ModelWorkLedgerOpenClaim(
        lane=lane,
        claim=row,
        ticket="OMN-123",
        pr=pr,
        newest_row_stamp="now",
        newest_row_kind="CLAIM",
        rows=1,
        host="lab",
        run=str(index),
        leases=(),
    )


@pytest.mark.parametrize(
    "lanes", [(), ("alpha",), ("alpha", "beta"), ("alpha", "alpha")]
)
def test_separate_open_claims_remain_ambiguous(
    evidence_ports: Mock, lanes: tuple[str, ...]
) -> None:
    reads = _collect(evidence_ports)
    values = (
        *(
            _claim(evidence_ports, lane, i, "project#17")
            for i, lane in enumerate(lanes)
        ),
        _claim(evidence_ports, "other", 99, "project#170"),
    )
    claims: ModelTimedRead[tuple[ModelWorkLedgerOpenClaim, ...]] = ModelTimedRead(
        at=evidence_ports.now(), value=values, error=None
    )
    result = people(reads.model_copy(update={"claims": claims}))
    assert result.owner_candidates == lanes
    assert result.writer_lane == ("alpha" if len(lanes) == 1 else None)
    assert result.source.state == ReadingState.read


def test_missing_claim_rows_do_not_prove_no_owner(evidence_ports: Mock) -> None:
    evidence_ports.ledger.handle.side_effect = TimeoutError()
    result = people(_collect(evidence_ports))
    assert result.source.state == ReadingState.not_read
    assert result.writer_lane is None


def test_timeout_is_not_negative_proof(evidence_ports: Mock) -> None:
    evidence_ports.proof.read.side_effect = TimeoutError()
    answer = proof_answer(_collect(evidence_ports))
    assert answer.head == "a" * 40
    assert answer.passed is None
    assert answer.source.error == "TimeoutError"


def test_gate_verdict_pins_first_head_and_exports_only_codes(
    evidence_ports: Mock,
) -> None:
    evidence_ports.proof.read.return_value = ModelProofObservation(
        answer="DRAFT",
        ledger_checked=True,
        reasons=(ModelProofReason(code="stale_head"),),
        proof="private text",
        exempt="",
    )
    answer = proof_answer(_collect(evidence_ports))
    assert answer.head == "a" * 40
    assert answer.passed is False
    assert answer.reasons == ("stale_head",)
    assert "private text" not in answer.model_dump_json()


def test_proven_does_not_imply_adoption(evidence_ports: Mock) -> None:
    answer = proof_answer(_collect(evidence_ports))
    assert answer.passed is True
    assert unobserved_workers().use_state == UseReading.not_read
    assert not unobserved_workers().workers
