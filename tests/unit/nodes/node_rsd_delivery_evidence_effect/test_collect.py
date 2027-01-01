# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Capture changed heads and refused reads without a hidden retry."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, PropertyMock
from uuid import UUID

import pytest

from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    collect,
)

pytestmark = pytest.mark.unit
_NOW = datetime(2026, 12, 30, tzinfo=UTC)
_REPO = "example/project"


def test_unchanged_sources_are_not_requeried_on_move_or_timeout(
    evidence_ports: Mock,
) -> None:
    ports = evidence_ports
    answer = collect(ports, _REPO, 17, UUID(int=21))
    assert answer.before.value is not None
    assert answer.after.value is not None
    assert answer.before.value.head_sha == "a" * 40
    assert answer.after.value.head_sha == "b" * 40
    assert answer.projection.error == "TimeoutError"
    assert answer.by_pr.value == ()
    assert answer.by_ticket.value == ()
    assert answer.ticket.error is None
    assert answer.proof.value is not None
    assert ports.gateway.read.call_count == 5
    assert ports.ledger.handle.call_count == 2
    ports.project.assert_called_once_with(_REPO, 17)
    ports.tracker.handle.assert_called_once()
    ports.proof.read.assert_called_once_with(_REPO, 17, "dev", "a" * 40)
    ports.red_facts.handle.assert_not_called()
    reads = [call for call in ports.mock_calls if call[0] != "now"]
    assert reads[0][0] == reads[-1][0] == "gateway.read"


def test_no_guess_or_unbounded_ledger_read_on_ambiguous_title(
    evidence_ports: Mock,
) -> None:
    ports = evidence_ports
    gateway = ports.gateway.read
    calls = list(gateway.side_effect)
    fact = calls[1].prs[0].model_copy(update={"title": "OMN-123 and OMN-124"})
    calls[1] = calls[1].model_copy(update={"prs": [fact]})
    gateway.side_effect = calls
    answer = collect(ports, _REPO, 17, UUID(int=22))
    assert answer.ticket_id.error == "ticket_not_unique"
    assert answer.ticket.error == "dependency_unread"
    assert answer.by_ticket.value is None
    assert answer.claims.value is None
    assert answer.claims.error == "dependency_unread"
    ports.tracker.handle.assert_not_called()
    ports.ledger.handle.assert_called_once()
    assert ports.ledger.handle.call_args.args[0].pr == "project#17"


def test_no_window_means_no_unbounded_read_and_still_rechecks_head(
    evidence_ports: Mock,
) -> None:
    ports = evidence_ports
    ports.ledger_window = None
    reads = collect(ports, _REPO, 17, UUID(int=23))
    ports.ledger.handle.assert_not_called()
    assert reads.by_pr.error is not None
    assert reads.by_ticket.error is not None
    assert reads.claims.error == "dependency_unread"
    assert reads.after.value is not None
    assert reads.after.value.head_sha == "b" * 40


def test_both_ledger_queries_pin_one_config_snapshot(evidence_ports: Mock) -> None:
    ports = evidence_ports
    window = PropertyMock(side_effect=[timedelta(hours=5), timedelta(hours=1)])
    pages = PropertyMock(side_effect=[2, 1])
    type(ports).ledger_window = window
    type(ports).max_pages = pages
    result = collect(ports, _REPO, 17, UUID(int=24))
    assert result.by_pr.value == result.by_ticket.value == ()
    window.assert_called_once()
    pages.assert_called_once()


def test_missing_policy_does_not_skip_closing_head(evidence_ports: Mock) -> None:
    ports = evidence_ports
    policy = PropertyMock(side_effect=TimeoutError("policy unavailable"))
    type(ports).max_pages = policy
    result = collect(ports, _REPO, 17, UUID(int=25))
    assert result.by_pr.error == result.by_ticket.error == "TimeoutError"
    ports.ledger.handle.assert_not_called()
    assert result.after.value is not None
    policy.assert_called_once()
