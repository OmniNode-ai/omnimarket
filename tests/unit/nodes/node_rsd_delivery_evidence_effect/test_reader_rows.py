# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT


from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.models.rsd_delivery.model_evidence_reading import ReadingState
from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ModelSourceReads,
    ModelTimedRead,
    Rows,
    collect,
    readings,
)

pytestmark = pytest.mark.unit


def _item(
    ports: Mock,
    identifier: str,
    verdict: str,
    head: str = "a",
    pr: str = "project#17",
    via: str = "bus",
) -> ModelWorkLedgerRowRecord:
    text = f"2026-12-30T00:00:00Z | STATUS | lane=review | principal=worker | via={via} | pr={pr} | ticket=OMN-123 | head={head * 40} | {verdict}"
    return ModelWorkLedgerRowRecord(
        row_id=identifier,
        row_ts=ports.now(),
        row_type="STATUS",
        row_lane="review",
        source="bus",
        text=text,
        raw_row=text,
    )


def _reads(ports: Mock, pr: Rows, ticket: Rows) -> ModelSourceReads:
    reads = collect(ports, "example/project", 17, UUID(int=99))
    return reads.model_copy(
        update={
            "by_pr": ModelTimedRead[Rows](value=pr, at=ports.now(), error=None),
            "by_ticket": ModelTimedRead[Rows](value=ticket, at=ports.now(), error=None),
        }
    )


def test_reader_keeps_refusal_and_old_head_once(evidence_ports: Mock) -> None:
    old = _item(evidence_ports, "a", "verdict=accepted", head="b")
    refusal = _item(evidence_ports, "b", "verdict=refused")
    other = _item(evidence_ports, "c", "verdict=accepted", pr="project#170")
    result = readings(_reads(evidence_ports, (old, refusal), (refusal, other)))
    assert result.source.state == ReadingState.read
    assert [(r.head, r.verdict.value) for r in result.rows] == [
        ("b" * 40, "accepted"),
        ("a" * 40, "refused"),
    ]


@pytest.mark.parametrize(
    "cell",
    ["binding=AC1 | verdict=accepted", "ac1=accepted", "note=quoted verdict=accepted"],
)
def test_criterion_and_prose_never_grant_head(evidence_ports: Mock, cell: str) -> None:
    assert (
        readings(_reads(evidence_ports, (_item(evidence_ports, "a", cell),), ())).rows
        == ()
    )


@pytest.mark.parametrize(
    ("cell", "via"),
    [
        ("verdict=refused | verdict=accepted", "bus"),
        ("verdict=accepted | via=bus", "relay"),
        ("verdict=accepted | head=a", "bus"),
        ("verdict=unknown", "bus"),
    ],
)
def test_uncertain_row_is_unread(evidence_ports: Mock, cell: str, via: str) -> None:
    row = _item(evidence_ports, "one", cell, via=via)
    answer = readings(_reads(evidence_ports, (row,), ()))
    assert answer.source.state == ReadingState.not_read
    assert answer.proof.passed is True


@pytest.mark.parametrize("via", ["bus", "bus:hostone", "relay", "relay:hostone"])
def test_reader_attribution_survives_the_relay(evidence_ports: Mock, via: str) -> None:
    row = _item(evidence_ports, "one", "verdict=refused", via=via)
    answer = readings(_reads(evidence_ports, (row,), ()))
    assert answer.source.state == ReadingState.read
    assert [(r.lane, r.verdict.value) for r in answer.rows] == [("review", "refused")]


@pytest.mark.parametrize("via", ["bus:", "relay:", "relayed", "busy:hostone"])
def test_a_row_without_a_bus_writer_is_unread(evidence_ports: Mock, via: str) -> None:
    row = _item(evidence_ports, "one", "verdict=accepted", via=via)
    answer = readings(_reads(evidence_ports, (row,), ()))
    assert answer.source.error == "reader_identity_unread"


def test_divergent_row_ids(evidence_ports: Mock) -> None:
    a = _item(evidence_ports, "one", "verdict=accepted")
    b = _item(evidence_ports, "one", "verdict=refused")
    assert (
        readings(_reads(evidence_ports, (a,), (b,))).source.error
        == "ledger_selectors_disagree"
    )


@pytest.mark.parametrize("pr", ["project#19,project#17", "project#17 | pr=project#18"])
def test_overlapping_subject(evidence_ports: Mock, pr: str) -> None:
    veto = _item(evidence_ports, "veto", "verdict=refused", pr=pr)
    assert (
        readings(_reads(evidence_ports, (veto,), ())).source.error
        == "reader_subject_ambiguous"
    )


def test_relay_cannot_change_the_lane(evidence_ports: Mock) -> None:
    row = _item(evidence_ports, "one", "verdict=accepted", via="relay")
    changed = row.model_copy(update={"row_lane": "other"})
    assert (
        readings(_reads(evidence_ports, (changed,), ())).source.error
        == "reader_identity_unread"
    )
