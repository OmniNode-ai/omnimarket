# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded host-unreadable rows of 2026-11-24 and a control row of a truly down host."""

import json
from pathlib import Path

import pytest

from omnimarket.models.model_host_unreadable import ModelHostUnreadableRow

FIXTURE = Path(__file__).parent / "fixtures" / "rows_2026-11-24.json"


@pytest.fixture(scope="module")
def recorded() -> tuple[ModelHostUnreadableRow, ...]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return tuple(ModelHostUnreadableRow(**r) for r in data["recorded"])


@pytest.fixture(scope="module")
def control() -> ModelHostUnreadableRow:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return ModelHostUnreadableRow(**data["control"])
