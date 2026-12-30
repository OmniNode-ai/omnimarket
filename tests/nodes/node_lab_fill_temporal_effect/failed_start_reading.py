# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reading by lane that shows each send's start failed, for tests of the roads after a proven failure."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelSendReading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelStartEvidence,
)


def every_start_failed(
    sent: Mapping[str, datetime],
) -> Mapping[str, ModelSendReading]:
    return {
        lane: ModelSendReading(
            evidence=ModelStartEvidence(
                claim_at=None, end_at=None, failed_at=at + timedelta(seconds=1)
            )
        )
        for lane, at in sent.items()
    }
