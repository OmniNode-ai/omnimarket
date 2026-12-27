# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check runner names, for each check, the contract its words were read at (OMN-28577)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services import evidence_collector as module

pytestmark = pytest.mark.unit

MARKET = "OmniNode-ai/omnimarket"
INFRA = "OmniNode-ai/omnibase_infra"


def _run(governing: list[tuple[str, str]]) -> list[ModelEvidenceCheckResult]:
    collector = object.__new__(module.EvidenceCollector)

    def collect(
        ticket_id: str,
        contract_path: str | None,
        audience: object,
        loaded_contract: Any = None,
    ) -> list[ModelEvidenceCheckResult]:
        collector.contract_subject = loaded_contract[1]
        collector.acceptance_summary = None
        collector._criteria_pins = None
        collector._criteria_read_before = None
        collector._criteria_delegated = False
        return [
            ModelEvidenceCheckResult(
                evidence_id="dod-proof",
                description="d",
                status=EnumEvidenceCheckStatus.SKIPPED,
            )
        ]

    collector._collect_impl = collect  # the run of one contract is not under test
    return collector._run_governing_contracts(
        "OMN-1",
        module.EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE,
        [(repo, number, sha, {}) for number, (repo, sha) in enumerate(governing, 1)],
    )


def _named(results: list[ModelEvidenceCheckResult]) -> dict[str, tuple[Any, Any]]:
    return {
        r.evidence_id: (r.contract_repository, r.contract_commit_sha) for r in results
    }


def test_each_check_names_its_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "_merge_acceptance_summaries", lambda _summaries: None)
    assert _named(_run([(INFRA, "a" * 40), (MARKET, "b" * 40)])) == {
        "omnibase_infra:dod-proof": (INFRA, "a" * 40),
        "omnimarket:dod-proof": (MARKET, "b" * 40),
    }
    assert _named(_run([(MARKET, "b" * 40)])) == {"dod-proof": (MARKET, "b" * 40)}


def test_each_check_names_its_contract_or_none_when_unbound() -> None:
    assert _named(_run([(MARKET, "short")])) == {"dod-proof": (None, None)}
