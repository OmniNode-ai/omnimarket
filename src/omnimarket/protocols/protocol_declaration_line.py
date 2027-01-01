# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The service that reads one line of a final report as a declaration."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_declaration_line import (
    ModelLaneDeclarationLineComputeRequest,
    ModelLaneDeclarationLineComputeResult,
)


@runtime_checkable
class ProtocolDeclarationLine(Protocol):
    """One method: the handler's ``handle``."""

    def handle(
        self, request: ModelLaneDeclarationLineComputeRequest
    ) -> ModelLaneDeclarationLineComputeResult: ...
