# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Negative control: a status lookup that ignores the identity echoes.

Load it to replace the real echo check for a whole run::

    uv run pytest -p tests.mcp_uncertain_delivery_broken_echo_plugin \
        tests/test_golden_chain_mcp_uncertain_delivery_recovery.py

The wrong-identity cases must fail under it. If they pass, the tests cannot
see the defect.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_mcp_uncertain_delivery_recovery_effect.handlers import (
    handler_mcp_uncertain_delivery_recovery as recovery,
)


def naive_echo_mismatch(*_args: object, **_identity: object) -> None:
    return None


def pytest_configure(config: pytest.Config) -> None:
    recovery.echo_mismatch = naive_echo_mismatch
