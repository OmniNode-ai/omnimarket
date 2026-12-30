# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The service a projection writer asks whether a zero-row delivery was designed."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_projection_request_noop import (
    ModelProjectionRequestNoopComputeRequest,
    ModelProjectionRequestNoopComputeResult,
)


@runtime_checkable
class ProtocolProjectionRequestNoop(Protocol):
    """One method: the handler's ``handle``."""

    def handle(
        self, request: ModelProjectionRequestNoopComputeRequest
    ) -> ModelProjectionRequestNoopComputeResult: ...
