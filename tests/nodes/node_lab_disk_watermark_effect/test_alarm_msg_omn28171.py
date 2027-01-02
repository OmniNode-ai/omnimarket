# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk alarm reaches its owner, and a new drop alarms after the earlier one cleared (OMN-28171).

The alarm was a FRICTION row, which no lane's inbox reads, and a second fall on a volume inside the quiet hours of the
first was silent.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    DiskFault,
    alarm_row,
    load_disk_alarm,
)
from tests.nodes.node_lab_disk_watermark_effect.test_sudden_drop_omn28171 import (
    _DROP,
    _Host,
)

pytestmark = pytest.mark.unit

_LEDGER = min(grammar.GOVERNED_LEDGER_NAMES)
_STAMP = "2026-12-21T11:00:00Z"


def _rows(*pairs: tuple[str, str]) -> str:
    declared = load_disk_alarm()
    return "".join(
        alarm_row(declared, host, DiskFault(key, f"{key} on {host}"), _STAMP) + "\n"
        for host, key in pairs
    )


def test_disk_alarm_is_a_message_to_its_owner() -> None:
    declared = load_disk_alarm()
    row = grammar.parse_row(_rows(("pool-a", "mark:/")).strip())
    assert row is not None
    assert row.row_type == "MSG"
    assert row.token("to") == declared.owner
    sender = row.token("from")
    assert sender is not None
    assert sender.startswith(f"{declared.lane}.pool-a.")
    assert row.token("id") == f"{_STAMP}-{sender}"


def test_disk_alarm_messages_of_one_second_are_all_accepted_by_the_ledger() -> None:
    payload = _rows(
        ("pool-a", "mark:/"),
        ("pool-a", "mark:/data"),
        ("pool-a", "cleanup:x.service"),
        ("pool-b", "mark:/"),
    )
    assert grammar.refusal_for_payload(payload, _LEDGER) is None
    assert grammar.refusal_for_state(payload, "", _LEDGER) is None


def test_a_new_drop_alarms_after_the_earlier_one_cleared(tmp_path: Path) -> None:
    host = _Host(tmp_path, **_DROP)
    for used in (500, 505, 515, 535):
        host.tick(used)
    assert len(host.appender.rows) == 1
    host.tick(505)  # the space came back: the first drop is over
    (again,) = host.tick(540).disk_alarms
    assert again.key == "drop:/"
    assert again.written
    assert len(host.appender.rows) == 2


def test_a_new_drop_alarms_after_the_window_of_the_earlier_one_passed(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path, **_DROP)
    for used in (500, 505, 515, 535):
        host.tick(used)
    host.at += timedelta(hours=1)
    assert host.tick(535).disk_alarms == ()  # no fall inside the window any more
    (again,) = host.tick(570).disk_alarms
    assert again.written
    assert len(host.appender.rows) == 2


def test_one_drop_wavering_around_its_declared_size_stays_one_message(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path, **_DROP)
    for used in (500, 505, 515, 535, 529, 531, 528, 532):
        host.tick(used)
    assert len(host.appender.rows) == 1
