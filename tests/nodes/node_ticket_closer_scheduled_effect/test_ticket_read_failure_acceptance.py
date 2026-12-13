# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24138 AC2: a failing ticket read leaves tickets open and says why.

When every ticket read of a run fails, the candidate source reads as unread with
the cause, never as zero examined. One failing read of five still examines four.
Bound by the accepted AC2 item; it runs at the merged fix's parent as the control.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_contract_index import (
    InMemoryContractIndex,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ContractCandidateSource,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
BODY = "- [ ] AC1: it works -- falsifier: a test\n- [ ] AC2: it is shown -- falsifier: a read\n"
FIVE = frozenset({f"OMN-{n}" for n in range(1, 6)})


class Merges:
    def __init__(self, ids: frozenset[str]) -> None:
        self.found = {t: ("/clone", f"sha-{t}") for t in ids}

    def merge_many(self, ticket_ids: Collection[str]) -> dict[str, tuple[str, str]]:
        return {t: self.found[t] for t in ticket_ids if t in self.found}

    def merge(self, ticket_id: str) -> tuple[str, str] | None:
        return self.found.get(ticket_id)


class OpenPrs:
    def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str] | None:
        return frozenset()


class FailingTickets:
    """A reader whose reads fail except for the tickets in `ok`."""

    def __init__(self, ok: frozenset[str] = frozenset()) -> None:
        self.ok = ok
        self.last_failure: str | None = None

    def read(self, ticket_id: str) -> tuple[str, str] | None:
        if ticket_id in self.ok:
            return ("In Review", BODY)
        self.last_failure = "LabRunBusError: no broker"
        return None


def _source(tickets: FailingTickets) -> ContractCandidateSource:
    return ContractCandidateSource(
        contracts=InMemoryContractIndex(FIVE),
        merges=Merges(FIVE),
        tickets=tickets,
        open_prs=OpenPrs(),
        eligible_states=frozenset({"in progress", "in review"}),
        scan_limit=10,
    )


def test_error_all_reads_failing_is_unread_with_the_cause() -> None:
    source = _source(FailingTickets())
    assert source.candidates(NOW, 10) is None
    assert source.ticket_read_failed == 5
    assert source.unread_cause == "ticket_read:LabRunBusError: no broker"


def test_one_failing_read_of_five_still_examines_four() -> None:
    source = _source(FailingTickets(ok=FIVE - {"OMN-3"}))
    found = source.candidates(NOW, 10)
    assert found is not None
    assert len(found) == 4
    assert source.ticket_read_failed == 1
    assert source.unread_cause == ""
