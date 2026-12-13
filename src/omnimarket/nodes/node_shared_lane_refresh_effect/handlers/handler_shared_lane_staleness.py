# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabLaneStaleness: alarm when the live lane images trail the newest announced build (OMN-17541).

Judged only from the live Deployments handed in, never a receipt. A Deployment is stale when its
image was built more than max_age_seconds before the newest announced build. No Deployment read
at all is an alarm too, because a lane that cannot be read cannot be called fresh.
"""

from __future__ import annotations

from datetime import timedelta

from omnimarket.nodes.node_shared_lane_refresh_effect.models.model_lab_lane_refresh import (
    ModelLabLaneStalenessRequest,
    ModelLabLaneStalenessResult,
)


class HandlerLabLaneStaleness:
    def handle(
        self, request: ModelLabLaneStalenessRequest
    ) -> ModelLabLaneStalenessResult:
        if not request.deployments:
            return ModelLabLaneStalenessResult(
                stale=True, unreadable=True, read_at=request.read_at
            )
        limit = timedelta(seconds=request.max_age_seconds)
        stale = [
            d.name
            for d in request.deployments
            if request.newest_announced_build_at - d.image_built_at > limit
        ]
        return ModelLabLaneStalenessResult(
            stale=bool(stale), stale_deployments=stale, read_at=request.read_at
        )
