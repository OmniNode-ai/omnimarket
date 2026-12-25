# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port that reads one job's own record (OMN-28248)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_quiet_job_report_effect.models.model_quiet_job_report import (
    ModelDeclaredJob,
    ModelJobRecord,
)


class ProtocolJobRecordReader(Protocol):
    """Reads one job's record; ``None`` when it cannot be read."""

    def read(self, job: ModelDeclaredJob) -> ModelJobRecord | None: ...
