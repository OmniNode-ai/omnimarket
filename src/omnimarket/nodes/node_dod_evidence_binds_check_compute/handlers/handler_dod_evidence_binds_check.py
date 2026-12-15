# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse a new or changed dod_evidence item that binds no criterion the contract lists (OMN-20032).

repo-evidence dod-verify refuses such an item only once the pull request is open. This check
runs the same refusal at authoring time. An item is judged when it is absent from the base
version of its contract or differs from the base item with the same id. It is refused when
``binds_ac`` is empty or missing, or names a label no ``requirements[].acceptance[].id`` lists
and no item retires for it through ``supersedes_ac_binding``.
An item scoped ``local_done_gate`` is unbound by design and is not judged; so is an unbound
item whose every check is a ``command`` (the hosted deploy-gate probe).
"""

from __future__ import annotations

from typing import Any

import yaml

from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
    ModelBindsCheckResult,
)

_UNBOUND_SCOPE = "local_done_gate"


def _load(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    doc = yaml.safe_load(text)
    return doc if isinstance(doc, dict) else {}


def _labels(doc: dict[str, Any]) -> set[str]:
    return {
        str(a.get("id"))
        for r in doc.get("requirements") or []
        for a in (r.get("acceptance") or [])
        if isinstance(a, dict)
    }


def _is_deploy_probe(item: dict[str, Any]) -> bool:
    """An item whose every check is a ``command``: the hosted deploy-gate probe, bound to nothing by design."""
    checks = item.get("checks") or []
    return bool(checks) and all(
        isinstance(c, dict) and c.get("check_type") == "command" for c in checks
    )


def _retired(doc: dict[str, Any]) -> set[tuple[str, str]]:
    """The (item id, label) pairs some item retires through ``supersedes_ac_binding``."""
    return {
        (str(r.get("item")), str(r.get("label")))
        for i in doc.get("dod_evidence") or []
        if isinstance(i, dict)
        for r in (i.get("supersedes_ac_binding") or [])
        if isinstance(r, dict)
    }


class HandlerDodEvidenceBindsCheck:
    """One pure decision over the head and base text of one contract."""

    def handle(self, request: ModelBindsCheckRequest) -> ModelBindsCheckResult:
        head = _load(request.head_text)
        base_items = {
            i.get("id"): i
            for i in _load(request.base_text).get("dod_evidence") or []
            if isinstance(i, dict)
        }
        labels = _labels(head)
        retired = _retired(head)
        found: list[str] = []
        for item in head.get("dod_evidence") or []:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            if base_items.get(item_id) == item:
                continue  # carried unchanged
            if item.get("execution_scope") == _UNBOUND_SCOPE:
                continue
            binds = item.get("binds_ac")
            if isinstance(binds, str):
                binds = [binds]
            if not binds and _is_deploy_probe(item):
                continue  # deploy-gate wants a hosted probe; a bound one needs pytest evidence
            if not binds:
                found.append(
                    f"{item_id}: empty binds_ac (bind a criterion label the contract lists)"
                )
                continue
            missing = sorted(
                str(b)
                for b in binds
                if str(b) not in labels and (str(item_id), str(b)) not in retired
            )
            if missing:
                found.append(
                    f"{item_id}: binds_ac names {', '.join(missing)}, which the contract "
                    f"requirements do not list (listed: {', '.join(sorted(labels)) or 'none'})"
                )
        return ModelBindsCheckResult(violations=tuple(found))
