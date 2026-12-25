# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings of node_delegation_health_read_effect: where the delegation table is, none of it in code.

The document is held in the settings store under this node's name, set with ``node_overlay_setting_set_effect``
and read through ``node_overlay_store_read_effect``; a host keeps it by naming the id in that node's overlay.
``overlay.example.yaml`` holds synthetic values. There is no default: no record, or an absent key, refuses the load.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_delegation_health_read_overlay import (
    ModelDelegationHealthReadOverlay,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)

NODE_NAME = "node_delegation_health_read_effect"

ProtocolStoreDocumentReader = Callable[[str], Mapping[str, Any]]


def read_store_document(overlay_id: str) -> Mapping[str, Any]:
    """The settings store's document for ``overlay_id``; a host with no usable copy refuses."""
    return read_overlay(overlay_id).document


def load_overlay(
    reader: ProtocolStoreDocumentReader | None = None,
) -> ModelDelegationHealthReadOverlay:
    document = (reader or read_store_document)(NODE_NAME)
    try:
        return ModelDelegationHealthReadOverlay.model_validate(document)
    except ValidationError as exc:
        # Field names only: a value may be a private deployment fact.
        fields = sorted(
            {".".join(str(p) for p in e["loc"]) or "<document>" for e in exc.errors()}
        )
        raise NodeOverlayError(
            f"{NODE_NAME}: the settings store's document is invalid at: {fields}",
            overlay_id=NODE_NAME,
        ) from None


__all__ = ["NODE_NAME", "load_overlay", "read_store_document"]
