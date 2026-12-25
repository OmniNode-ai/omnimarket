# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: the contract's handler, over its declared job list, to its result (OMN-28248)."""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, datetime
from importlib import resources
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_quiet_job_report_effect.models.model_quiet_job_report import (
    EnumQuietJobReason,
    ModelDeclaredJob,
    ModelJobRecord,
    ModelQuietJobReportRequest,
    ModelQuietJobReportResult,
)
from omnimarket.nodes.node_quiet_job_report_effect.runtime_quiet_job_report import (
    NODE_PACKAGE,
    build_container,
    load_declaration,
)


class _NoRecords:
    def read(self, job: ModelDeclaredJob) -> ModelJobRecord | None:
        return None


def _contract() -> dict[str, Any]:
    text = resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


@pytest.mark.unit
def test_the_contract_handler_reports_every_declared_job_with_no_record() -> None:
    contract = _contract()
    assert contract["terminal_event"] == (
        "onex.evt.omnimarket.quiet-job-report-completed.v1"
    )
    assert contract["terminal_event"] in contract["event_bus"]["publish_topics"]
    module = importlib.import_module(contract["handler"]["module"])
    declaration = load_declaration()
    container = asyncio.run(build_container(declaration, _NoRecords()))
    handler = getattr(module, contract["handler"]["class"])(container)
    result = handler.handle(
        ModelQuietJobReportRequest(correlation_id=uuid4(), now=datetime.now(UTC))
    )
    assert ModelQuietJobReportResult.model_validate_json(result.model_dump_json()) == (
        result
    )
    assert [finding.job_id for finding in result.findings] == [
        job.job_id for job in declaration.jobs
    ]
    assert {finding.reasons for finding in result.findings} == {
        (EnumQuietJobReason.UNREADABLE_RECORD,)
    }
