# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelOverflowJob of the CI overflow decision."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelOverflowJob(BaseModel):
    """One approved job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    job_key: str
    workflow_file: str
    report_prefix: str


__all__ = ["ModelOverflowJob"]
