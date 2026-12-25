# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26878 -- the contract lookup also consults the registry's sibling clone.

A product clone sits beside the registry root, not under it, so a search
of the registry's children never saw ``contracts/<TICKET>.yaml`` on its default
branch and the done gate printed CONTRACT_MISSING for a contract that exists.
The world is the one the repo-first lookup suite uses (real git clones, a PR
watcher state, ``gh`` that fails on any call).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.nodes.node_dod_verify.handlers.dod_evidence_local_source import (
    DodEvidenceLocalSource,
    canonical_clone,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from tests.unit.nodes.node_dod_verify.omn_20886_repo_world import World, contract

pytestmark = pytest.mark.unit

_AUDIENCE = EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE
_TICKET = "OMN-90878"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_registry_with_sibling_clone_returns_the_sibling_repository(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.clone("omnimarket")
    world.sibling("omnisibling")
    world.merge(
        "omnisibling",
        21,
        f"feat({_TICKET}): contract",
        {f"contracts/{_TICKET}.yaml": contract(_TICKET, "dod-sibling", ["AC1"])},
    )
    world.install(monkeypatch)

    assert DodEvidenceLocalSource().contract_repositories(_TICKET) == [
        "OmniNode-ai/omnisibling"
    ]
    clone = canonical_clone("OmniNode-ai/omnisibling")
    assert clone == world.registry.parent / "omnisibling"

    collector = EvidenceCollector()
    results = collector.collect(_TICKET, execution_audience=_AUDIENCE)
    assert [r.evidence_id for r in results] == ["dod-sibling"]
    subject = collector.contract_subject
    assert subject is not None
    assert subject.source is EnumDodContractSource.PRODUCT_REPOSITORY
    assert subject.repository == "OmniNode-ai/omnisibling"


def test_registry_without_the_sibling_keeps_todays_list_and_contract_missing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.merge("omnimarket", 22, f"feat({_TICKET}): no contract", {"x.py": "x\n"})
    world.occ({})
    world.install(monkeypatch)

    assert DodEvidenceLocalSource().contract_repositories(_TICKET) == []
    assert canonical_clone("OmniNode-ai/omnisibling") is None

    results = EvidenceCollector().collect(_TICKET, execution_audience=_AUDIENCE)
    assert [r.evidence_id for r in results] == ["contract"]
    assert "CONTRACT_MISSING" in (results[0].message or "")
