# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Restart recovery reads a lane's open promises from the commitment rows of the ledger (OMN-28857)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.commitment_rows import open_row, result_row
from omnimarket.models.commitment import EnumCommitmentStatus, ModelCommitmentRules
from omnimarket.nodes.node_commitment_ledger_compute.handlers.handler_commitment_ledger import (
    HandlerCommitmentLedger,
)
from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_commitment_promises import (
    COMMITMENT_LEDGER_PROTOCOL,
    COMMITMENT_SOURCE_PROTOCOL,
    HandlerCommitmentPromises,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
RULES = ModelCommitmentRules.model_validate(
    yaml.safe_load(
        (NODES / "node_commitment_ledger_compute/overlay.example.yaml").read_text()
    )
)
OPENED = datetime(2027, 1, 2, 3, 0, tzinfo=UTC)
NOW = datetime(2027, 1, 2, 5, 0, tzinfo=UTC)


def _row(
    owner: str, ask: str, nonce: str, due: str = "", requires: tuple[str, ...] = ()
) -> str:
    row = open_row(
        RULES, OPENED, "planner-1", ask, owner, "test -f done", None, requires, nonce
    )
    if due:
        row = row.replace(" | check=", f" | due={due} | check=", 1)
    return row


class _Source:
    def __init__(self, lines: tuple[str, ...]) -> None:
        self._lines = lines

    def ledger_lines(self) -> tuple[str, ...]:
        return self._lines

    def rules(self) -> ModelCommitmentRules:
        return RULES


class _Container:
    def __init__(self, services: dict[object, object]) -> None:
        self._services = services

    def get_service(self, key: object) -> object:
        return self._services[key]

    def get_service_optional(self, key: object) -> object | None:
        return self._services.get(key)


def _commitment_services(*lines: str) -> dict[object, object]:
    return {
        COMMITMENT_LEDGER_PROTOCOL: HandlerCommitmentLedger(),
        COMMITMENT_SOURCE_PROTOCOL: _Source(lines),
    }


def _reader(*lines: str) -> HandlerCommitmentPromises:
    container: Any = _Container(_commitment_services(*lines))
    return HandlerCommitmentPromises(container)


def test_a_lane_reads_its_open_promises_as_overdue_pending_and_conditional() -> None:
    promises = _reader(
        _row("builder-1", "late one", "a1", due="2027-01-02T04:30:00Z"),
        _row("builder-1", "later one", "a2", due="2027-01-02T06:00:00Z"),
        _row("builder-1", "waiting one", "a3", requires=("OMN-1",)),
        _row("other-lane", "not mine", "a4"),
    ).promises("builder-1", NOW)
    assert [(p.status, p.text, p.due, p.condition) for p in promises] == [
        ("overdue", "late one", "2027-01-02T04:30:00Z", None),
        ("pending", "later one", "2027-01-02T06:00:00Z", None),
        ("conditional", "waiting one", None, "OMN-1"),
    ]
    assert promises[0].stamp == "2027-01-02T03:00:00Z"


def test_a_promise_whose_check_passed_is_not_owed() -> None:
    row = _row("builder-1", "done one", "a1")
    cid = row.split(" | commitment=")[1].split(" | ")[0]
    passed = result_row(RULES, NOW, "checker", cid, EnumCommitmentStatus.VERIFIED, 0)
    assert _reader(row, passed).promises("builder-1", NOW) == ()


def test_a_commitment_row_that_does_not_read_is_named_and_not_dropped() -> None:
    broken = "2027-01-02T03:00:00Z | STATUS | lane=planner-1 | kind=commitment | broken"
    (promise,) = _reader(broken).promises("builder-1", NOW)
    assert promise.status == "pending"
    assert promise.text.startswith("unreadable commitment row")


def test_the_recovery_block_of_a_restarted_lane_names_its_overdue_promise() -> None:
    from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery import (
        CAPTURE_READER_PROTOCOL,
        PROMISE_READER_PROTOCOL,
        HandlerSessionRecovery,
    )
    from omnimarket.nodes.node_session_recovery_orchestrator.models import (
        ModelSessionRecoveryRequest,
    )

    class _NoCaptures:
        def captures(self, since: datetime) -> tuple[()]:
            return ()

    reader = _reader(_row("builder-1", "late one", "a1", due="2027-01-02T04:30:00Z"))
    container: Any = _Container(
        {CAPTURE_READER_PROTOCOL: _NoCaptures(), PROMISE_READER_PROTOCOL: reader}
    )
    handler = HandlerSessionRecovery(container)
    result = handler.handle(
        ModelSessionRecoveryRequest(
            ledger_text="", session_lane="builder-1", window_from=OPENED, now=NOW
        )
    )
    assert "PROMISE[overdue] due 2027-01-02T04:30:00Z: late one" in result.block
