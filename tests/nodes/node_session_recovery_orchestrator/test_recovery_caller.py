# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the recovery block is called with: the capture reader and the declared command topic (OMN-28857)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from omnimarket.handlers.commitment_rows import open_row
from omnimarket.handlers.operator_capture_raw_rows import build_raw_rows
from omnimarket.models.commitment import ModelCommitmentRules
from omnimarket.models.operator_capture import ModelRawRowsRequest, ModelUtterance
from omnimarket.nodes.node_commitment_ledger_compute.handlers.handler_commitment_ledger import (
    HandlerCommitmentLedger,
)
from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_capture_reader import (
    HandlerLedgerCaptureReader,
)
from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_commitment_promises import (
    HandlerCommitmentPromises,
)
from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery import (
    CAPTURE_READER_PROTOCOL,
    PROMISE_READER_PROTOCOL,
    HandlerSessionRecovery,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelSessionRecoveryRequest,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
EXAMPLE = NODES / "node_commitment_ledger_compute/overlay.example.yaml"
RULES = ModelCommitmentRules.model_validate(yaml.safe_load(EXAMPLE.read_text()))
OPENED = datetime(2027, 1, 2, 3, 0, tzinfo=UTC)
NOW = datetime(2027, 1, 2, 5, 0, tzinfo=UTC)


def _capture_rows(text: str, prompt_id: str, cap: int = 2000) -> tuple[str, ...]:
    utterance = ModelUtterance.model_validate(
        {
            "capture_id": "11111111-1111-4111-8111-111111111111",
            "session_id": "s1",
            "source": "chat",
            "captured_at": OPENED,
            "text": text,
        }
    )
    return build_raw_rows(
        ModelRawRowsRequest(
            utterance=utterance, prompt_id=prompt_id, stamp=OPENED, row_cap_chars=cap
        )
    ).rows


def _promise_row() -> str:
    return open_row(
        RULES,
        OPENED,
        "planner-1",
        "send the draft",
        "builder-1",
        "test -f done",
        None,
        (),
        "a1",
    )


def test_the_capture_reader_returns_the_words_of_each_prompt() -> None:
    rows = _capture_rows("keep it a draft", "p1")
    reader = HandlerLedgerCaptureReader(ledger_lines=lambda: rows)
    (capture,) = reader.captures(OPENED)
    assert (capture.stamp, capture.prompt_id, capture.text) == (
        "2027-01-02T03:00:00Z",
        "p1",
        "keep it a draft",
    )
    assert reader.captures(NOW) == ()


def test_a_capture_with_a_missing_part_is_marked_incomplete() -> None:
    rows = _capture_rows("word " * 200, "p2", cap=400)
    assert len(rows) > 1
    (capture,) = HandlerLedgerCaptureReader(ledger_lines=lambda: rows[:1]).captures(
        OPENED
    )
    assert capture.text.startswith(f"[incomplete: 1 of {len(rows)} parts] ")


def test_the_block_names_the_promise_and_the_capture_read_by_the_two_readers() -> None:
    lines = [_promise_row(), *_capture_rows("keep it a draft", "p1")]
    services: dict[Any, Any] = {
        CAPTURE_READER_PROTOCOL: HandlerLedgerCaptureReader(ledger_lines=lambda: lines),
        PROMISE_READER_PROTOCOL: HandlerCommitmentPromises(
            ledger_lines=lambda: lines, rules=RULES, ledger=HandlerCommitmentLedger()
        ),
    }
    container: Any = SimpleNamespace(get_service=services.__getitem__)
    handler = HandlerSessionRecovery(container)
    result = handler.handle(
        ModelSessionRecoveryRequest(
            ledger_text="\n".join(lines),
            session_lane="builder-1",
            window_from=OPENED,
            now=NOW,
        )
    )
    assert "PROMISE[pending]" in result.block
    assert "send the draft" in result.block
    assert "CAPTURE[unclassified] id=p1: keep it a draft" in result.block


def test_the_command_topic_is_declared_and_nothing_subscribes() -> None:
    contract = yaml.safe_load(
        (NODES / "node_session_recovery_orchestrator/contract.yaml").read_text()
    )
    assert contract["runtime_dispatch"]["command_topic"] == (
        "onex.cmd.omnimarket.session-recovery-requested.v1"
    )
    assert contract["event_bus"]["subscribe_topics"] == []
    assert contract["runtime_profiles"] == []
