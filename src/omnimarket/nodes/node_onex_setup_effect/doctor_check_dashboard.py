# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The `onex doctor` row for the local dashboard (OMN-26620 AC37).

It says whether the dashboard runs, and where (A23 item 25: it said healthy
whether or not one ran). Not running is not a fault: it runs only when asked
for.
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
from omnimarket.handlers.cli_failure import log_detail


class CheckDashboard(DoctorCheckBase):
    """Whether onex's dashboard runs and answers; reads nothing that could change."""

    check_id: ClassVar[str] = "dashboard"
    check_name: ClassVar[str] = "Dashboard"
    category: ClassVar[EnumDoctorCategory] = EnumDoctorCategory.SERVICES

    def run(self) -> ModelDoctorCheckResult:
        from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
            HandlerSetupDashboard,
        )

        try:
            url = HandlerSetupDashboard().running_url()
        except Exception as error:  # a read that failed is said, not raised
            log_detail(
                "onex doctor", f"the dashboard record could not be read: {error!r}"
            )
            return self._result(
                EnumHealthStatusValue.UNKNOWN,
                f"Could not tell whether it runs. Its log: {DASHBOARD_LOG_SHOWN}",
            )
        if url:
            return self._result(EnumHealthStatusValue.HEALTHY, f"Running at {url}")
        return self._result(
            EnumHealthStatusValue.UNKNOWN,
            "Not running. Start it with onex dashboard start.",
        )

    def _result(
        self, status: EnumHealthStatusValue, message: str
    ) -> ModelDoctorCheckResult:
        return ModelDoctorCheckResult(
            name=self.check_name, category=self.category, status=status, message=message
        )
