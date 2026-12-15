# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether one Bash command is heavy work this host refuses above its load bar (OMN-22598)."""

from __future__ import annotations

from omnimarket.nodes.node_heavy_work_guard_compute.handlers.heavy_work_decision import (
    run_hook,
)
from omnimarket.nodes.node_heavy_work_guard_compute.models.model_heavy_work_guard import (
    ModelHeavyWorkGuardAnswer,
    ModelHeavyWorkGuardRequest,
)


class HandlerHeavyWorkGuard:
    """``handle(ModelHeavyWorkGuardRequest) -> ModelHeavyWorkGuardAnswer``."""

    def handle(self, request: ModelHeavyWorkGuardRequest) -> ModelHeavyWorkGuardAnswer:
        code, reason = run_hook(
            request.stdin_text,
            request.environ,
            request.load1,
            request.cores,
            request.plugin_registry_text,
        )
        return ModelHeavyWorkGuardAnswer(exit_code=code, reason=reason)
