# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count the bound checks a change adds to or changes in a ticket contract."""

from __future__ import annotations

import json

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


def _parse_id(raw: object) -> str:
    if isinstance(raw, str):
        try:
            return str(json.loads(raw))
        except (json.JSONDecodeError, ValueError):
            return raw
    return str(raw)


def _check_key(check: dict[str, object]) -> tuple:
    return (
        json.dumps(check.get("check_type"), sort_keys=True),
        json.dumps(check.get("check_value"), sort_keys=True),
    )


def _item_counts(item: dict[str, object]) -> bool:
    binds = item.get("binds_ac")
    if not isinstance(binds, list) or len(binds) == 0:
        return False
    scope = item.get("execution_scope")
    if scope == "local_done_gate":
        return False
    return True


def _build_index(items: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    index: dict[str, dict[str, object]] = {}
    for item in items:
        pid = _parse_id(item.get("id"))
        index[pid] = item
    return index


def decide(request: ModelContractBoundChecksRequest) -> ModelContractBoundChecksResult:
    before_index = _build_index(request.before)
    bound_checks = 0
    items: list[str] = []
    for item in request.after:
        if not _item_counts(item):
            continue
        pid = _parse_id(item.get("id"))
        after_checks = item.get("checks")
        if not isinstance(after_checks, list):
            continue
        before_item = before_index.get(pid)
        before_counted = before_item is not None and _item_counts(before_item)
        before_keys: list[tuple] = []
        if before_item is not None and (not before_counted):
            before_checks = before_item.get("checks")
            if isinstance(before_checks, list):
                before_keys = [
                    _check_key(c) for c in before_checks if isinstance(c, dict)
                ]
        item_bound = 0
        for check in after_checks:
            if not isinstance(check, dict):
                continue
            key = _check_key(check)
            if not before_counted or key not in before_keys:
                item_bound += 1
            elif key in before_keys:
                before_keys.remove(key)
        if item_bound > 0:
            bound_checks += item_bound
            items.append(pid)
    return ModelContractBoundChecksResult(bound_checks=bound_checks, items=items)
