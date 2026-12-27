# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The external tools a command check may need (OMN-28460, OMN-25856)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omnibase_core.enums.ticket.enum_dod_evidence_execution_scope import (
    EnumDodEvidenceExecutionScope,
)

from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_dod_verify.handlers.handler_missing_tool import (
    missing_declared_tool,
)

__all__ = [
    "declared_external_tools",
    "hosted_item_absent_tool",
]


def declared_external_tools(contract_path: Path) -> frozenset[str]:
    """The ``missing_tool.external_tools`` list; a contract without it refuses."""
    declared = contract_section(contract_path, "missing_tool", "external_tools")
    if not isinstance(declared, list) or not all(
        isinstance(name, str) for name in declared
    ):
        raise ValueError(
            f"{contract_path}: missing_tool.external_tools is no name list"
        )
    return frozenset(declared)


def hosted_item_absent_tool(item: dict[str, Any], absent: frozenset[str]) -> str | None:
    """The absent tool a hosted evidence item's command starts with, if any.

    A ``local_done_gate`` item runs only on the closer's host, so it may use one.
    """
    if item.get("execution_scope") == EnumDodEvidenceExecutionScope.LOCAL_DONE_GATE:
        return None
    checks = item.get("checks")
    for check in checks if isinstance(checks, list) else []:
        if not isinstance(check, dict):
            continue
        if check.get("check_type") not in {"command", "test_passes"}:
            continue
        value = check.get("command") or check.get("check_value")
        if not isinstance(value, str):
            continue
        # An empty search path resolves nothing: only the name is judged.
        tool = missing_declared_tool(
            value, declared_tools=absent, search_path="", exit_code=None
        )
        if tool is not None:
            return tool
    return None
