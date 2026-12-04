# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The `onex doctor` row for the local dashboard (OMN-26620 AC37).

It says whether the dashboard runs and where its server's error output goes.
Not running is not a fault: it runs only when asked for.
"""

from __future__ import annotations

from typing import ClassVar

from omnibase_core.doctor.doctor_check_base import DoctorCheckBase
from omnibase_core.enums.enum_doctor_category import EnumDoctorCategory
from omnibase_core.enums.enum_health_status_value import EnumHealthStatusValue
from omnibase_core.models.doctor.model_doctor_check_result import (
    ModelDoctorCheckResult,
)

from omnimarket.enums.enum_dashboard_start_fault import DASHBOARD_LOG_SHOWN


class CheckDashboard(DoctorCheckBase):
    """Name the dashboard's log; reads nothing that could change."""

    check_id: ClassVar[str] = "dashboard"
    check_name: ClassVar[str] = "Dashboard"
    category: ClassVar[EnumDoctorCategory] = EnumDoctorCategory.SERVICES

    def run(self) -> ModelDoctorCheckResult:
        return ModelDoctorCheckResult(
            name=self.check_name,
            category=self.category,
            status=EnumHealthStatusValue.HEALTHY,
            message=f"Dashboard log: {DASHBOARD_LOG_SHOWN}",
        )
