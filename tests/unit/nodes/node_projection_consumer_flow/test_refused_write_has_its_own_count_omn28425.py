# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The strict flow-record mirror takes the refused-write count (OMN-28425).

The mirror forbids extra fields, so it has to accept ``refused_writes`` before a
runtime that emits the field is deployed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from omnimarket.nodes.node_projection_consumer_flow.models import (
    ModelConsumerFlowDeltaWire,
)

pytestmark = pytest.mark.unit

_AT = datetime(2026, 12, 26, tzinfo=UTC)


@pytest.mark.parametrize(("sent", "read"), [({"refused_writes": 3}, 3), ({}, 0)])
def test_refused_write_has_its_own_count_in_the_wire_mirror(
    sent: dict[str, int], read: int
) -> None:
    delta = ModelConsumerFlowDeltaWire.model_validate(
        {
            "consumer_group": "group",
            "topic": "topic",
            "node_id": uuid4(),
            "window_start": _AT,
            "window_end": _AT,
            "window_sequence": 1,
            "handler_errors": 4,
            **sent,
        }
    )
    assert (delta.handler_errors, delta.refused_writes) == (4, read)
