# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Promise intake: the writer node's handler puts the commitment row on the ledger, once per request id (OMN-28857)."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
import yaml

from omnimarket.models.commitment import ModelCommitmentRules
from omnimarket.nodes.node_commitment_ledger_compute.handlers.handler_commitment_ledger import (
    HandlerCommitmentLedger,
)
from omnimarket.nodes.node_commitment_writer_effect.handlers.handler_commitment_append import (
    HandlerCommitmentAppend,
)
from omnimarket.nodes.node_commitment_writer_effect.models import (
    ModelCommitmentAppendRequest,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
RULES = ModelCommitmentRules.model_validate(
    yaml.safe_load(
        (NODES / "node_commitment_ledger_compute/overlay.example.yaml").read_text()
    )
)
REQUEST_ID = UUID("11111111-1111-4111-8111-111111111111")


def _handler(ledger: InMemoryLedger) -> HandlerCommitmentAppend:
    return HandlerCommitmentAppend(ledger=HandlerCommitmentLedger(), appender=ledger)


def _request(**changes: object) -> ModelCommitmentAppendRequest:
    fields: dict[str, object] = {
        "request_id": REQUEST_ID,
        "rules": RULES,
        "lane": "planner-1",
        "ask": "Draft by half past four",
        "owner": "builder-1",
        "check": "test -f done",
        **changes,
    }
    return ModelCommitmentAppendRequest.model_validate(fields)


def test_one_row_with_its_due_time_is_appended_and_returned() -> None:
    ledger = InMemoryLedger()
    result = _handler(ledger).handle(_request(due="2027-01-02T04:30:00Z"))
    (line,) = ledger.lines
    assert result.status == "accepted"
    assert result.row == line
    assert " | kind=commitment | " in line
    assert " | due=2027-01-02T04:30:00Z | " in line
    assert line.endswith(f" | req={REQUEST_ID}")


def test_the_same_request_id_appends_no_second_row() -> None:
    ledger = InMemoryLedger()
    handler = _handler(ledger)
    handler.handle(_request())
    again = handler.handle(_request())
    assert again.status == "duplicate"
    assert again.row is None
    assert len(ledger.lines) == 1


def test_a_row_the_ledger_did_not_take_is_not_reported_as_written() -> None:
    ledger = InMemoryLedger()
    ledger.append_status = "refused"
    result = _handler(ledger).handle(_request())
    assert result.status == "not_appended"
    assert result.row is None
    assert "refused" in result.message


@pytest.mark.parametrize("changes", [{"check": " "}, {"due": "half past four"}])
def test_a_refused_ask_appends_nothing(changes: dict[str, str]) -> None:
    ledger = InMemoryLedger()
    result = _handler(ledger).handle(_request(**changes))
    assert result.status == "refused"
    assert result.refusals
    assert ledger.lines == []
