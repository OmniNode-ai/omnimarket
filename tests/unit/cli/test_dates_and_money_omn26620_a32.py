# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dates and amounts of money as a person reads them (OMN-26620 AC214).

``onex models list`` said "last test passed 2026-12-24T03:42:10+00:00", which was 09:12 on
the clock of the person who ran the test, and ``onex metering`` wrote a loss as "$-0.1970".

Failure modes, listed before the code:

D1  a time stands in another time zone than the computer's, or as a program writes it
D2  a time that cannot be read makes the whole list fail
D3  a loss reads like an amount with a typing error, on one of the places that show it
D4  what ``--json`` prints for programs changes too
D5  the text needs something that not every system has (``%-d`` is unknown on Windows)
D6  a loss so small that nothing is left of it is written "-$0.0000"
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from omnimarket import pricing
from omnimarket.handlers.shown_values import shown_money, shown_time
from omnimarket.local_deployment.tenant_identity import mint_local_tenant_identity
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.tui_settings import _task_row
from omnimarket.projection import sqlite_metering_summary
from tests.test_omn19977_metering_renders_the_row import _cli, _seed_events
from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _models,
    _Pinned,
    _test_local,
    pinned,
    server,
    state,
)

__all__ = ["pinned", "pytestmark", "server", "state"]

pytestmark = pytest.mark.unit

#: How a program writes a time.
_FOR_PROGRAMS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d")
_READ_AT = datetime(2026, 12, 9, 22, 5, tzinfo=UTC)


@pytest.fixture
def in_india(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The computer's clock is five and a half hours before UTC."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", "Asia/Kolkata")
        time.tzset()
        yield
    time.tzset()


@pytest.fixture
def store(tmp_path: Path) -> Path:
    """One run that cost more than the model it is compared with."""
    path = tmp_path / "delegation.sqlite"
    _seed_events(path, (("a", _READ_AT - timedelta(hours=3), 1000, 100, "0.2"),))
    sqlite_metering_summary.refresh_metering_summary(
        path,
        str(mint_local_tenant_identity(db_path=path).tenant_uuid),
        pricing.resolve_baseline_model(overlay={}, store={}).model,
        _READ_AT,
    )
    return path


def test_ac214_the_list_of_models_says_the_time_of_a_test_on_this_clock(
    server: str, pinned: _Pinned, state: Path, in_india: None
) -> None:
    """D1, D4."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    before = datetime.now().replace(second=0, microsecond=0)
    _test_local(pinned)
    listed = _models("list").output
    after = datetime.now()
    said = re.search(r"last test passed (\d+ \w{3} \d{4}, \d\d:\d\d) \(", listed)
    assert said, listed
    assert before <= datetime.strptime(said[1], "%d %b %Y, %H:%M") <= after
    assert not _FOR_PROGRAMS.search(listed)
    assert _FOR_PROGRAMS.search(_models("list", "--json").output)

    _test_local(pinned, "local-url")
    failed = _models("list").output
    assert re.search(r"last test FAILED \d+ \w{3} \d{4}, \d\d:\d\d on ", failed)


def test_ac214_metering_says_its_times_on_this_clock_and_a_loss_as_minus_dollars(
    store: Path, in_india: None
) -> None:
    """D1, D3, D4."""
    shown = _cli(store).output
    saved = Decimal(json.loads(_cli(store, "--json").output)["savings_usd"])
    assert saved < 0
    assert f"Saved                -${-saved:.4f}" in shown, shown
    assert "$-" not in shown
    assert "10 Dec 2026, 03:35" in shown  # 22:05 UTC, the day before
    assert not _FOR_PROGRAMS.search(shown)
    day = _cli(store, "--day", "2026-12-09").output
    assert "from 9 Dec 2026, 05:30" in day
    assert "to   10 Dec 2026, 05:30" in day
    printed = json.loads(_cli(store, "--json").output)
    assert printed["as_of"] == _READ_AT.isoformat()


def test_ac214_a_row_that_is_too_old_says_so_on_this_clock(
    store: Path, in_india: None
) -> None:
    """D1, D4: a task ran after the numbers were added up."""
    _seed_events(store, (("b", _READ_AT + timedelta(hours=1), 10, 10, "0.1"),))
    shown = _cli(store).stderr
    assert "10 Dec 2026, 04:35" in shown
    assert "10 Dec 2026, 03:35" in shown
    assert not _FOR_PROGRAMS.search(shown), shown
    assert _FOR_PROGRAMS.search(json.loads(_cli(store, "--json").stdout)["reason"])


@pytest.mark.parametrize(
    ("amount", "said"),
    [
        (Decimal("-0.197"), "-$0.1970"),
        (-0.197, "-$0.1970"),
        (Decimal("1234.5"), "$1,234.5000"),
        (Decimal(0), "$0.0000"),
        (Decimal("-0.00001"), "$0.0000"),
        (0.00005, "$0.0001"),
    ],
)
def test_ac214_an_amount_of_money(amount: Decimal | float, said: str) -> None:
    """D3, D6."""
    assert shown_money(amount) == said


def test_ac214_a_loss_of_a_past_task_reads_the_same(in_india: None) -> None:
    """D3: in the list that /resume opens."""
    task = PastTask(
        at=_READ_AT,
        prompt="Explain it",
        answer="It adds.",
        model="model-of-somebody",
        ok=True,
        saved_usd=-0.197,
    )
    row = _task_row(task, 100).plain
    assert "-$0.20" in row, row
    assert "$-" not in row


@pytest.mark.parametrize("stamp", ["", "yesterday", "2026-13-45T99:00"])
def test_ac214_a_time_that_cannot_be_read_stays_as_it_is(stamp: str) -> None:
    """D2."""
    assert shown_time(stamp) == stamp


def test_ac214_the_same_words_on_every_system(in_india: None) -> None:
    """D5: one digit for the ninth, without a format that only some systems know."""
    at = datetime(2026, 12, 9, 3, 5, tzinfo=UTC)
    assert shown_time(at) == shown_time(at.isoformat()) == "9 Dec 2026, 08:35"
