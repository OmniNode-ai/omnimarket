# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the record-summary fact check."""

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from .handlers.handler_record_summary_fact_check import HandlerRecordSummaryFactCheck
from .models.model_record_summary_fact_check import (
    ModelRecordSummaryFactCheckRequest,
    ModelRecordSummaryFactCheckResult,
)


class NodeRecordSummaryFactCheckCompute:
    """The handler is resolved by the container and handed in."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self.container = container

    def handle(
        self, request: ModelRecordSummaryFactCheckRequest
    ) -> ModelRecordSummaryFactCheckResult:
        return self.container.get_service(HandlerRecordSummaryFactCheck).handle(request)
