# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Structural boundary for supply and independent demand aggregates."""

from datetime import datetime
from typing import Protocol

from omnimarket.nodes.node_projection_freshness_alert_effect.models import (
    ModelCoverageCheck,
    ModelCoverageObservation,
    ModelFreshnessCheck,
    ModelFreshnessObservation,
)


class ProtocolFreshnessReader(Protocol):
    """Implemented by the Postgres boundary and hermetic test readers."""

    def read(self, check: ModelFreshnessCheck) -> ModelFreshnessObservation:
        """Read both aggregates, raising if either cannot be observed."""

    def read_coverage(self, check: ModelCoverageCheck) -> ModelCoverageObservation:
        """Read done-ticket demand and unprojected tickets, raising if either cannot be observed."""

    def read_last_write(
        self,
        *,
        schema_name: str,
        table_name: str,
        written_at_column: str | None,
        timeout_seconds: int,
    ) -> datetime | None:
        """Read a table's newest write time, raising if it cannot be observed."""
