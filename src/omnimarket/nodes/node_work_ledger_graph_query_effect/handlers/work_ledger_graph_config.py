# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve this node's URL config through its packaged contract (OMN-25483).

The contract's ``config`` section declares the two URL keys with
``${env...}`` defaults. Handlers read them through the packaged contract
loader and :func:`expand_contract_env_refs` — the sanctioned overlay
boundary — never a raw ``os.environ`` read. A missing or unbound entry
fails closed with a message naming the key and the unexpanded binding,
never the resolved value, so a DSN or endpoint cannot leak into a result.
"""

from __future__ import annotations

from typing import Any

from omnibase_infra.runtime.overlay.contract_env_ref import expand_contract_env_refs

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)

NODE_NAME = "node_work_ledger_graph_query_effect"
EMBEDDING_URL_KEY = "LLM_EMBEDDING_URL"
INTERNAL_DB_URL_KEY = "OMNINODE_INTERNAL_DB_URL"


def _resolve(key: str) -> str:
    try:
        section = load_packaged_contract_section(NODE_NAME, "config")
    except KeyError as exc:
        raise ValueError(
            f"{NODE_NAME}: contract declares no {exc.args[0]!r} section"
        ) from exc
    entry: Any = section.get(key) if isinstance(section, dict) else None
    binding = entry.get("default") if isinstance(entry, dict) else None
    if not isinstance(binding, str):
        raise ValueError(f"{key} has no packaged contract default binding")
    resolved = expand_contract_env_refs(binding)
    if not resolved:
        raise ValueError(
            f"{key} is not bound: contract default {binding!r} resolved to nothing"
        )
    return resolved


def embedding_base_url() -> str:
    """The configured embedding service URL, from the contract default."""
    return _resolve(EMBEDDING_URL_KEY)


def internal_db_url() -> str:
    """The read-only projection DSN, from the contract default."""
    return _resolve(INTERNAL_DB_URL_KEY)


__all__ = [
    "EMBEDDING_URL_KEY",
    "INTERNAL_DB_URL_KEY",
    "NODE_NAME",
    "embedding_base_url",
    "internal_db_url",
]
