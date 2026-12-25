# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The writer's default login source reads the declared settings store; these tests fake it and hold no file."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_work_ledger_parity_receipt_effect import (
    runtime_parity_receipt,
)
from omnimarket.nodes.node_work_ledger_parity_receipt_effect.handlers import (
    handler_parity_receipt,
)
from tests.nodes.node_work_ledger_parity_receipt_effect.support import (
    FakeDayRows,
    dsn_source,
)


@pytest.fixture(autouse=True)
def _fake_login_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handler_parity_receipt, "StoreDsnSource", dsn_source)
    monkeypatch.setattr(runtime_parity_receipt, "LiveDayRows", FakeDayRows)
