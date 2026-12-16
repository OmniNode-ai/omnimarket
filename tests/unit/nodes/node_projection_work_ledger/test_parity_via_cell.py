# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The parity receipt counts the day's rows that do not carry ``via=bus`` (OMN-20544 AC2).

AC2 of the ticket: over one UTC day every row except RULING and OPERATOR-CONSENT carries
``via=bus``, and the day's parity receipt is all zeros. The receipt already names the zeros; this
adds the first half as two cells, so one STATUS row answers both:

* ``no_via=`` -- rows of the day (any type but the two exempt ones) whose last ``via=`` cell is
  missing or does not name the bus. A relay hop (``via=relay:host-b``) followed by the stamp the bus
  put on accept (``via=bus:host-b``) is a bus row: the last cell is the writer's.
* ``exempt_no_via=`` -- the RULING and OPERATOR-CONSENT rows without it, counted apart so the
  ticket's equation (rows without ``via=`` equal the two exempt types' count) can be read off.

Neither cell changes ``exact=``: it stays the phase 1 bar, as ``exact_kinds=`` and ``verb_diff=``
do (OMN-21885).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_projection_work_ledger.parity import compare, receipt_row
from omnimarket.nodes.node_projection_work_ledger.parity_via import (
    bus_via_counts,
    carries_bus_via,
    is_exempt_kind,
)

pytestmark = pytest.mark.unit

DAY = "2026-12-15"
SINCE = datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC)
UNTIL = datetime(2026, 12, 15, 23, 59, 59, tzinfo=UTC)
NOW = datetime(2026, 12, 16, 0, 20, 0, tzinfo=UTC)

BUS_STATUS = "2026-12-15T10:05:00Z | STATUS | lane=alpha | ticket=OMN-1 | via=bus:host-a | progress"
BUS_CLAIM = "2026-12-15T10:00:00Z | CLAIM | lane=alpha | ticket=OMN-1 | repo=omnimarket | est ~1 lane-hours; displaces x; (OMN-1) | via=bus | work"
RELAYED_MSG = "2026-12-15T10:15:00Z | MSG | from=alpha | to=beta | id=2026-12-15T10:15:00Z-alpha | via=relay:host-b | req=r1 | via=bus:host-b | look"
NO_VIA_STATUS = "2026-12-15T10:06:00Z | STATUS | lane=alpha | ticket=OMN-1 | progress"
RELAY_ONLY_MSG = "2026-12-15T10:16:00Z | MSG | from=alpha | to=beta | id=2026-12-15T10:16:00Z-alpha | via=relay:host-b | look"
TEXT_ONLY_STATUS = "2026-12-15T10:07:00Z | STATUS | lane=alpha | ticket=OMN-1 | progress via=bus:host-a in the words"
RULING = '2026-12-15T09:00:00Z | RULING | lane=orch | ticket=OMN-1 | "go" | text'
CONSENT = '2026-12-15T09:01:00Z | OPERATOR-CONSENT | lane=orch | "yes" | APPROVED SCOPE: lab | OUT OF SCOPE: prod | evidence'
YESTERDAY_NO_VIA = (
    "2026-12-14T23:59:00Z | STATUS | lane=alpha | ticket=OMN-1 | progress"
)


def _rid(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cells(row: str) -> dict[str, str]:
    cells = [c.strip() for c in row.split(" | ")]
    return dict(c.split("=", 1) for c in cells[2:] if "=" in c and " " not in c)


def _receipt(file_rows: list[str]) -> str:
    report = compare(
        file_rows=file_rows,
        projection_rows={_rid(r): r[:20] for r in file_rows},
        projection_state={},
        since=SINCE,
        until=UNTIL,
        projection_raw_rows={_rid(r): r for r in file_rows},
    ).model_copy(update=bus_via_counts(file_rows, SINCE, UNTIL))
    return receipt_row(report, DAY, NOW)


@pytest.mark.parametrize(
    ("row", "carries"),
    [
        (BUS_STATUS, True),
        (BUS_CLAIM, True),
        (RELAYED_MSG, True),
        (NO_VIA_STATUS, False),
        (RELAY_ONLY_MSG, False),
        (TEXT_ONLY_STATUS, False),
        (RULING, False),
    ],
)
def test_carries_bus_via_reads_the_last_via_cell_not_the_words(
    row: str, carries: bool
) -> None:
    assert carries_bus_via(row) is carries


def test_the_two_exempt_kinds_are_ruling_and_operator_consent_only() -> None:
    assert is_exempt_kind(RULING)
    assert is_exempt_kind(CONSENT)
    assert not is_exempt_kind(BUS_STATUS)
    assert not is_exempt_kind(NO_VIA_STATUS)


def test_a_day_of_bus_rows_reads_no_via_zero_with_the_exempt_rows_apart() -> None:
    cells = _cells(_receipt([BUS_STATUS, BUS_CLAIM, RELAYED_MSG, RULING, CONSENT]))

    assert cells["no_via"] == "0"
    assert cells["exempt_no_via"] == "2"


def test_rows_without_a_bus_via_are_counted_by_the_receipt() -> None:
    rows = [BUS_STATUS, NO_VIA_STATUS, RELAY_ONLY_MSG, TEXT_ONLY_STATUS, RULING]

    cells = _cells(_receipt(rows))

    assert cells["no_via"] == "3"
    assert cells["exempt_no_via"] == "1"


def test_a_row_outside_the_day_is_not_counted() -> None:
    cells = _cells(_receipt([BUS_STATUS, YESTERDAY_NO_VIA]))

    assert cells["no_via"] == "0"


def test_no_via_does_not_move_exact_the_phase_one_bar() -> None:
    cells = _cells(_receipt([BUS_STATUS, NO_VIA_STATUS]))

    assert cells["no_via"] == "1"
    assert cells["exact"] == "yes"
    assert cells["missing"] == "0"
