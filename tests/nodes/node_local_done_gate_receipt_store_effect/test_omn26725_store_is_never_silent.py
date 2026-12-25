# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The receipt store consumer says what it did with a receipt (OMN-26725).

On the dev runtime the consumer read every local Done gate verdict, its lag read zero,
and the hosted gate still saw no receipt. A consumer with no state root answered
``stored=False`` and logged nothing, which reads the same as a verdict that carried no
receipt. It now raises when a receipt arrives with nowhere to keep it, and logs where
each receipt went.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from omnimarket.config.state_root import OnexStateRootUnconfiguredError
from omnimarket.models.model_local_done_gate_receipt import (
    ModelLocalDoneGateItemVerdict,
    ModelLocalDoneGateReceipt,
)
from omnimarket.models.model_local_done_gate_receipt_store import (
    FilesystemLocalDoneGateReceiptStore,
)
from omnimarket.nodes.node_local_done_gate_receipt_store_effect.handlers.handler_local_done_gate_receipt_store import (
    HandlerLocalDoneGateReceiptStore,
)

pytestmark = pytest.mark.unit

_RECEIPT = ModelLocalDoneGateReceipt(
    ticket_id="OMN-26725",
    contract_sha="a" * 40,
    items=(ModelLocalDoneGateItemVerdict(item_id="dod-x", verdict="VERIFIED"),),
    host="h051",
    run_id="r1",
)


def test_a_receipt_with_no_state_root_raises_instead_of_answering_not_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    monkeypatch.delenv("ONEX_STATE_ROOT", raising=False)
    with pytest.raises(OnexStateRootUnconfiguredError):
        HandlerLocalDoneGateReceiptStore().store_receipt(_RECEIPT)


def test_no_receipt_with_no_state_root_is_still_not_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    monkeypatch.delenv("ONEX_STATE_ROOT", raising=False)
    assert HandlerLocalDoneGateReceiptStore().store_receipt(None) is False


def test_a_stored_receipt_is_logged_with_its_ticket_revision_and_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = FilesystemLocalDoneGateReceiptStore(tmp_path)
    with caplog.at_level(logging.INFO):
        assert HandlerLocalDoneGateReceiptStore(store=store).store_receipt(_RECEIPT)
    line = " ".join(r.getMessage() for r in caplog.records)
    assert "OMN-26725" in line
    assert "a" * 40 in line
    assert str(tmp_path) in line
