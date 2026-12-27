# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one store call a file writer of this node makes."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.secret_store.model_secret_store_request import (
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    ModelSecretStoreResult,
)


class ProtocolSecretResolver(Protocol):
    """Resolve a secret by folder and key."""

    async def handle(
        self, request: ModelSecretStoreRequest, *, report_detail: bool = True
    ) -> ModelSecretStoreResult: ...
