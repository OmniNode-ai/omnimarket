# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_contract_bound_checks_compute."""

from __future__ import annotations

from ..models.model_contract_bound_checks_compute import (
    ModelContractBoundChecksComputeRequest,
    ModelContractBoundChecksComputeResult,
)


class HandlerContractBoundChecksCompute:
    """Handler of the ContractBoundChecksCompute node."""

    def handle(
        self, request: ModelContractBoundChecksComputeRequest
    ) -> ModelContractBoundChecksComputeResult:
        return decide(request)


def decide(
    request: ModelContractBoundChecksComputeRequest,
) -> ModelContractBoundChecksComputeResult:

    def _counts(item: dict[str, object]) -> bool:
        binds = item.get("binds_ac")
        if not isinstance(binds, list) or len(binds) == 0:
            return False
        if item.get("execution_scope") == "local_done_gate":
            return False
        return True

    def _item_id(item: dict[str, object]) -> str:
        return str(item.get("id", ""))

    def _checks(item: dict[str, object]) -> list[tuple[object, object]]:
        raw = item.get("checks")
        if not isinstance(raw, list):
            return []
        result: list[tuple[object, object]] = []
        for c in raw:
            if isinstance(c, dict):
                result.append((c.get("check_type"), c.get("check_value")))
        return result

    counting_before: dict[str, list[tuple[object, object]]] = {}
    for item in request.before:
        if _counts(item):
            counting_before[_item_id(item)] = _checks(item)
    bound_checks = 0
    items: list[str] = []
    for item in request.after:
        if not _counts(item):
            continue
        iid = _item_id(item)
        after_checks = _checks(item)
        earlier_checks = counting_before.get(iid, [])
        new_count = 0
        for ac in after_checks:
            if ac not in earlier_checks:
                new_count += 1
        if new_count > 0:
            bound_checks += new_count
            items.append(iid)
    return ModelContractBoundChecksComputeResult(bound_checks=bound_checks, items=items)
