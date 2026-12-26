# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the shortest answer worth asking a local model server for (OMN-23885).

The value lives in the settings store only, under :data:`SMALLEST_ANSWER_OVERLAY_ID`, and is
read when a server's window does not hold the backend's whole output limit. An install
whose store holds no record, or that has no store, declares none: a prompt is then refused
only when it leaves no room for an answer at all. A store that does not answer refuses.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.models.delegation.model_smallest_answer import ModelSmallestAnswer

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

#: The settings store record that holds the shortest useful answer.
SMALLEST_ANSWER_OVERLAY_ID = "delegation_smallest_answer"


def smallest_answer_tokens(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> int | None:
    """The settings store's value, or ``None`` when it holds none."""
    try:
        return load_store_setting(
            SMALLEST_ANSWER_OVERLAY_ID, ModelSmallestAnswer, environ, store=store
        ).smallest_answer_tokens
    except NodeOverlayNotFoundError:
        return None


__all__ = ["SMALLEST_ANSWER_OVERLAY_ID", "smallest_answer_tokens"]
