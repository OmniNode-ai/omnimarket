# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection lag alarm rule: lag above its declared bound for the sustained window."""

from omnimarket.nodes.node_projection_lag_alarm_compute.handlers.handler_projection_lag_alarm import (
    HandlerProjectionLagAlarm,
)

__all__ = ["HandlerProjectionLagAlarm"]
