# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the external tools this node's contract declares (OMN-28460)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.contract_topics import contract_section

__all__ = ["declared_external_tools"]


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
