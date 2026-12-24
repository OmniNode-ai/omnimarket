# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Structural boundary for source and active principal aggregates."""

from datetime import datetime
from typing import Protocol

from omnimarket.nodes.node_capture_silence_watch_effect.models import (
    ModelCaptureObservation,
    ModelCaptureSource,
)


class ProtocolCaptureWatchReader(Protocol):
    """Implemented by the Postgres boundary and hermetic test readers."""

    def read(
        self,
        source: ModelCaptureSource,
        *,
        active_since: datetime,
        expected_actors: tuple[str, ...] = (),
    ) -> ModelCaptureObservation:
        """Read the aggregates, raising if any cannot be observed.

        ``expected_actors`` are reported however old their newest row is.
        """
        ...
