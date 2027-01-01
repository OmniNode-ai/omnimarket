# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed window and the file apply identical notice rules."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_landing_proof_gate_compute.adapters.policy import load_policy
from omnimarket.nodes.node_landing_proof_gate_compute.adapters.readers import (
    LedgerFileReader,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_ledger_notice_fold import (
    LedgerRowsReader,
)

pytestmark = pytest.mark.unit
_AT = datetime(2026, 12, 31, 10, tzinfo=UTC)


def _row(kind: str, body: str) -> ModelWorkLedgerRowRecord:
    raw = f"2026-12-31T09:00:00Z | {kind} | lane=reader | {body}"
    return ModelWorkLedgerRowRecord(
        row_id=kind,
        row_type=kind,
        row_ts=_AT.replace(hour=9),
        row_lane="reader",
        text=raw.splitlines()[0],
        raw_row=raw,
        source="bus",
    )


def test_pr_only_query_would_leave_hold_open(tmp_path: Path) -> None:
    hold = _row("HOLD", "id=fact | pr=org/repo#17")
    release = _row("RELEASE", "re=fact")
    policy = load_policy()
    wrong = LedgerRowsReader(policy, (hold,), lambda: _AT).open_notices("repo", 17)
    assert wrong
    assert wrong[0].row_id == "fact"
    rows = (hold, release)
    ledger = tmp_path / "legacy.md"
    ledger.write_text("\n".join(row.raw_row for row in rows))
    old = LedgerFileReader(policy, str(ledger), lambda: _AT)
    assert (
        old.open_notices("repo", 17)
        == LedgerRowsReader(policy, rows, lambda: _AT).open_notices("repo", 17)
        == ()
    )
    other = _row("RELEASE", "re=fact | pr=repo#18")
    assert (
        LedgerRowsReader(policy, (hold, other), lambda: _AT).open_notices("repo", 17)
        == wrong
    )


def test_typed_window_keeps_continuation_and_distinguishes_unread() -> None:
    policy = load_policy()
    message = _row("MSG", "do not land\nrepo#17")
    got = LedgerRowsReader(policy, (message,), lambda: _AT).open_notices("repo", 17)
    assert got
    assert got[0].rtype == "MSG"
    invalid = message.model_copy(update={"row_type": "RELEASE"})
    assert (
        LedgerRowsReader(policy, (invalid,), lambda: _AT).open_notices("repo", 17)
        is None
    )
    assert LedgerRowsReader(policy, None, lambda: _AT).open_notices("repo", 17) is None
    assert LedgerRowsReader(policy, (), lambda: _AT).open_notices("repo", 17) == ()
