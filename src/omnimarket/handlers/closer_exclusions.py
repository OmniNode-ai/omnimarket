# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read of the ``sprint_closer_exclusions`` record both closers hold a Done on (OMN-28273, OMN-28270)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import resources
from typing import TYPE_CHECKING

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_fresh_snapshot_overlay,
)
from omnimarket.models.closer_exclusions import ModelSprintCloserExclusions

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

EXCLUSION_SETTING_ID = "sprint_closer_exclusions"


def _store_snapshot_root() -> str:
    """The folder of the host's store copies, as this node's contract declares it."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["sprint_closer"]["store_snapshot_root"])


def read_exclusions(
    store: ProtocolOverlayStore | None,
    *,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...] | None:
    """The exclusion list, or None when it cannot be read.

    The store handed in, else the one the process declares, is the only source when there is one: a store that does
    not answer or holds no record is unread. With no store, the host's copy, refreshed within its keep-list bound.
    """
    try:
        chosen = store
        if chosen is None:
            chosen = declared_store_from_inputs(EXCLUSION_SETTING_ID, environ)
        if chosen is not None:
            return load_store_setting(
                EXCLUSION_SETTING_ID, ModelSprintCloserExclusions, store=chosen
            ).excluded_ticket_ids
        held = read_fresh_snapshot_overlay(
            EXCLUSION_SETTING_ID,
            ModelSprintCloserExclusions,
            _store_snapshot_root(),
            now=datetime.now(UTC) if now is None else now,
        )
    except (NodeOverlayError, StoreSnapshotUnusableError):
        return None
    return None if held is None else held.excluded_ticket_ids
