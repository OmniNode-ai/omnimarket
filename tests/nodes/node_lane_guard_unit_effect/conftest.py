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
    store.records["lane_guard_memory_limits"] = {
        "hosts": {
            socket.gethostname().split(".", 1)[0]: {
                "default_mem_bytes": 8 * 1024**3,
                "max_mem_bytes": 32 * 1024**3,
                "hostnames": [],
            }
        }
    }
    monkeypatch.setattr(operating_limits, "_process_store", lambda: store)
