# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one harness call in the caller's own process (OMN-28300)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_harness_backend_call import (
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
)


class ProtocolLocalHarness(Protocol):
    """The harness handler as a client on a signed-in host holds it."""

    async def handle(
        self, request: ModelHarnessBackendCallRequest
    ) -> ModelHarnessBackendCallResult: ...


__all__: list[str] = ["ProtocolLocalHarness"]
