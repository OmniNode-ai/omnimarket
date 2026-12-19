# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of the cleanup unit liveness check: reads systemd, names every dead cleanup unit, changes no unit (OMN-26097)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.handlers.cleanup_unit_liveness import (
    alarm_lines,
    check_cleanup_units,
    status_line,
)
from omnimarket.nodes.node_cleanup_unit_liveness_effect.models.model_cleanup_unit_liveness import (
    ModelCleanupUnitLivenessRequest,
    ModelCleanupUnitLivenessResult,
    ModelDeadCleanupUnit,
)


class HandlerCleanupUnitLiveness:
    def handle(
        self, request: ModelCleanupUnitLivenessRequest
    ) -> ModelCleanupUnitLivenessResult:
        dead = check_cleanup_units(
            user=request.user,
            history_path=Path(request.history_file) if request.history_file else None,
            record_history=request.record_history,
        )
        return ModelCleanupUnitLivenessResult(
            dead=tuple(ModelDeadCleanupUnit(unit=n, reasons=r) for n, r in dead),
            status_line=status_line(dead),
            alarm_lines=alarm_lines(dead),
        )
