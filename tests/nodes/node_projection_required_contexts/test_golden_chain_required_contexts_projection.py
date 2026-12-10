# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden and error chains of the required-contexts projection (OMN-26316): the audit event in, rows and applied event out."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_projection_required_contexts.handlers.handler_required_contexts_writer import (
    HandlerProjectionRequiredContexts,
    RequiredContextsProjectionWriter,
)
from omnimarket.nodes.node_projection_required_contexts.models import (
    ModelRequiredContextsProjectionApplied,
)

from .test_required_contexts_projection import TOPIC, StandInDatabase, audited

pytestmark = pytest.mark.unit


def _apply(
    writer: RequiredContextsProjectionWriter, db: Any, data: dict[str, Any]
) -> dict[str, Any]:
    return asyncio.run(writer._project_event(TOPIC, data, db))


def test_golden_chain_audit_in_rows_and_applied_event_out() -> None:
    writer, db = RequiredContextsProjectionWriter(), StandInDatabase()
    applied = writer.applied(_apply(writer, db, audited("2026-12-09T22:30:00Z")))
    assert applied == ModelRequiredContextsProjectionApplied(
        audited_at=datetime(2026, 12, 9, 22, 30, tzinfo=UTC),
        rows_upserted=2,
        rows_refused=0,
    )
    assert set(db.rows) == {("omnimarket", "dev"), ("omnimarket", "main")}


def test_error_chain_an_older_audit_is_applied_as_refused_not_as_an_error() -> None:
    writer, db = RequiredContextsProjectionWriter(), StandInDatabase()
    _apply(writer, db, audited("2026-12-09T23:00:00Z"))
    applied = writer.applied(_apply(writer, db, audited("2026-12-09T22:00:00Z")))
    assert (applied.rows_upserted, applied.rows_refused) == (0, 2)


def test_error_chain_an_audit_with_no_timezone_is_malformed() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        RequiredContextsProjectionWriter().build_request(
            TOPIC, audited("2026-12-09T22:30:00")
        )


def test_trap_the_pure_fold_alone_writes_no_rows() -> None:
    db = StandInDatabase()
    HandlerProjectionRequiredContexts().handle(
        RequiredContextsProjectionWriter().build_request(
            TOPIC, audited("2026-12-09T22:30:00Z")
        )
    )
    assert db.rows == {}


def test_the_contract_publishes_the_applied_event_the_golden_chain_returns() -> None:
    contract_path = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_projection_required_contexts/contract.yaml"
    )
    contract = yaml.safe_load(contract_path.read_text())
    applied_topic = "onex.evt.omnimarket.projection-required-contexts-applied.v1"
    assert applied_topic in contract["event_bus"]["publish_topics"]
    assert contract["terminal_event"] == applied_topic
