# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A hosted skip of a local_done_gate item says why no receipt cleared it (OMN-26725).

On the dev runtime the Done gate read 20 verified and 9 skipped for a ticket whose
local gate had read every item verified, and the skip said only that the local gate
"must execute this item". Nothing told a closer whether the store was unreachable,
held no receipt for the ticket, held receipts only for another contract revision, or
held a reading that was not VERIFIED. The message now names which.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import pytest

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.model_dod_verify_state import EnumEvidenceCheckStatus
from omnimarket.models.model_local_done_gate_receipt import (
    ModelLocalDoneGateItemVerdict,
    ModelLocalDoneGateReceipt,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_contract_subject import (
    ModelDodContractSubject,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
    ProtocolLocalDoneGateReceiptSource,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-26725"
SHA = "a" * 40
OTHER_SHA = "b" * 40
ITEM = "dod-local-integration-proof"
_Verdict = Literal["VERIFIED", "FAILED", "SKIPPED", "NON_PROBATIVE"]


class _Source:
    def __init__(self, receipts: list[ModelLocalDoneGateReceipt]) -> None:
        self._receipts = receipts

    def receipts_for(self, ticket_id: str) -> list[ModelLocalDoneGateReceipt]:
        return [r for r in self._receipts if r.ticket_id == ticket_id]


def _receipt(
    *, sha: str = SHA, verdict: _Verdict = "VERIFIED", host: str = "h053"
) -> ModelLocalDoneGateReceipt:
    return ModelLocalDoneGateReceipt(
        ticket_id=TICKET,
        contract_sha=sha,
        items=(ModelLocalDoneGateItemVerdict(item_id=ITEM, verdict=verdict),),
        host=host,
        run_id="r1",
    )


def _skip_message(source: ProtocolLocalDoneGateReceiptSource | None) -> str:
    raw: dict[str, Any] = {
        "ticket_id": TICKET,
        "dod_evidence": [
            {
                "id": ITEM,
                "description": "integration proof",
                "execution_scope": "local_done_gate",
                "checks": [{"check_type": "command", "check_value": "true"}],
            }
        ],
    }
    subject = ModelDodContractSubject(
        source=EnumDodContractSource.PRODUCT_REPOSITORY,
        repository="OmniNode-ai/omnimarket",
        commit_sha=SHA,
        repo_path=f"contracts/{TICKET}.yaml",
    )
    collector = EvidenceCollector(local_done_gate_receipts=source)
    results = collector._collect_impl(
        TICKET,
        None,
        EnumDodVerifyExecutionAudience.HOSTED,
        loaded_contract=(raw, subject),
    )
    (result,) = [r for r in results if r.evidence_id == ITEM]
    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    return result.message


def test_an_empty_store_says_no_receipt_is_held_for_the_ticket() -> None:
    message = _skip_message(_Source([]))
    assert "no receipt for OMN-26725" in message


def test_a_receipt_for_another_revision_names_both_revisions() -> None:
    message = _skip_message(_Source([_receipt(sha=OTHER_SHA)]))
    assert OTHER_SHA in message
    assert SHA in message
    assert "another contract revision" in message


def test_a_reading_that_is_not_verified_names_the_host_and_verdict() -> None:
    message = _skip_message(_Source([_receipt(verdict="FAILED", host="h202")]))
    assert "h202" in message
    assert "FAILED" in message


def test_no_declared_state_root_says_the_store_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    monkeypatch.delenv("ONEX_STATE_ROOT", raising=False)
    message = _skip_message(None)
    assert "ONEX_STATE_DIR" in message
    assert "ONEX_STATE_ROOT" in message
