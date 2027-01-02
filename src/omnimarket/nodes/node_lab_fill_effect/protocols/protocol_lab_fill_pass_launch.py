# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port a tick launches one lane through (OMN-27592)."""

from __future__ import annotations

from typing import Protocol

from ..models.model_lab_fill_effect import (
    ModelLabFillLaunchRequest,
    ModelLabFillLaunchResult,
)


class ProtocolLabFillPassLaunch(Protocol):
    """Launches one lane and returns the runner's answer."""

    def handle(
        self, request: ModelLabFillLaunchRequest
    ) -> ModelLabFillLaunchResult: ...
