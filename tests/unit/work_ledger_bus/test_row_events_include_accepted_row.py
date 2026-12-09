# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26316: the serve journals each accepted row on the accepted-row topic as well as its typed topic.

OMN-25630 moved the work ledger projection to the accepted-row topic. The serve's row journal emitted
only the typed row events, so the accepted-row topic stayed empty and the projection never moved.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from omnimarket.models.model_work_ledger_accepted_row import ModelAcceptedRowEvent
from omnimarket.nodes.node_work_ledger_append_effect.adapters.row_event_journal import (
    events_for_rows,
)

pytestmark = pytest.mark.unit

ROW = "2026-12-09T06:58:36Z | STATUS | lane=deploy-agent | req=00000000-0000-4000-8000-000000000009 | queued"


def test_each_accepted_row_is_also_journalled_as_an_accepted_row_event() -> None:
    events = events_for_rows(f"{ROW}\n", first_seq=4400)

    assert [e.event_type for e in events] == [
        "work.ledger.status",
        "work.ledger.row_accepted",
    ]
    body = json.loads(events[1].payload_json)
    accepted = ModelAcceptedRowEvent.model_validate(body)
    assert accepted.source.value == "live"
    assert accepted.ledger_seq == 4400
    assert accepted.row_id == hashlib.sha256(ROW.encode("utf-8")).hexdigest()
    assert accepted.raw_row == ROW
    assert events[1].row_id == events[0].row_id


def test_a_row_of_no_canonical_type_journals_nothing() -> None:
    assert events_for_rows("2026-12-09T06:58:36Z | NOTE | x\n", first_seq=1) == []
