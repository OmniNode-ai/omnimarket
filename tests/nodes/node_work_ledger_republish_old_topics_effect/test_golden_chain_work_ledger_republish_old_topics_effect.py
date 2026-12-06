# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_work_ledger_republish_old_topics_effect (OMN-25630, L12).

The republish handler writes each accepted row to the one old topic of its type, once however often it runs; the
failing control is a row an old topic cannot be chosen for, which is refused and writes nothing.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_work_ledger_republish_old_topics_effect.handlers.handler_work_ledger_republish_old_topics import (
    HandlerWorkLedgerRepublishOldTopics,
    RepublishRefusedError,
)
from omnimarket.nodes.node_work_ledger_republish_old_topics_effect.models.model_work_ledger_republish_old_topics import (
    ModelRepublishRequest,
)
from tests.unit.nodes.node_projection_work_ledger.test_republish_old_topics import (
    FakeOldTopics,
    _topic_events,
)

pytestmark = pytest.mark.unit


def test_golden_chain_republish_writes_each_distinct_row_once() -> None:
    topics = FakeOldTopics()
    handler = HandlerWorkLedgerRepublishOldTopics(topics)
    request = ModelRepublishRequest(events=_topic_events())
    first = handler.handle(request)
    second = handler.handle(request)
    written = [row_id for log in topics.logs.values() for row_id, _ in log]
    assert len(written) == len(set(written)) == len(first.published)
    assert second.published == ()


def test_golden_chain_failing_control_an_untyped_row_is_refused() -> None:
    topics = FakeOldTopics()
    event = _topic_events()[0].model_copy(
        update={"raw_row": "2026-09-28T10:00:00Z | NOT-A-TYPE | lane=x | text"}
    )
    with pytest.raises(RepublishRefusedError):
        HandlerWorkLedgerRepublishOldTopics(topics).handle(
            ModelRepublishRequest(events=(event,))
        )
    assert dict(topics.logs) == {}
