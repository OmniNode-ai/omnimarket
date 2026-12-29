# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A settings store holding this host's lane memory limits, the test's own values (OMN-20199)."""

import socket

import pytest

from omnimarket.handlers import operating_limits
from tests.helpers.operating_limits import LimitsStore


@pytest.fixture(autouse=True)
def stored_lane_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    store = LimitsStore()
    row = {
        "default_mem_bytes": 8 * 1024**3,
        "max_mem_bytes": 32 * 1024**3,
        "hostnames": [],
        "cpu_pct": 400,
    }
    # This host, and the names the host cap tests give a start.
    names = (socket.gethostname().split(".", 1)[0], "h", "local-row")
    store.records["lane_guard_memory_limits"] = {"hosts": dict.fromkeys(names, row)}
    monkeypatch.setattr(operating_limits, "_process_store", lambda: store)
