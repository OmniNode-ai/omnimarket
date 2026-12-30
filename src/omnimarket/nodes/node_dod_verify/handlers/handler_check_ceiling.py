# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seconds one dod_verify check command may run (OMN-25856).

A value set in a runtime manifest was taken from one check and killed a slower one at every Done write. The stored
record moves with one ``onex settings set`` and no rollout.
"""

from __future__ import annotations

import logging

from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.models.model_operating_limits import (
    ModelCheckCeiling,
    ModelCheckCeilingRequest,
    ModelDodVerifyCheckLimits,
)

logger = logging.getLogger(__name__)

CHECK_LIMITS_RECORD = "dod_verify_check_limits"


class HandlerCheckCeiling:
    """The stored per-check ceiling, else the value it replaces."""

    def handle(self, request: ModelCheckCeilingRequest) -> ModelCheckCeiling:
        try:
            stored = read_limits(CHECK_LIMITS_RECORD, ModelDodVerifyCheckLimits)
        except LimitsUnreadError as exc:
            logger.warning("%s; %s stands", exc, request.replaced_by)
            return ModelCheckCeiling(
                seconds=request.replaced_s,
                raise_with=f"{request.replaced_by} for this host",
            )
        return ModelCheckCeiling(
            seconds=stored.check_timeout_s,
            raise_with=f"check_timeout_s of the {CHECK_LIMITS_RECORD} settings record",
        )
