# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A diff's dod_evidence must bind a criterion that runs hosted (OMN-19998).

repo-evidence / dod-verify refuses a pull request whose added items bind nothing that runs
hosted ("zero bound checks"). An item scoped ``local_done_gate`` never runs hosted, and an
unbound all-``command`` item is a deploy probe, so a diff of only those is refused at
authoring time. The per-item exemptions stay.

Exemplar: tests/ci/test_check_dod_evidence_binds_omn20032.py.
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

_HINT = "cite a ticket whose criterion this change proves"
_REQ = [
    {
        "id": "r",
        "acceptance": [
            {"id": "AC1", "statement": "s1"},
            {"id": "AC2", "statement": "s2"},
        ],
    }
]
_TEST = {"check_type": "test_passes", "check_value": "uv run pytest x -q"}


def _find(
    items: list[dict[str, Any]], base: list[dict[str, Any]] | None = None
) -> list[str]:
    def text(i: list[dict[str, Any]]) -> str:
        return yaml.safe_dump(
            {"requirements": _REQ, "dod_evidence": i}, sort_keys=False
        )

    result = HandlerDodEvidenceBindsCheck().handle(
        ModelBindsCheckRequest(
            head_text=text(items), base_text=None if base is None else text(base)
        )
    )
    return list(result.violations)


def test_unbound_command_item_and_unbound_local_gate_item_are_refused() -> None:
    found = _find(
        [
            {
                "id": "cmd",
                "checks": [{"check_type": "command", "check_value": "echo hi"}],
            },
            {"id": "lab", "execution_scope": "local_done_gate", "checks": []},
        ]
    )
    assert len(found) == 1
    for token in ("cmd", "lab", "AC1", "AC2", _HINT):
        assert token in found[0]


def test_bound_local_done_gate_item_is_refused() -> None:
    found = _find(
        [
            {
                "id": "lab-bound",
                "binds_ac": ["AC1"],
                "execution_scope": "local_done_gate",
                "checks": [],
            }
        ]
    )
    assert len(found) == 1
    for token in ("lab-bound", "AC1", _HINT):
        assert token in found[0]


def test_one_bound_test_item_stays_clean_beside_the_exempt_ones() -> None:
    assert (
        _find(
            [
                {"id": "ok", "binds_ac": ["AC1"], "checks": [_TEST]},
                {"id": "gate", "execution_scope": "local_done_gate", "checks": []},
                {
                    "id": "probe",
                    "checks": [{"check_type": "command", "check_value": "x"}],
                },
            ]
        )
        == []
    )


def test_unchanged_items_are_not_judged() -> None:
    items = [{"id": "gate", "execution_scope": "local_done_gate", "checks": []}]
    assert _find(items, base=items) == []
