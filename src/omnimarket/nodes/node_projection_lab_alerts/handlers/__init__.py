# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab alerts projection's pure fold plan."""

from .handler_projection_lab_alerts import (
    HandlerProjectionLabAlerts,
    plan_lab_alert_fold,
)

__all__ = [
    "HandlerProjectionLabAlerts",
    "plan_lab_alert_fold",
]
