# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-27096: the hook-ledger pull request binds evidence of its own.

repo-evidence / dod-verify ran the all-tenants test file at the merge base and read
"zero bound checks": the two items that name that file carried no live criterion
(one bound AC1742797, which a superseding item retires; the other bound nothing).
The contract of the ticket the pull request is titled with must hold an item that
binds a criterion it declares, names the all-tenants test file, and is not retired.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_CONTRACT = _ROOT / "contracts" / "OMN-27096.yaml"
_ALL_TENANTS_TEST = "tests/unit/nodes/node_projection_hook_ledger/test_hook_ledger_all_tenants_omn17427.py"


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(_CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def _declared_labels(contract: dict[str, Any]) -> set[str]:
    return {
        a["id"] for req in contract["requirements"] for a in req.get("acceptance", [])
    }


def test_an_item_binds_a_declared_criterion_to_the_all_tenants_test() -> None:
    contract = _contract()
    declared = _declared_labels(contract)
    retired = {
        s["label"]
        for item in contract["dod_evidence"]
        for s in item.get("supersedes_ac_binding", [])
    }
    bound = [
        item
        for item in contract["dod_evidence"]
        if set(item.get("binds_ac", [])) & (declared - retired)
        and any(_ALL_TENANTS_TEST in c["check_value"] for c in item["checks"])
    ]
    assert bound, "no live-bound item names the all-tenants test file"


def test_the_all_tenants_test_file_exists() -> None:
    assert (_ROOT / _ALL_TENANTS_TEST).is_file()
