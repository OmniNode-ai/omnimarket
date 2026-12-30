# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The authoring check refuses a local_done_gate item that carries binds_ac (OMN-28140).

The hosted dod-verify refuses such an item ("a local_done_gate item may not carry binds_ac") whatever
else the diff binds, as it did on omnimarket#8411 and omnimarket#8417. The authoring check skipped the item
before it read binds_ac, so a hosted-bound sibling hid it and every local hook passed.

Exemplar: tests/ci/test_dod_evidence_binds_hosted_omn19998.py.
"""

from __future__ import annotations

from typing import Any

import yaml

from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
)
from omnimarket.nodes.node_dod_verify.services.scoped_item_binding import (
    SCOPED_ITEM_REFUSAL,
)

_REQ = [{"id": "r", "acceptance": [{"id": "AC1", "statement": "s"}]}]
_TEST = {"check_type": "test_passes", "check_value": "uv run pytest tests/x -q"}


def _find(items: list[dict[str, Any]]) -> list[str]:
    text = yaml.safe_dump(
        {"requirements": _REQ, "dod_evidence": items}, sort_keys=False
    )
    return list(
        HandlerDodEvidenceBindsCheck()
        .handle(ModelBindsCheckRequest(head_text=text, base_text=None))
        .violations
    )


def test_a_scoped_item_carrying_binds_ac_is_refused_beside_a_hosted_bound_item() -> (
    None
):
    found = _find(
        [
            {"id": "ok", "binds_ac": ["AC1"], "checks": [_TEST]},
            {
                "id": "lab",
                "binds_ac": ["AC1"],
                "execution_scope": "local_done_gate",
                "checks": [],
            },
        ]
    )
    assert len(found) == 1
    assert found[0].startswith("lab:")
    assert SCOPED_ITEM_REFUSAL in found[0]


def test_an_unbound_scoped_item_beside_a_hosted_bound_item_stays_clean() -> None:
    assert (
        _find(
            [
                {"id": "ok", "binds_ac": ["AC1"], "checks": [_TEST]},
                {"id": "lab", "execution_scope": "local_done_gate", "checks": []},
            ]
        )
        == []
    )
