# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure decision of the lab dev build (OMN-27641) and its contract-declared interval (OMN-27109)."""

from datetime import timedelta

from pydantic import PositiveInt, TypeAdapter

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.handlers.handler_lab_dev_build_decision import (
    HandlerLabDevBuildDecision,
    decide_lab_dev_build,
)

BUILD_INTERVAL = timedelta(
    hours=TypeAdapter(PositiveInt).validate_python(
        load_packaged_contract_section(
            "node_lab_dev_build_decision_compute", "build_interval_hours"
        ),
        strict=True,
    )
)

__all__ = ["BUILD_INTERVAL", "HandlerLabDevBuildDecision", "decide_lab_dev_build"]
