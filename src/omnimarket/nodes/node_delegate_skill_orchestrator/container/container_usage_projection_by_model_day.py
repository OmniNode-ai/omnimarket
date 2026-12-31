# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler projects one usage call into the by-model-day store here.

The same composition shape as ``container_local_transport_cause`` (OMN-28736):
the in-process dispatch port asks the singleton this module holds, so no call
site of the port builds the projection handler itself (OMN-28794, the
handler-di-gate call-site rule).
"""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_projection_usage_by_model_day import (
    HandlerProjectionUsageByModelDay,
)

USAGE_PROJECTION_BY_MODEL_DAY: Final[HandlerProjectionUsageByModelDay] = (
    HandlerProjectionUsageByModelDay()
)
