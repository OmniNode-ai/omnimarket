# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One typed history read for admission and recipient checks."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.work_ledger_append import EnumLedgerAppendMode
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerStore,
)
from tests.ledger.test_msg_ended_recipient_omn21090 import (
    _DatabaseReads,
    _Table,
)
from tests.ledger.test_msg_ended_recipient_omn21090 import (
    _send as send_message,
)
from tests.ledger.test_msg_ended_recipient_omn21090 import (
    _serve as serve_messages,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_adapter import (
    apply_setting,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_row,
    terminal_row,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_append import (
    database,
    serves,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_second import (
    _memory_serve,
    _send,
    _stamp,
)

__all__ = ["database", "serves"]

pytestmark = pytest.mark.integration


def test_one_open_claim_per_lane_history_whole_rows_and_numbers(serves: Any) -> None:
    ledger = serves("off")
    store = ledger.stores[0]
    first = claim_row("alpha", "first", _stamp(3)) + "\n  details of the first claim"
    other = (
        claim_row("beta", "second", _stamp(2)) + "\n  text | CLAIM | lane=alpha | extra"
    )
    last = terminal_row("alpha", "first", _stamp(1), _stamp(3))
    status = f"{_stamp(4)} | STATUS | lane=alpha | still here"
    rows = (first, other, last, status)
    store.append(uuid4(), len(rows), "\n".join(rows) + "\n")

    # Each store keeps its own order: append order in memory, time then number in the database.
    memory = isinstance(store, InMemoryBusLedgerStore)
    alpha = [(1, first, 3), (3, last, 1)]
    every = [(1, first, 3), (2, other, 2), (3, last, 1)]
    if not memory:
        alpha, every = alpha[::-1], every[::-1]
    facts = store.lane_history(("alpha",))
    assert [(row.ledger_seq, row.text, row.db_time) for row in facts] == [
        (seq, text, datetime.fromisoformat(_stamp(t))) for seq, text, t in alpha
    ]
    assert store.lane_history(()) == ()
    assert store.lane_history(("absent",)) == ()
    both = store.lane_history(("beta", "alpha"))
    assert [(row.ledger_seq, row.text, row.db_time) for row in both] == [
        (seq, text, datetime.fromisoformat(_stamp(t))) for seq, text, t in every
    ]
    if isinstance(store, InMemoryBusLedgerStore):
        assert store.rows_by_seq() == tuple(
            (i, row.partition("\n")[0]) for i, row in enumerate(rows, start=1)
        )
    else:
        for lanes, expected in (
            ((), ()),
            (("alpha",), (last, first)),
            (("beta", "alpha"), (last, other, first)),
        ):
            text = ledger.serves[0]._recipient_rows(EnumLedgerAppendMode.BUS, lanes)
            assert text.encode() == "".join(row + "\n" for row in expected).encode()


def test_one_open_claim_per_lane_history_sqlite_recipient() -> None:
    store = _DatabaseReads()
    handler, _ = serve_messages(store)
    facts = store.lane_history(("done",))
    assert [row.ledger_seq for row in facts] == [0, 1]
    assert facts[0].db_time == datetime(2026, 1, 1, tzinfo=UTC)
    receipt, _ = send_message(handler, "to=done,back")
    assert receipt.status == "accepted"
    assert "recipient check did not run" not in receipt.message
    assert "done ended 2026-01-01T01:00:00Z" in receipt.message


def test_one_open_claim_per_lane_history_database_order_and_ties(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _Table()
    store = _DatabaseReads()
    monkeypatch.setattr(store.database, "_connect", table.connect)
    handler, _ = serve_messages(store)
    # The database clock runs in the opposite order from the stamps in the text.
    earlier = claim_row("alpha", "first", _stamp(4)) + "\n  ordinary continuation"
    later = terminal_row("alpha", "first", _stamp(1), _stamp(4))
    tied = (
        claim_row("beta", "second", _stamp(2)) + "\n  note | CLAIM | lane=alpha | text"
    )
    numbered = claim_row("alpha", "third", _stamp(0))
    table.db.executemany(
        "INSERT INTO work_ledger_rows VALUES (?, ?, ?, ?, ?, ?)",
        [
            (store.database._ledger_id, seq, _stamp(t), kind, lane, text)
            for seq, t, kind, lane, text in (
                (2, 0, "CLAIM", "alpha", numbered),
                (None, 3, "TERMINAL", "alpha", later),
                (None, 3, "CLAIM", "beta", tied),
                (None, 1, "CLAIM", "alpha", earlier),
            )
        ],
    )
    facts = store.lane_history(("alpha", "beta"))
    assert [(row.ledger_seq, row.db_time) for row in facts] == [
        (2, datetime.fromisoformat(_stamp(0))),
        (None, datetime.fromisoformat(_stamp(1))),
        (None, datetime.fromisoformat(_stamp(3))),
        (None, datetime.fromisoformat(_stamp(3))),
    ]
    assert (facts[0].text, facts[1].text) == (numbered, earlier)
    assert Counter(row.text for row in facts[2:4]) == Counter((later, tied))
    text = handler._recipient_rows(EnumLedgerAppendMode.BUS, ("alpha",))
    assert text.encode() == f"{numbered}\n{earlier}\n{later}\n".encode()


def test_one_open_claim_per_lane_history_missing_method_is_a_programming_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "refuse")
    monkeypatch.delattr(type(store), "lane_history")
    with pytest.raises(AttributeError, match="lane_history"):
        _send(handler, claim_row("alpha", "new", _stamp(0)))
    assert store.head == 0


def test_one_open_claim_per_lane_history_one_port() -> None:
    from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
        ProtocolBusLedgerStore,
    )

    for cls in (
        ProtocolBusLedgerStore,
        InMemoryBusLedgerStore,
        type(_DatabaseReads().database),
    ):
        assert not hasattr(cls, "lane_rows")
        assert hasattr(cls, "lane_history")
