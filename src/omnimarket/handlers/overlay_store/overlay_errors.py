# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The errors a settings read raises, in a module that opens nothing.

A node that only needs to catch a refused or absent setting imports these, never the file reader (OMN-27465).
"""

from __future__ import annotations


class NodeOverlayError(ValueError):
    """The deployment overlay is invalid, or a required deployment fact is absent."""


class NodeOverlayNotFoundError(NodeOverlayError):
    """No overlay source was selected; a caller may discover another source."""


class OverlayStoreReadOnlyError(RuntimeError):
    """A host asked to write the store: the loader publishes and the projection stores."""


__all__ = [
    "NodeOverlayError",
    "NodeOverlayNotFoundError",
    "OverlayStoreReadOnlyError",
]
