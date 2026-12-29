# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the gateway run dashboard probe (OMN-26622): page reading, run record and overlay."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)

#: The exposure the local dashboard's Runs page reads, from this node's contract.
RUNS_EXPOSURE = cast(
    dict[str, str],
    load_packaged_contract_section(
        "node_gateway_run_dashboard_probe_effect", "runs_page_reading"
    ),
)["exposure"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumProbeVerdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    #: Something the check needs is absent, so nothing was graded. Never a pass.
    PRECONDITION_ABSENT = "PRECONDITION-ABSENT"
    ERROR = "ERROR"


class ModelProbeClause(_Frozen):
    name: str = Field(min_length=1)
    ok: bool
    detail: str


class ModelProbePrecondition(_Frozen):
    name: str = Field(min_length=1)
    present: bool
    detail: str


class ModelReceiptFacts(_Frozen):
    """The receipt's fields the Runs page has to agree with."""

    run_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: float | None


class ModelRunsPageRow(_Frozen):
    """One row as the page shows it."""

    run_id: str
    model: str
    tokens_title: str
    cost_text: str


class ModelRunsPageReading(_Frozen):
    """What Chrome read: the rows drawn, and the rows the page's own session was served."""

    rows: tuple[ModelRunsPageRow, ...] = ()
    served: tuple[dict[str, object], ...] = ()


class ModelProbeReading(_Frozen):
    """What one probe graded. Never carries a credential value."""

    preconditions: tuple[ModelProbePrecondition, ...] = ()
    clauses: tuple[ModelProbeClause, ...] = ()
    workflow_id: str | None = None
    run_id: str | None = None


class ModelGatewayRunDashboardProbeResult(_Frozen):
    """One run of the check, as appended to the run history."""

    correlation_id: str
    probe_run_id: str = Field(min_length=1)
    created_at: datetime
    finished_at: datetime
    #: The gateway the request went to, so a replayed run can never be read as a live one.
    gateway: str | None
    verdict: EnumProbeVerdict
    reading: ModelProbeReading
    error: str | None = None
    #: The publisher took the request. On the schedule that is the hand-over, not yet the delivery.
    alarm_requested: bool = False


class ModelProbeProfile(_Frozen):
    """Which gateway, whose key and which tools one probe uses. Nothing here has a deployment default."""

    base_url: str = Field(min_length=1)
    #: The onex folder (``~/.onex``) whose cloud key a person saved with Set up cloud in the onex TUI.
    customer_onex_home: str | None = None
    #: Or a 0600 file holding the key. Exactly one of the two; only ``onex`` ever reads the key itself.
    api_key_file: str | None = None
    onex_bin_dir: str = Field(min_length=1)
    chrome_binary: str = Field(min_length=1)
    #: A finished run of another tenant on the same gateway.
    other_tenant_workflow_id: str = Field(min_length=1)
    #: The longest one ``onex`` step may take.
    onex_timeout_seconds: float = Field(gt=0)
    #: The longest Chrome or the dashboard may take to answer, and to stop.
    page_timeout_seconds: float = Field(gt=0)
    #: How often a page that is not ready is read again.
    page_poll_seconds: float = Field(gt=0)
    prompt: str = "Reply with the single word ok."
    task_type: str = "summarization"

    @model_validator(mode="after")
    def _one_key_source(self) -> ModelProbeProfile:
        if bool(self.customer_onex_home) == bool(self.api_key_file):
            raise ValueError("name one key source: customer_onex_home or api_key_file")
        return self


class ModelGatewayRunDashboardProbeOverlay(ModelScheduleDeclaration):
    """The schedule, the probe and where its runs are kept. Every scheduled run is one paid request."""

    #: Once a day at most: a shorter interval is refused, because every run is paid.
    run_interval_seconds: int = Field(ge=86400)
    probe: ModelProbeProfile
    #: Holds the run history, the last run and the last screenshot.
    state_dir: str = Field(min_length=1)
    history_keep: int = Field(gt=0)
