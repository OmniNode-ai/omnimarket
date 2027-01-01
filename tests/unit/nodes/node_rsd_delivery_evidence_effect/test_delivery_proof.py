# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The actual landing gate with two typed gateway replies and a ledger window."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from omnimarket.models.model_github_gateway_io import ModelPrTextResult
from omnimarket.models.model_pr_changed_paths import ModelPrChangedPathsResult
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_delivery_proof import (
    DeliveryProof,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    EvidenceUnavailableError,
)

pytestmark = pytest.mark.unit
_NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
_REPO = "OmniNode-ai/project"
_HEAD = "a" * 40
_SUBJECT = (_REPO, 17, "dev", _HEAD)


def _notice(kind: str, cells: str) -> ModelWorkLedgerRowRecord:
    raw = f"2026-12-31T12:00:00Z | {kind} | lane=reader | {cells}"
    return ModelWorkLedgerRowRecord(
        row_id=kind,
        row_type=kind,
        row_ts=_NOW,
        row_lane="reader",
        text=raw,
        raw_row=raw,
        source="bus",
    )


def _reader(
    rows: tuple[ModelWorkLedgerRowRecord, ...] = (),
    lab: str = _HEAD,
    patches: Mock | None = None,
) -> DeliveryProof:
    gateway = Mock()
    gateway.read.side_effect = [
        ModelPrTextResult(
            repo=_REPO,
            pr_number=17,
            base_ref="dev",
            head_sha=_HEAD,
            head_ref="work",
            head_repo=_REPO,
            is_cross_repository=False,
            author="writer",
            title="Example",
            body=f"Lab: head={lab} exit 0" if lab else "",
            body_truncated=False,
            state="OPEN",
            is_draft=False,
            merged=False,
            total_count=0,
            truncated=False,
        ),
        ModelPrChangedPathsResult(
            repo=_REPO,
            pr_number=17,
            base_ref="dev",
            head_sha=_HEAD,
            base_sha="b" * 40,
            total_count=1,
            paths=("src/main.py",),
        ),
    ]

    def query(request: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
        assert request.pr is None
        assert request.ticket is None
        assert "RELEASE" in request.kinds
        return ModelWorkLedgerQueryResult(
            query=request.query,
            correlation_id=request.correlation_id,
            window_since=request.since,
            window_until=request.until,
            rows=rows,
            matched=len(rows),
        )

    ledger = Mock()
    ledger.handle.side_effect = query
    return DeliveryProof(gateway, ledger, lambda: _NOW, 2, patches)


def test_real_gate_honors_short_pr_and_unscoped_release() -> None:
    hold = _notice("HOLD", "id=locked | pr=project#17")
    release = _notice("RELEASE", "re=locked")
    blocked = _reader((hold,)).read(*_SUBJECT)
    assert blocked.answer == "DRAFT"
    assert blocked.reasons[0].code == "do_not_land"
    cleared = _reader((hold, release)).read(*_SUBJECT)
    assert cleared.answer == "PROVEN"
    assert cleared.ledger_checked
    assert cleared.proof == "head"


def test_no_lab_line_distinct_from_no_ledger() -> None:
    assert _reader(lab="").read(*_SUBJECT).answer == "DRAFT"
    with pytest.raises(EvidenceUnavailableError, match="proof_ledger_unchecked"):
        DeliveryProof(Mock(), None, lambda: _NOW, 2).read(*_SUBJECT)


def test_unknown_second_patch_id_is_not_a_mismatch() -> None:
    patches = Mock()
    patches.patch_id.side_effect = ["same", None]
    with pytest.raises(EvidenceUnavailableError, match="proof_patch_id_unread"):
        _reader(lab="c" * 40, patches=patches).read(*_SUBJECT)
    patches.patch_id.side_effect = ["same", "same"]
    assert _reader(lab="c" * 40, patches=patches).read(*_SUBJECT).proof == "patch_id"


@pytest.mark.parametrize(
    "unfinished",
    [
        {"completeness": SimpleNamespace(status="pending")},
        {"truncated": True},
        {"next_cursor": "more", "matched": 1},
    ],
    ids=["pending", "truncated", "cut"],
)
def test_the_proof_part_does_not_answer_over_an_unfinished_window(
    unfinished: dict[str, object],
) -> None:
    proof = _reader()
    complete = proof.ledger.handle.side_effect

    def partial_page(
        request: ModelWorkLedgerQueryRequest,
    ) -> ModelWorkLedgerQueryResult:
        return complete(request).model_copy(update=unfinished)

    proof.ledger.handle.side_effect = partial_page
    with pytest.raises(EvidenceUnavailableError, match=r"^ledger_"):
        proof.read(*_SUBJECT)
