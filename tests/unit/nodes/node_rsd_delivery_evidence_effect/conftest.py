# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Build deterministic source ports for one pull request."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from omnimarket.models.model_github_gateway_io import (
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelCommitStatusesResult,
    ModelMergedPrResult,
    ModelOpenPrFact,
    ModelOpenPrFactsResult,
)
from omnimarket.models.model_required_contexts_row import ModelRequiredContextsRow
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketResult,
)
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_required_contexts_read_compute.handlers.handler_required_contexts_read import (
    HandlerRequiredContextsRead,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
)

_NOW = datetime(2026, 12, 30, tzinfo=UTC)
_REPO = "example/project"


def _rows(request: ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult:
    assert request.until == _NOW
    assert request.since == _NOW - timedelta(hours=5)
    return ModelWorkLedgerQueryResult(
        query=request.query,
        correlation_id=request.correlation_id,
        window_since=request.since,
        window_until=request.until,
    )


def _ports(title: str) -> Mock:
    ports = Mock()
    ports.required_source.read_rows.return_value = (
        ModelRequiredContextsRow(
            repo=_REPO, branch="dev", contexts=("unit",), audited_at=_NOW
        ),
    )
    ports.required_contexts = HandlerRequiredContextsRead(ports.required_source)
    ports.pr_state_policy = ModelPrStateReadPolicy(
        projection_topic="fixture",
        max_row_age_seconds=300,
        wait_poll_seconds=1,
        terminal_verdicts=("GREEN",),
        terminal_states=(),
    )
    ports.now.return_value = _NOW
    ports.ledger_window = timedelta(hours=5)
    ports.max_pages = 2
    ports.required_names_max_age = timedelta(hours=1)
    ports.ledger.handle.side_effect = _rows
    ports.project.side_effect = TimeoutError("unavailable")
    start = ModelMergedPrResult(
        repo=_REPO,
        pr_number=17,
        state="OPEN",
        merged=False,
        head_sha="a" * 40,
        head_ref="feature",
        base_ref="dev",
    )
    fact = ModelOpenPrFact(
        number=17,
        head_sha=start.head_sha,
        head_ref=start.head_ref,
        base_ref=start.base_ref,
        title=title,
        draft=False,
    )
    ports.gateway.read.side_effect = [
        start,
        ModelOpenPrFactsResult(repo=_REPO, truncated=False, prs=[fact]),
        ModelCommitCheckRunsResult(
            repo=_REPO,
            head_sha=start.head_sha,
            truncated=False,
            check_runs=[
                ModelCheckRun(
                    id=1,
                    name="unit",
                    status="completed",
                    conclusion="success",
                    started_at=_NOW.isoformat(),
                )
            ],
        ),
        ModelCommitStatusesResult(
            repo=_REPO, head_sha=start.head_sha, truncated=False, statuses=[]
        ),
        start.model_copy(update={"head_sha": "b" * 40}),
    ]
    ports.standing_orders.all_orders.return_value = ()
    ports.proof.read.return_value = ModelProofObservation(
        answer="PROVEN", reasons=(), proof="head", exempt="", ledger_checked=True
    )
    ports.tracker.handle.return_value = ModelCreateTicketResult(
        status="read",
        operation=EnumTicketOperation.READ,
        ticket_id="OMN-123",
        ticket_status="Started",
    )
    return ports


@pytest.fixture
def evidence_ports() -> Mock:
    return _ports("OMN-123")
