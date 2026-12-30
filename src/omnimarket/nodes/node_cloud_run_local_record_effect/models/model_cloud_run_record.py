# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the cloud run recorder is asked and what it answers."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt


class ModelCloudRunRecordRequest(BaseModel):
    """A verified gateway receipt and how the command that fetched it was run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt: ModelCloudDelegationReceipt
    #: None for a run first seen through ``onex cloud receipt``.
    task_type: str | None = None
    endpoint_url: str


class ModelCloudRunRecordResult(BaseModel):
    """True when a row was written; False when the run was stored already or could not be."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recorded: bool
