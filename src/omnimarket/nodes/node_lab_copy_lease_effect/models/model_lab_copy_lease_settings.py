# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lease settings: contract defaults, each overridden by the settings store."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, PositiveInt


class ModelLabCopyLeaseSettings(BaseModel):
    """Every value comes from the contract's settings_defaults or an overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_ttl_seconds: PositiveInt = Field(
        ..., description="A lease runs this long from its last renewal."
    )
    idle_window_seconds: PositiveInt = Field(
        ..., description="A copy with no use in this window is unused."
    )
    hold_window_hours: PositiveInt = Field(
        ..., description="How far back HOLD rows are read."
    )
    ledger_reader_name: str = Field(
        ..., description="Reader name the work ledger reader lists in moved_readers."
    )
    api_timeout_seconds: PositiveInt = Field(
        ..., description="How long one cluster API call may take."
    )
    cluster_hold_surfaces: tuple[str, ...] = Field(
        ..., description="HOLD surfaces that hold every copy."
    )
    request_log_deployments: tuple[str, ...] = Field(
        ..., description="Deployments whose request log shows use."
    )
    ignored_request_paths: tuple[str, ...] = Field(
        ..., description="Probe paths that are not use."
    )
    data_volume_names: tuple[str, ...] = Field(
        ..., description="A workload with an emptyDir of this name is never scaled."
    )
