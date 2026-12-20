# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared helpers: build requests with the shipped rules and read fixture files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_record_summary_fact_check_compute.handlers.handler_record_summary_fact_check import (
    HandlerRecordSummaryFactCheck,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    EnumRecordKind,
    ModelGroundingVerdict,
    ModelRecordSummaryFactCheckRequest,
    ModelRecordSummaryFactCheckResult,
    rules_hash,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.rules_loader import (
    load_current_rules,
)

FIXTURES = Path(__file__).parent / "fixtures"
RULES = load_current_rules()
GROUNDED = tuple(
    ModelGroundingVerdict(check_name=n, evaluated=True, passed=True)
    for n in RULES.mandatory_checks
)


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def check(
    record: str,
    summary: str,
    kind: str = "lane_terminal",
    grounding: tuple[ModelGroundingVerdict, ...] = GROUNDED,
) -> ModelRecordSummaryFactCheckResult:
    return HandlerRecordSummaryFactCheck().handle(
        ModelRecordSummaryFactCheckRequest(
            record_text=record,
            kind=EnumRecordKind(kind),
            summary=summary,
            rules=RULES,
            rules_hash=rules_hash(RULES),
            grounding=grounding,
        )
    )
