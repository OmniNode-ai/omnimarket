# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The floor counts workers: an install probe running on a lab host is no worker (OMN-28116).

A probe still holds a place on its host, so the ceiling counts it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_lane_fill_tick_effect.test_floor_topup_omn28003 import _Rows
from tests.nodes.node_lane_fill_tick_effect.test_lane_fill_tick import (
    T0,
    _one_at_a_time,
)

pytestmark = pytest.mark.unit

# A probe the pass's claims name, and one known only by the run id a host reported.
PROBES = (
    "install-probe-20261225T214212287069",
    "rlane-install-probe-20261225T213940740171-8fba87",
)


@pytest.fixture(autouse=True)
def _ordered(monkeypatch: pytest.MonkeyPatch) -> None:
    _one_at_a_time(monkeypatch)


def test_install_probes_do_not_fill_the_floor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lab = _Rows(tmp_path)
    lab.live = ("a", "b", *PROBES)
    kept = lab.tick(T0, floor=3, ceiling=5)
    assert (kept["running"], kept["not_workers"], kept["room"], kept["placed"]) == (
        2,
        2,
        1,
        1,
    )
    assert " running=2 " in capsys.readouterr().out


def test_install_probes_still_count_against_the_ceiling(tmp_path: Path) -> None:
    lab = _Rows(tmp_path)
    lab.live = ("a", "b", "c", *PROBES)
    kept = lab.tick(T0, floor=5, ceiling=5)
    assert (kept["running"], kept["room"], kept["placed"]) == (3, 0, 0)
