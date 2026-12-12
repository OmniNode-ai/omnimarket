# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative effect node of the hook journal drain (OMN-27480)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import ModelHookDrainRequest, ModelHookDrainResult

CONTRACT = Path(__file__).with_name("contract.yaml")


class NodeHookEmitDrainEffect:
    contract_path = CONTRACT

    def handle(
        self, request: ModelHookDrainRequest, **ports: object
    ) -> ModelHookDrainResult:
        from .handlers.handler_hook_emit_drain import HandlerHookEmitDrain

        return HandlerHookEmitDrain(**ports).handle(request)  # type: ignore[arg-type]
