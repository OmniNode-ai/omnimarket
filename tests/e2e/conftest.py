# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26706: the operator command surface for every test in this folder."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _operator_surface(operator_command_surface: None) -> None:
    """OMN-26706: the tests in this folder drive the operator commands (``onex setup``, ``onex models``)."""
