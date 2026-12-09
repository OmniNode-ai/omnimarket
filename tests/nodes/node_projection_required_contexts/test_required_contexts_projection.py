# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required-contexts projection folds the branch-protection audit event (OMN-26316)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_branch_protection_audit_effect.models import (
    ModelBranchProtectionAuditResult,
    ModelBranchProtectionRequiredContexts,
)
from omnimarket.nodes.node_projection_required_contexts.handlers.handler_projection_required_contexts import (
    HandlerProjectionRequiredContexts,
)
from omnimarket.nodes.node_projection_required_contexts.handlers.handler_required_contexts_writer import (
    ROWS_REFUSED_KEY,
    ROWS_UPSERTED_KEY,
    RequiredContextsProjectionWriter,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.branch-protection-audited.v1"
CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_projection_required_contexts/contract.yaml"
)


def audited(at: str, contexts: list[str] | None = None) -> dict[str, Any]:
    """The audit event as its producer's model dumps it."""
    result = ModelBranchProtectionAuditResult(
        exit_code=0,
        failures=0,
        total_checks=1,
        findings=(),
        noncompliant_repos=(),
        report="",
        audited_at=at,
        required_contexts=(
            ModelBranchProtectionRequiredContexts(
                repo="omnimarket",
                branch="dev",
                contexts=tuple(contexts or ["CI Summary", "Lane Identity Gate"]),
            ),
            ModelBranchProtectionRequiredContexts(
                repo="omnimarket", branch="main", contexts=("verify / verify",)
            ),
        ),
    )
    return result.model_dump(mode="json")


class StandInDatabase:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.dsn = "postgresql://stand-in"

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        key = (params[0], params[1])
        stored = self.rows.get(key)
        if stored is not None and not stored["audited_at"] < params[3]:
            return []
        self.rows[key] = {"contexts": json.loads(params[2]), "audited_at": params[3]}
        return [{"repo": key[0], "branch": key[1]}]


def _apply(writer: RequiredContextsProjectionWriter, db: Any, event: dict[str, Any]):  # type: ignore[no-untyped-def]
    return asyncio.run(writer._project_event(TOPIC, dict(event, _meta="x"), db))


def test_the_fold_makes_one_row_per_repository_and_branch() -> None:
    rows = (
        HandlerProjectionRequiredContexts()
        .handle(
            RequiredContextsProjectionWriter().build_request(
                TOPIC, audited("2026-12-09T22:30:00Z")
            )
        )
        .rows
    )
    assert [(r.repo, r.branch) for r in rows] == [
        ("omnimarket", "dev"),
        ("omnimarket", "main"),
    ]
    assert rows[0].contexts == ("CI Summary", "Lane Identity Gate")
    assert rows[0].audited_at == datetime(2026, 12, 9, 22, 30, tzinfo=UTC)


def test_the_first_audit_writes_every_row() -> None:
    db = StandInDatabase()
    out = _apply(
        RequiredContextsProjectionWriter(), db, audited("2026-12-09T22:30:00Z")
    )
    assert out[ROWS_UPSERTED_KEY] == 2
    assert out[ROWS_REFUSED_KEY] == 0


def test_an_older_audit_never_replaces_a_newer_row() -> None:
    db, writer = StandInDatabase(), RequiredContextsProjectionWriter()
    _apply(writer, db, audited("2026-12-09T23:00:00Z", ["A"]))
    out = _apply(writer, db, audited("2026-12-09T22:00:00Z", ["B"]))
    assert out[ROWS_UPSERTED_KEY] == 0
    assert out[ROWS_REFUSED_KEY] == 2
    assert db.rows[("omnimarket", "dev")]["contexts"] == ["A"]


def test_an_audit_with_no_time_is_refused() -> None:
    with pytest.raises(ValueError, match="audited_at"):
        RequiredContextsProjectionWriter().build_request(TOPIC, audited(""))


def test_the_writer_refuses_a_topic_it_does_not_consume() -> None:
    with pytest.raises(ValueError, match="does not consume topic"):
        RequiredContextsProjectionWriter().build_request("onex.evt.x.v1", {})


def test_the_writer_declares_in_process_dispatch_and_the_contract_feeds_from_the_audit() -> (
    None
):
    assert RequiredContextsProjectionWriter.onex_runtime_inprocess_dispatch is True
    contract = yaml.safe_load(CONTRACT.read_text())
    assert contract["event_bus"]["subscribe_topics"] == [TOPIC]
    assert (
        "onex.snapshot.projection.required-contexts.v1"
        in contract["event_bus"]["publish_topics"]
    )
