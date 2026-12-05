# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dod_evidence item that binds an acceptance criterion runs in the hosted check (OMN-26882).

repo-evidence / dod-verify runs every bound item at the PR head and again at the merge
base, where the item must fail. It never runs an item scoped ``local_done_gate``, so a
bound item with that scope is refused with "the control could not run". An item scoped
``local_done_gate`` therefore stays unbound.

Exemplar: contracts/OMN-26594.yaml (dod-omn26594-integration-proof is unbound).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

CONTRACTS = sorted(
    (Path(__file__).resolve().parents[2] / "contracts").glob("OMN-*.yaml")
)


@pytest.mark.parametrize("path", CONTRACTS, ids=lambda p: p.name)
def test_bound_items_use_the_default_scope(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    scoped = [
        item["id"]
        for item in doc.get("dod_evidence") or []
        if item.get("binds_ac") and item.get("execution_scope") == "local_done_gate"
    ]
    assert scoped == []


def test_the_scan_sees_contracts() -> None:
    assert len(CONTRACTS) > 50
