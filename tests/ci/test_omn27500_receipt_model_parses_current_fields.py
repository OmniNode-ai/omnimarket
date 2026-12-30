# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27500: a lab work receipt that carries diff, diff_truncated and code_edit_result parses.

The central test harness on the lab host read NOT WORKING because its installed copy of omnimarket
held a receipt model, ModelLabWorkUnitReceipt, with extra=forbid and without those three fields, so
every receipt the current lab work serve wrote failed with "Extra inputs are not permitted". The
model gained the fields in the merged fix named by the contract's Binds-Merged-Fix trailer; this
test fails at that fix's parent and passes at the fix. It is the hosted reading of the part of AC2
that a hosted job can run: the receipt parses. The WORKING reading itself is the local Done gate's.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
)

pytestmark = pytest.mark.unit

_RECEIPT = {
    "work_unit_id": "unit-27500",
    "target_host": "host-a",
    "host": "host-a",
    "repo": "OmniNode-ai/omnimarket",
    "commit_sha": "a" * 40,
    "status": "completed",
    "exit_code": 0,
}


def test_receipt_with_the_three_current_fields_parses() -> None:
    receipt = ModelLabWorkUnitReceipt.model_validate(
        {
            **_RECEIPT,
            "diff": "diff --git a/x b/x\n",
            "diff_truncated": False,
            "code_edit_result": None,
        }
    )
    assert receipt.diff == "diff --git a/x b/x\n"
    assert receipt.diff_truncated is False
    assert receipt.code_edit_result is None


def test_receipt_still_refuses_a_field_it_does_not_declare() -> None:
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        ModelLabWorkUnitReceipt.model_validate({**_RECEIPT, "not_a_field": 1})
