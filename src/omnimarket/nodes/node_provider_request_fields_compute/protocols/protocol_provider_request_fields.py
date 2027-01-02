# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Leaves out of a chat request what the provider does not take."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.delegation.model_provider_request_fields import (
    ModelProviderRequestFieldsRequest,
    ModelProviderRequestFieldsResult,
)


@runtime_checkable
class ProtocolProviderRequestFields(Protocol):
    """Leaves out of a chat request what the provider does not take."""

    def handle(
        self, request: ModelProviderRequestFieldsRequest
    ) -> ModelProviderRequestFieldsResult: ...
