# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit's run limit sits above the longest run measured on it with the margin its basis states (OMN-28047).

Each row is a measurement read from the journals of the lab hosts: the longest finished run, the count of finished runs, the margin,
and the limit that follows. A run that finished within 10 percent of the limit that cut other runs shows the limit and not the need,
so its margin is 1.5; an uncensored maximum takes 1.25.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

UNITS_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_host_installer_registry_units/contract.yaml"
)

# unit: (longest finished run in seconds, finished runs read, margin, window read)
MEASURED = {
    "lane-host-pool-snapshot-systemd": (
        43.95,
        2334,
        1.25,
        "two lab hosts, journals 2026-12-20T15:00Z to 2026-12-21T13:00Z, after the load that ended 352 runs on the former 50 s limit",
    ),
}


@pytest.mark.parametrize("unit", sorted(MEASURED))
def test_run_limit_basis(unit: str) -> None:
    longest, runs, margin, _window = MEASURED[unit]
    assert runs >= 20
    limit = yaml.safe_load(UNITS_CONTRACT.read_text())["units"][unit]["schedule"][
        "run_timeout_s"
    ]
    assert limit >= math.ceil(longest * margin), (
        f"{unit} limits a run to {limit} s, under the longest measured run {longest} s with margin {margin}"
    )
