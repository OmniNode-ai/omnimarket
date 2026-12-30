# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure compute: a ticket and the settings to the version name and the launch lines (OMN-28202)."""

from __future__ import annotations

from omnimarket.handlers.rsd_version import decide_rsd_version
from omnimarket.models.rsd_version.model_rsd_version import (
    ModelRsdVersionRequest,
    ModelRsdVersionResult,
)


class HandlerRsdVersion:
    def handle(self, request: ModelRsdVersionRequest) -> ModelRsdVersionResult:
        return decide_rsd_version(request)
