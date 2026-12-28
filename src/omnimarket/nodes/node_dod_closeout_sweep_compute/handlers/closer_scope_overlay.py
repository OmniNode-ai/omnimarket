# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Loader of the closeout scope overlay (OMN-20655), shared with every reader of its repository list."""

from __future__ import annotations

from omnimarket.handlers.declared_repositories import (
    NODE_NAME,
    OVERLAY_FILE_ENV,
    PACKAGED_OVERLAY,
    load_scope_overlay,
)

__all__ = [
    "NODE_NAME",
    "OVERLAY_FILE_ENV",
    "PACKAGED_OVERLAY",
    "load_scope_overlay",
]
