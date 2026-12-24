# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The errors a settings read raises, in a module that opens nothing.

A node that only needs to catch a refused or absent setting imports these, never the file reader (OMN-27465).
"""

from __future__ import annotations


class NodeOverlayError(ValueError):
    """The deployment overlay is invalid, or a required deployment fact is absent.

    ``overlay_id`` names the overlay the read was for, when the reader that raised knows it.
    """

    def __init__(self, *args: object, overlay_id: str | None = None) -> None:
        super().__init__(*args)
        self.overlay_id = overlay_id


class NodeOverlayNotFoundError(NodeOverlayError):
    """No overlay source was selected; a caller may discover another source."""


class NodeOverlayStoreUnansweredError(NodeOverlayError):
    """The declared or injected settings store did not answer: nothing is known about the record."""


SETTINGS_UNLOADABLE_ERRORS: tuple[type[NodeOverlayError], ...] = (
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
)
"""The two causes a scheduled node cannot load its settings for; an invalid document is neither."""


class OverlayStoreReadOnlyError(RuntimeError):
    """A host asked to write the store: the loader publishes and the projection stores."""


__all__ = [
    "SETTINGS_UNLOADABLE_ERRORS",
    "NodeOverlayError",
    "NodeOverlayNotFoundError",
    "NodeOverlayStoreUnansweredError",
    "OverlayStoreReadOnlyError",
]
