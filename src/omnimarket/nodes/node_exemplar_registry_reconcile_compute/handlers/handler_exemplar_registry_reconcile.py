# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure TC.5 reconciliation of admission evidence against registry state."""

from __future__ import annotations

from omnimarket.handlers.exemplar_registry.reconcile_rule import (
    reconcile_exemplar_registry,
)
from omnimarket.models.exemplar_registry import (
    ModelExemplarRegistryReconcileRequest,
    ModelExemplarRegistryReconcileResult,
)


class HandlerExemplarRegistryReconcile:
    """Plan one operation per admitted or currently registered logical source."""

    def handle(
        self, request: ModelExemplarRegistryReconcileRequest
    ) -> ModelExemplarRegistryReconcileResult:
        return reconcile_exemplar_registry(request)
