# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared shapes of the red-check shadow trial: the record the shadow node publishes and the report node keeps."""

from omnimarket.models.ci_red_shadow.enum_ci_red_shadow import (
    EnumCiRedShadowDecider,
    EnumCiRedTrialClass,
)
from omnimarket.models.ci_red_shadow.model_ci_red_shadow_record import (
    ModelCiRedAttempt,
    ModelCiRedShadowRecord,
)

__all__ = [
    "EnumCiRedShadowDecider",
    "EnumCiRedTrialClass",
    "ModelCiRedAttempt",
    "ModelCiRedShadowRecord",
]
