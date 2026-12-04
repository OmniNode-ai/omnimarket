# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_work_ledger_accepted_row_relay_effect (OMN-25630, L12).

The relay puts history on the partition before any live event and the republish handler writes each accepted row
to the one old topic of its type; the failing control is a relay that publishes live events at once.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_work_ledger_accepted_row_relay_effect.handlers.handler_work_ledger_accepted_row_relay import (
    HandlerWorkLedgerAcceptedRowRelay,
)
from omnimarket.nodes.node_work_ledger_accepted_row_relay_effect.models.model_work_ledger_accepted_row_relay import (
    ModelAcceptedRowRelayRequest,
)
from tests.unit.nodes.node_projection_work_ledger.accepted_row_support import (
    FakePartition,
    history_event,
    live_event,
    no_live_before_a_bootstrap_event,
)

pytestmark = pytest.mark.unit


def test_golden_chain_relay_puts_history_before_live_on_the_partition() -> None:
    partition = FakePartition()
    history = (history_event(2, seq=1), history_event(1, ordinal=1))
    live = (live_event(3, 2),)
    result = HandlerWorkLedgerAcceptedRowRelay(partition).handle(
        ModelAcceptedRowRelayRequest(history=history, watermark=1, live=live)
    )
    assert (result.bootstrap_published, result.live_published) == (2, 1)
    assert no_live_before_a_bootstrap_event(partition.events)


def test_golden_chain_failing_control_live_first_is_caught() -> None:
    partition = FakePartition()
    partition.events.extend([live_event(3, 2), history_event(1, ordinal=1)])
    assert not no_live_before_a_bootstrap_event(partition.events)
