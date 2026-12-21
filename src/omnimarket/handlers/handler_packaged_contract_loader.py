# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Composition adapter for immutable packaged declarations.

Compute handlers receive validated configuration. This boundary owns resource
I/O during composition; it never reads deployment state or supplies a fallback.
"""

from __future__ import annotations

from importlib.resources import files

import yaml


def load_packaged_contract_section(node_name: str, section: str) -> object:
    """Read a declared section; missing/malformed resources stop composition."""
    document = yaml.safe_load(
        files(f"omnimarket.nodes.{node_name}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    if not isinstance(document, dict):
        raise ValueError(f"{node_name}: contract must be a mapping")
    return document[section]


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
