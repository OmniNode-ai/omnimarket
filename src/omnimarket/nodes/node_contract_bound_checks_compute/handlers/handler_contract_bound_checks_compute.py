# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_contract_bound_checks_compute."""

from __future__ import annotations

from ..models.model_contract_bound_checks_compute import (
    ModelContractBoundChecksComputeBeforeRow,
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

    def _counts(item: ModelContractBoundChecksComputeBeforeRow) -> bool:
        return (
            item.binds_ac is not None
            and len(item.binds_ac) > 0
            and (item.execution_scope != "local_done_gate")
        )

    before_counting: dict[str, ModelContractBoundChecksComputeBeforeRow] = {}
    for item in request.before:
        if _counts(item):
            before_counting[item.id] = item
    bound_checks = 0
    items: list[str] = []
    for item in request.after:
        if not _counts(item):
            continue
        earlier_item = before_counting.get(item.id)
        earlier_checks: set[tuple[str, str]] = set()
        if earlier_item is not None:
            for c in earlier_item.checks:
                earlier_checks.add((c.check_type, c.check_value))
        has_new = False
        for c in item.checks:
            if (c.check_type, c.check_value) not in earlier_checks:
                bound_checks += 1
                has_new = True
        if has_new:
            items.append(item.id)
    return ModelContractBoundChecksComputeResult(bound_checks=bound_checks, items=items)
