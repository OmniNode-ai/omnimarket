# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that builds this node's handlers."""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from contextlib import redirect_stderr
from typing import Any

from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
    main as set_setting_main,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    read_overlay,
)
from omnimarket.nodes.node_prrp_snapshot_publish_effect.handlers.handler_prrp_snapshot_fetch import (
    HandlerPrrpSnapshotFetch,
)
from omnimarket.nodes.node_prrp_snapshot_publish_effect.handlers.handler_prrp_snapshot_publish import (
    HandlerPrrpSnapshotPublish,
)

# The declared setting (node_overlay_setting_set_effect settable_settings) the snapshot is stored under.
STORE_OVERLAY = "prrp_variables_snapshot"
STORE_KEY = "snapshot"
STORE_ACTOR = "onex-prrp-snapshot-publish"


def write_store(document: dict[str, Any]) -> str:
    """Set the declared setting through the settings node; the problem text, empty when the store holds it."""
    errors = io.StringIO()
    try:
        with redirect_stderr(errors):
            code = set_setting_main(
                [
                    "--overlay",
                    STORE_OVERLAY,
                    "--key",
                    STORE_KEY,
                    "--actor",
                    STORE_ACTOR,
                    "--value-json",
                    json.dumps(document),
                ]
            )
    except (
        Exception
    ) as error:  # the setter raises its own typed errors; none may end the run
        return f"{type(error).__name__}: {error}"
    if code:
        return f"the settings node exited {code}: {errors.getvalue().strip()[-300:]}"
    return ""


def read_store() -> Mapping[str, Any]:
    """The store's record of the declared overlay, from the host's mirror of the store (no broker, no database)."""
    return read_overlay(STORE_OVERLAY).document


def build_handler_prrp_snapshot_publish() -> HandlerPrrpSnapshotPublish:
    """Build the handler on the real lab host table (the lab_hosts overlay projection) and the settings store.

    The handler's own defaults read no table and write no store; this builder is the real-backend overlay of it."""
    return HandlerPrrpSnapshotPublish(
        read_lab_table=resolve_lab_hosts_table, write_store=write_store
    )


def build_handler_prrp_snapshot_fetch() -> HandlerPrrpSnapshotFetch:
    return HandlerPrrpSnapshotFetch(read_store=read_store)


__all__ = [
    "build_handler_prrp_snapshot_fetch",
    "build_handler_prrp_snapshot_publish",
    "read_store",
    "write_store",
]
