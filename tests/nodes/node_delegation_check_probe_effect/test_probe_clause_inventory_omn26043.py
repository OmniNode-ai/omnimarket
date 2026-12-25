# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No delegation probe clause is weakened (OMN-26043 AC6).

The gateway-graded probes C11, C12, C15, C16, C28 and C29 and the gateway legs of C13, C14 and C17 grade through the clauses
below. The inventory is read from the source, so dropping or renaming a clause fails here. The only facts the ticket
retires (omnibase_compat in the runtime identity, port 8090, the folded stability runtime container and the pre-move routing
tiers module) are not clauses of this source; the scan in test_probe_stale_facts_gone_omn26043.py holds that state.
"""

from __future__ import annotations

import ast
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_delegation_check_probe_effect/handlers/gateway_checks.py"
)
BUILDERS = {"_clause", "_identity_clause", "_agreement_clause"}
HELPERS = {"_chain_clauses", "_rules_clause", "_dying_clauses"}

RETAINED: dict[str, list[str]] = {
    "_c11": ["positive_control", "name"],
    "_c12": [
        "catalogue_served",
        "catalogue_unique_and_backs_delegation",
        "no_house_entry",
    ],
    "_c15": [
        "submitted",
        "receipt_names_route_provider_model",
        "helper:_chain_clauses",
    ],
    "_c16": [
        "receipt_identity_present",
        "status_agrees_with_receipt",
        "helper:_rules_clause",
        "helper:_chain_clauses",
        "helper:_dying_clauses",
    ],
    "_c28": ["helper:_chain_clauses", "helper:_dying_clauses"],
    "_c29": [
        "receipt_names_provider_and_model",
        "no_house_credential_in_receipt",
        "house_key_never_stands_in",
    ],
    "_c13_leg": ["gateway_receipt_names_route_provider_model", "helper:_chain_clauses"],
    "_c14_leg": [
        "gateway_status_agrees_with_receipt",
        "helper:_chain_clauses",
        "helper:_dying_clauses",
    ],
    "_c17_leg": ["gateway_surface_answers", "gateway_refusals_typed"],
}


def _inventory(source: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for fn in ast.parse(source).body:
        if not isinstance(fn, ast.FunctionDef) or fn.name not in RETAINED:
            continue
        names: list[str] = []
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id in BUILDERS and isinstance(node.args[0], ast.Constant):
                names.append(str(node.args[0].value))
            elif node.func.id in BUILDERS:
                names.append("name")
            elif node.func.id in HELPERS:
                names.append(f"helper:{node.func.id}")
        out[fn.name] = names
    return out


def test_every_retained_clause_is_still_asserted() -> None:
    got = _inventory(SOURCE.read_text(encoding="utf-8"))
    for builder, expected in RETAINED.items():
        assert builder in got, builder
        missing = [c for c in expected if c not in got[builder]]
        assert missing == [], (builder, missing)


def test_inventory_fires_when_a_clause_is_removed() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    weakened = text.replace('"house_key_never_stands_in"', '"renamed"', 1)
    assert weakened != text
    got = _inventory(weakened)
    assert "house_key_never_stands_in" not in got["_c29"]
