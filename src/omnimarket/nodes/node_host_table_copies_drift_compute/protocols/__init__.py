# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Port of node_host_table_copies_drift_compute: the version each side of the comparison holds."""

from __future__ import annotations

from typing import Final, Protocol

from omnimarket.models.model_host_table_copies_drift import ModelCopyVersion

#: The two sides of the comparison: the settings store's newest record, and the copy this host has loaded.
STORE_RECORD: Final = "store-record"
LOADED_COPY: Final = "loaded-copy"


class CopyReadError(RuntimeError):
    """A side could not be read; the message names the side and the cause, never its content."""


class ProtocolCopySource(Protocol):
    """Read-only view of the two sides. A read that fails raises ``CopyReadError``."""

    def version(self, name: str) -> ModelCopyVersion:
        """The revision and digest of ``STORE_RECORD`` or ``LOADED_COPY``."""
        ...


__all__ = ["LOADED_COPY", "STORE_RECORD", "CopyReadError", "ProtocolCopySource"]
