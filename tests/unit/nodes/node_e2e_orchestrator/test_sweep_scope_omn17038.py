# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bridge starts a PR sweep only for the pull requests a build names (OMN-17038).

A start command that carries no repository and no PR number makes
node_pr_lifecycle_orchestrator fill both with its defaults: every repository, every open PR, pass
after pass.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from pydantic import BaseModel

from omnimarket.models.e2e_bridge import (
    ModelE2eCiReadCompleted,
    ModelE2eCiReadRequest,
    ModelE2eEvidenceWriteRequest,
    ModelE2ePrCiReading,
    ModelE2ePrLifecycleStart,
)
from omnimarket.nodes.node_e2e_orchestrator.handlers.handler_e2e_orchestrator import (
    HandlerE2eOrchestrator,
)
from omnimarket.nodes.node_e2e_orchestrator.models import ModelE2eBuildCompleted
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_pr_lifecycle_orchestrator import (
    ModelPrLifecycleStartCommand,
)

pytestmark = pytest.mark.unit

CID = UUID("11111111-2222-3333-4444-555555555555")
BUILT_AT = datetime(2026, 12, 23, 7, 0, 0, tzinfo=UTC)
MARKET_42 = "OmniNode-ai/omnimarket#42"
MARKET_43 = "OmniNode-ai/omnimarket#43"
CORE_7 = "OmniNode-ai/omnibase_core#7"


def _build(**over: object) -> ModelE2eBuildCompleted:
    base: dict[str, object] = {"correlation_id": CID, "completed_at": BUILT_AT}
    base.update(over)
    return ModelE2eBuildCompleted.model_validate(base)


def _green_read(*pr_refs: str, **over: object) -> ModelE2eCiReadCompleted:
    base: dict[str, object] = {
        "correlation_id": CID,
        "pr_refs": pr_refs,
        "attempt": 0,
        "timeout_seconds": 1500,
        "interval_seconds": 30,
        "read_at": BUILT_AT + timedelta(seconds=40),
        "readings": tuple(
            ModelE2ePrCiReading(pr_ref=ref, overall="green") for ref in pr_refs
        ),
    }
    base.update(over)
    return ModelE2eCiReadCompleted.model_validate(base)


def _starts(out: list[BaseModel]) -> list[ModelE2ePrLifecycleStart]:
    return [m for m in out if isinstance(m, ModelE2ePrLifecycleStart)]


@pytest.mark.parametrize("dry_run", [{}, {"dry_run": True}, {"dry_run": False}])
def test_a_build_without_pull_requests_writes_evidence_and_starts_nothing(
    dry_run: dict[str, object],
) -> None:
    out = HandlerE2eOrchestrator().handle(_build(**dry_run))

    assert _starts(out) == []
    assert not [m for m in out if isinstance(m, ModelE2eCiReadRequest)]
    (write,) = [m for m in out if isinstance(m, ModelE2eEvidenceWriteRequest)]
    assert "run_manifest.json" in {f.filename for f in write.files}


def test_one_start_per_repository_names_its_pull_requests_and_runs_one_pass() -> None:
    out = HandlerE2eOrchestrator().handle(
        _green_read(MARKET_42, CORE_7, MARKET_43, MARKET_42, dry_run=False)
    )

    commands = [
        ModelPrLifecycleStartCommand.model_validate(s.model_dump(mode="json"))
        for s in _starts(out)
    ]
    assert [(c.repos, c.pr_numbers) for c in commands] == [
        ("OmniNode-ai/omnimarket", (42, 43)),
        ("OmniNode-ai/omnibase_core", (7,)),
    ]
    assert [c.loop_until_done for c in commands] == [False, False]
    assert [c.dry_run for c in commands] == [False, False]
    assert {c.correlation_id for c in commands} == {CID}
    assert len({c.run_id for c in commands}) == 2


@pytest.mark.parametrize(
    "ref",
    [
        "not-a-ref",
        "OmniNode-ai/omnimarket",
        "OmniNode-ai/omnimarket#0",
        "OmniNode-ai/omnimarket,OmniNode-ai/omnibase_core#7",
    ],
)
def test_a_reference_that_names_no_single_pull_request_starts_nothing(
    ref: str,
) -> None:
    out = HandlerE2eOrchestrator().handle(_green_read(ref, dry_run=False))

    assert _starts(out) == []


def test_a_build_event_that_does_not_say_dry_run_false_starts_a_dry_run() -> None:
    handler = HandlerE2eOrchestrator()
    (read,) = [
        m
        for m in handler.handle(_build(pr_refs=(MARKET_42,)))
        if isinstance(m, ModelE2eCiReadRequest)
    ]
    assert read.dry_run is True

    (start,) = _starts(handler.handle(_green_read(MARKET_42, dry_run=read.dry_run)))
    assert start.dry_run is True


def test_a_build_event_that_says_dry_run_false_reaches_the_read_as_false() -> None:
    out = HandlerE2eOrchestrator().handle(_build(pr_refs=(MARKET_42,), dry_run=False))

    (read,) = [m for m in out if isinstance(m, ModelE2eCiReadRequest)]
    assert read.dry_run is False
