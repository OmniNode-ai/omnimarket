# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A hosted item that fails only for a missing product clone reads the local receipt (OMN-27222).

The runtime image holds a handful of repositories. A contract whose product
repository is not among them fails every item with "cwd cannot resolve the
contract's product clone", even when the local Done gate verified the item. A
VERIFIED receipt for the same ticket, item and contract sha clears it; no receipt
or a receipt at another sha leaves it failed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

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

TICKET = "OMN-26903"
SHA = "a" * 40
OTHER_SHA = "b" * 40
ITEM = "dod-clone-missing-item"
MARKER = "cwd cannot resolve the contract's product clone"


class _Source:
    def __init__(self, receipts: list[ModelLocalDoneGateReceipt]) -> None:
        self._receipts = receipts

    def receipts_for(self, ticket_id: str) -> list[ModelLocalDoneGateReceipt]:
        return [r for r in self._receipts if r.ticket_id == ticket_id]


def _receipt(*, sha: str = SHA) -> ModelLocalDoneGateReceipt:
    return ModelLocalDoneGateReceipt(
        ticket_id=TICKET,
        contract_sha=sha,
        items=(ModelLocalDoneGateItemVerdict(item_id=ITEM, verdict="VERIFIED"),),
        host="h053",
        run_id="c7386c17",
    )


def _run(
    source: ProtocolLocalDoneGateReceiptSource | None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Any:
    # An OMNI_HOME that holds no clone of the contract's repository.
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    raw: dict[str, Any] = {
        "ticket_id": TICKET,
        "dod_evidence": [
            {
                "id": ITEM,
                "description": "item in a repository absent from the image",
                "checks": [
                    {
                        "check_type": "command",
                        "check_value": "true",
                        "cwd": "src",
                    }
                ],
            }
        ],
    }
    subject = ModelDodContractSubject(
        source=EnumDodContractSource.PRODUCT_REPOSITORY,
        repository="OmniNode-ai/absent-product-repo",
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
    return result


def test_the_control_fails_for_the_missing_clone_without_a_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _run(_Source([]), monkeypatch, tmp_path)
    assert result.status is EnumEvidenceCheckStatus.FAILED
    assert MARKER in result.message


def test_a_receipt_at_another_sha_still_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _run(_Source([_receipt(sha=OTHER_SHA)]), monkeypatch, tmp_path)
    assert result.status is EnumEvidenceCheckStatus.FAILED
    assert MARKER in result.message


def test_a_verified_receipt_at_the_contract_sha_clears_the_item(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _run(_Source([_receipt()]), monkeypatch, tmp_path)
    assert result.status is EnumEvidenceCheckStatus.VERIFIED
    assert "c7386c17" in result.message
    assert "h053" in result.message
    assert SHA in result.message
