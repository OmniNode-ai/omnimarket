# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No test of this node reaches the ledger: a lane or CI host may declare the append command the daily tick reads."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_ledger_append_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_LEDGER_BUS_APPEND_COMMAND", raising=False)
