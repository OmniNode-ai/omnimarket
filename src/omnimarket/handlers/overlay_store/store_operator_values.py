# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The store wins over a load: an operator-set value survives every loader pass (OMN-27019).

The overlay home is a bootstrap (OMN-26495). A loader that reads the live record puts each operator-set value back
before it publishes, but a loader that reads none (no ``live_read_window_s``, a window that ends before the newest
record, a snapshot topic it cannot reach) publishes the home's document as it stands. The store is the one place every
load passes, so the rule is kept here: at each path the held record marks operator-set, the held value goes into the
stored document, and every other setting takes the load's value. Each path where the load disagreed is one WARNING
line naming the overlay, the path and both digests, never a value.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from omnimarket.handlers.overlay_store.setting_paths import refresh_document
from omnimarket.models.overlay_store import ModelOverlayStoreWrite, document_digest

logger = logging.getLogger(__name__)


def keep_operator_values(
    write: ModelOverlayStoreWrite,
    # The held row's document as the store holds it (JSON values; the in-memory store types them wider).
    held_document: Mapping[str, Any] | None,
    held_paths: Sequence[str],
) -> ModelOverlayStoreWrite:
    """``write`` with the held value at every path the store marks operator-set.

    The paths the write names itself stay marked too. A held path the held document holds no value at is dropped.
    A path that cannot be placed in the load's document raises ``SettingPathError``, so the load is refused and the
    store keeps what it holds.
    """
    if held_document is None or not held_paths:
        return write
    merged = refresh_document(write.document, held_document, held_paths)
    paths = tuple(sorted({*merged.operator_paths, *write.operator_paths}))
    for found in merged.drift:
        logger.warning(
            "overlay-store: the load of %s from %s disagrees with operator-set %s "
            "(load %s, store %s); the store keeps the operator value (OMN-27019)",
            write.overlay_id,
            write.source_ref,
            found.path,
            (found.repository_digest or "absent")[:12],
            found.live_digest[:12],
        )
    if merged.document == write.document and paths == write.operator_paths:
        return write
    return ModelOverlayStoreWrite.model_validate(
        {
            **write.model_dump(mode="json"),
            "document": merged.document,
            "digest": document_digest(merged.document),
            "operator_paths": paths,
        }
    )


__all__ = ["keep_operator_values"]
