# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two waiting callers and one free place (OMN-28708).

The real ``onex lab-work run`` command, a real ``LabWorkHost`` with its real queue and worker, the in-memory
infra bus between them. Stood in: the work a unit does, the host's machine reading and the settings store. The
host's clock is injected, so a first unit can run "longer than the age limit" without waiting for it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers.operating_limits import LimitsStore
from tests.unit.lab_work.two_callers import Rig

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]


@pytest.fixture
def rig(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operating_limits_store: LimitsStore,
) -> Rig:
    return Rig(monkeypatch, tmp_path, operating_limits_store)


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_lab_unit_waits_for_a_place_taken_first_and_both_callers_run_once(
    rig: Rig, order: tuple[str, str]
) -> None:
    done = rig.run(callers=order, max_units=1, first_runs_past_age=True)

    assert sorted(rig.ran) == ["a", "b"], f"each unit runs exactly once: {rig.ran}"
    assert [done[name].code for name in ("a", "b")] == [0, 0], done
    assert rig.open_reads() == 0


def test_lab_unit_waits_for_a_place_of_two_and_three_callers_all_run_once(
    rig: Rig,
) -> None:
    done = rig.run(callers=("a", "b", "c"), max_units=2, first_runs_past_age=True)

    assert sorted(rig.ran) == ["a", "b", "c"], rig.ran
    assert {out.code for out in done.values()} == {0}, done
