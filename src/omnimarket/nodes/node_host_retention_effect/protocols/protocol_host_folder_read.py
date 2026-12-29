# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list-only folder read, as the report of it asks for it."""

from __future__ import annotations

from typing import Any, Protocol

from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    ModelHostFolderReadRequest,
    ModelHostFolderReadResult,
)


class ProtocolHostFolderRead(Protocol):
    def handle(
        self, request: ModelHostFolderReadRequest
    ) -> ModelHostFolderReadResult: ...


# A Protocol is the container's service key; it is never instantiated.
FOLDER_READ_PROTOCOL: type[Any] = ProtocolHostFolderRead
