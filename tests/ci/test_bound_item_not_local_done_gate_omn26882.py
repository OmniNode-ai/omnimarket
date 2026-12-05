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

import re
from pathlib import Path

from omnimarket.handlers.libyaml_loader import load_yaml_text

CONTRACTS = sorted(
    (Path(__file__).resolve().parents[2] / "contracts").glob("OMN-*.yaml")
)
SCOPE_TOKEN = "local_done_gate"
DOD_BLOCK = re.compile(r"(?ms)^dod_evidence:\s*\n(.*?)(?=^[^\s-]|\Z)")


def _scoped_bound_items(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    if SCOPE_TOKEN not in text:
        # A contract that never names the scope cannot carry a bound item scoped to it, so it
        # skips the parse: parsing every contract made this file select 36 recorded seconds
        # into every data-only merge (OMN-26270's 51 second bound).
        return []
    block = DOD_BLOCK.search(text)
    if block is None:
        return []
    # Only the dod_evidence block is parsed; the rest of a contract is never read as YAML.
    doc = load_yaml_text("dod_evidence:\n" + block.group(1)) or {}
    return [
        item["id"]
        for item in doc.get("dod_evidence") or []
        if item.get("binds_ac") and item.get("execution_scope") == SCOPE_TOKEN
    ]


def test_bound_items_use_the_default_scope() -> None:
    scoped = {p.name: ids for p in CONTRACTS if (ids := _scoped_bound_items(p))}
    assert scoped == {}


def test_the_scan_sees_contracts() -> None:
    assert len(CONTRACTS) > 50


def test_the_scan_catches_a_bound_item_scoped_to_the_local_gate(
    tmp_path: Path,
) -> None:
    bad = tmp_path / "OMN-1.yaml"
    bad.write_text(
        "dod_evidence:\n  - id: x\n    binds_ac: AC1\n    execution_scope: local_done_gate\n",
        encoding="utf-8",
    )
    ok = tmp_path / "OMN-2.yaml"
    ok.write_text("dod_evidence:\n  - id: y\n    binds_ac: AC1\n", encoding="utf-8")
    assert _scoped_bound_items(bad) == ["x"]
    assert _scoped_bound_items(ok) == []


def test_the_scan_reads_items_written_at_column_zero(tmp_path: Path) -> None:
    bad = tmp_path / "OMN-3.yaml"
    bad.write_text(
        "dod_evidence:\n- id: z\n  execution_scope: local_done_gate\n"
        "  binds_ac:\n  - AC3\nemergency_bypass:\n  enabled: false\n",
        encoding="utf-8",
    )
    assert _scoped_bound_items(bad) == ["z"]
