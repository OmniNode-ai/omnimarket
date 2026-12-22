# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Upserts one shadow record into the node's projection."""

from omnimarket.models.ci_red_shadow import ModelCiRedShadowRecord
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowProjected,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.shadow_store import upsert_record


class HandlerCiRedShadowProjection:
    def handle(self, request: ModelCiRedShadowRecord) -> ModelCiRedShadowProjected:
        return ModelCiRedShadowProjected(
            record_key=request.record_key, applied=upsert_record(request)
        )
