# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count the bound checks a change adds to or changes in a ticket contract."""

from __future__ import annotations

import yaml

from ..models.model_contract_bound_checks import (
    ModelContractBoundChecksInput,
    ModelContractBoundChecksRequest,
    ModelContractBoundChecksResult,
)


class NodeCompute:
    """Base class of the generated node."""


class ContractBoundChecks(NodeCompute):
    """Handler of the ContractBoundChecks node."""

    def handle(
        self, request: ModelContractBoundChecksInput
    ) -> ModelContractBoundChecksResult:
        return decide(
            ModelContractBoundChecksRequest(
                before=_evidence_items(request.before_text),
                after=_evidence_items(request.after_text),
            )
        )


def _evidence_items(text: str) -> list[dict[str, object]]:
    """The ``dod_evidence`` items of a contract text; none when there is no file."""
    if not text.strip():
        return []
    loaded = yaml.safe_load(text)
    if not isinstance(loaded, dict):
        raise ValueError("contract text is not a mapping")
    items = loaded.get("dod_evidence") or []
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError("dod_evidence is not a list of mappings")
    return items


def _item_counts(item: dict[str, object]) -> bool:
    binds_ac = item.get("binds_ac")
    if not isinstance(binds_ac, list) or len(binds_ac) == 0:
        return False
    execution_scope = item.get("execution_scope")
    if execution_scope == "local_done_gate":
        return False
    return True


def _new_checks(earlier: list[dict[str, object]], now: list[dict[str, object]]) -> int:
    earlier_pairs: set[tuple[object, object]] = {
        (check["check_type"], check["check_value"]) for check in earlier
    }
    return sum(
        1
        for check in now
        if (check["check_type"], check["check_value"]) not in earlier_pairs
    )


def decide(request: ModelContractBoundChecksRequest) -> ModelContractBoundChecksResult:
    before_by_id = {item["id"]: item for item in request.before}
    bound_checks = 0
    items: list[str] = []
    for item in request.after:
        if not _item_counts(item):
            continue
        previous = before_by_id.get(item["id"])
        earlier = (
            _checks_of(previous)
            if previous is not None and _item_counts(previous)
            else []
        )
        added = _new_checks(earlier, _checks_of(item))
        bound_checks += added
        if added > 0:
            items.append(str(item["id"]))
    return ModelContractBoundChecksResult(bound_checks=bound_checks, items=items)


def _checks_of(item: dict[str, object]) -> list[dict[str, object]]:
    """The checks of one item; none when it lists none."""
    checks = item.get("checks") or []
    if not isinstance(checks, list) or not all(isinstance(c, dict) for c in checks):
        raise ValueError("checks is not a list of mappings")
    return checks
