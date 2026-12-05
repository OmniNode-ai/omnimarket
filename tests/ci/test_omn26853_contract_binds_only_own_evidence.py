# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26853: the ticket contract binds no test this change cannot make fail.

repo-evidence / dod-verify runs every bound test at the merge base and refuses an
item whose test also passes there ("the control did not fail (always-pass)").
``test_forward_workspace_roots.py`` already passes on the base, and this change does
not touch the forwarder it exercises, so no item of this contract may bind it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26853.yaml"
PRE_EXISTING_TEST = "test_forward_workspace_roots.py"


def _items() -> list[dict[str, object]]:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return list(contract["dod_evidence"])


def _checks(item: dict[str, object]) -> list[dict[str, str]]:
    checks = item.get("checks") or []
    assert isinstance(checks, list)
    return checks


def test_no_item_binds_the_test_that_already_passes_on_the_base() -> None:
    """Known bad: an item binding the base-passing forwarder test is always-pass."""
    offenders = [
        i["id"]
        for i in _items()
        if any(PRE_EXISTING_TEST in c["check_value"] for c in _checks(i))
    ]
    assert offenders == []


def test_every_test_passes_item_binds_a_file_this_change_adds() -> None:
    """Known good: each bound test file is one of this change's own new files."""
    own = {
        "test_controller_merges_omn26853.py",
        "test_omn26853_contract_binds_only_own_evidence.py",
    }
    for item in _items():
        for check in _checks(item):
            if check["check_type"] != "test_passes":
                continue
            files = {
                Path(tok).name
                for tok in check["check_value"].split()
                if tok.endswith(".py")
            }
            assert files
            assert files <= own, (item["id"], files)
