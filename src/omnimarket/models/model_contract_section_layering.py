# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Layer a node contract's declared section beneath an overlay document."""

from __future__ import annotations

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)


def lay_contract_section_under(
    node_name: str, section: str, document: object
) -> object:
    """``document`` with the contract section's keys beneath it: a key the document names wins, a key it omits is the default.

    A document that is not a mapping passes through, so the model that receives it refuses it in its own words.
    """
    if not isinstance(document, dict):
        return document
    defaults = load_packaged_contract_section(node_name, section)
    if not isinstance(defaults, dict):
        raise ValueError(
            f"{node_name}: the contract's {section} section must be a mapping"
        )
    return {**defaults, **document}
