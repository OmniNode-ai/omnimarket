# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The minimum live topic listing of the required-and-absent reading, read through the settings store.

The setting lives in the settings store (overlay id ``node_topic_required_absent_compute``, written with
``node_overlay_setting_set_effect`` and read with ``node_overlay_store_read_effect``). The node ships no settings file.
The contract's ``settings.defaults`` block is the value the node starts from when the store holds no document, and a
stored key replaces its default. A stale record refuses: a guessed
minimum would let a failed read pass as a read.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib import resources
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.models.model_topic_required_absent import ModelRequiredAbsentRule
from omnimarket.nodes.node_overlay_store_read_effect.handlers.handler_overlay_store_read import (
    OverlayStaleError,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)

NODE_NAME = "node_topic_required_absent_compute"

ProtocolStoreDocumentReader = Callable[[str], Mapping[str, Any] | None]


def contract_defaults() -> dict[str, Any]:
    """The node's own defaults, from the ``settings.defaults`` block of its contract."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["settings"]["defaults"])


def read_store_document(overlay_id: str) -> Mapping[str, Any] | None:
    """The settings store's document for ``overlay_id``, or None when this host's store serves none.

    No usable snapshot, or an overlay the host's store does not keep, reads as no document (the node starts from its
    defaults). A stale record is refused: it is a store that answered too long ago, not an empty store.
    """
    try:
        return dict(read_overlay(overlay_id).document)
    except OverlayStaleError:
        raise
    except NodeOverlayError:
        return None


def load_required_absent_rule(
    reader: ProtocolStoreDocumentReader = read_store_document,
) -> ModelRequiredAbsentRule:
    """The rule: the contract defaults with the stored document's keys laid over them.

    ``reader`` returns the store's document for an overlay id, or None when the store holds none (the node then starts
    from its defaults). A reader that raises (a stale record) is not caught.
    """
    document = reader(NODE_NAME)
    merged = {**contract_defaults(), **(document or {})}
    return load_structured_overlay(NODE_NAME, ModelRequiredAbsentRule, explicit=merged)
