# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The database writer reads the projection contract's latest-state row types from the shipped contract."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    projection_latest_row_types,
)

_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_work_ledger"
    / "contract.yaml"
)


def test_golden_the_default_contract_path_resolves_to_the_shipped_projection_contract() -> (
    None
):
    declared = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))["work_ledger"][
        "latest_row_types"
    ]
    assert projection_latest_row_types() == frozenset(declared)
    assert "CLAIM" in projection_latest_row_types()


def test_error_chain_a_contract_with_no_latest_row_types_is_refused(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "contract.yaml"
    broken.write_text("work_ledger:\n  ledger_id: ledger\n", encoding="utf-8")
    with pytest.raises((KeyError, ValueError)):
        projection_latest_row_types(broken)
