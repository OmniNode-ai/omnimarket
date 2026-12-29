# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28708 -- two cases of the waiting that the command-level checks let through.

A ceiling that is not above zero is refused as a ceiling, not waited on for no time; and a host first heard
during the wait is news even when every host heard before has gone silent.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_unit_wait import (
    effective_wait,
)
from tests.unit.lab_work.waiting_pool import FREE, FULL, SETTING, Pool

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]


@pytest.mark.parametrize(
    ("asked", "ceiling", "seconds"),
    [
        (None, 600, None),
        (0, 600, None),
        (-1, 600, None),
        (100, None, None),
        (100, 0, None),
        (100, -5, None),
        (100, 600, 100),
        (600, 100, 100),
    ],
)
def test_lab_unit_waits_for_a_place_only_under_numbers_above_zero(
    asked: int | None, ceiling: int | None, seconds: int | None
) -> None:
    assert effective_wait(asked, ceiling) == seconds


@pytest.mark.parametrize("stored", [0, -5])
def test_lab_unit_waits_for_a_place_and_says_why_it_does_not(
    stored: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = Pool(monkeypatch, tmp_path)
    pool.settings.document = {SETTING: stored}
    pool.opening("worker-a", FULL)
    done = pool.run()
    assert done.code == 75, done.result.output
    assert "lab-work: not waiting" in done.result.stderr


def test_lab_unit_waits_for_a_place_on_an_unheard_host_while_the_others_are_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = Pool(monkeypatch, tmp_path)
    pool.opening("worker-a", FULL)
    pool.opening("worker-c", FULL)
    pool.every("worker-b", FREE, start=31)
    done = pool.run()
    assert [(s.host, s.at) for s in pool.sent] == [("worker-b", 31)], done.result.output
