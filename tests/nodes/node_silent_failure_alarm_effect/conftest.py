# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers.fake_alarm_ledger import (
    install_alarm_ledger,
    install_child_ledger,
)


@pytest.fixture(autouse=True)
def alarm_ledger_on_file(monkeypatch: pytest.MonkeyPatch) -> None:
    install_alarm_ledger(monkeypatch)


@pytest.fixture(autouse=True)
def child_ledger_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The file the detached dispatch child's STATUS rows land in, and the lane-brief environment it needs."""
    return install_child_ledger(monkeypatch, tmp_path)
