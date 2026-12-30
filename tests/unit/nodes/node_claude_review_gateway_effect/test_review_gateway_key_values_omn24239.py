# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway asks the declared store, not the host table, whether a key has a value (OMN-24239)."""

from __future__ import annotations

import pytest

from omnimarket.handlers.routing import gateway_key_values as module
from omnimarket.nodes.node_secret_store_effect.handlers.delegation_key_store import (
    NodeSecretStore,
)

pytestmark = pytest.mark.unit


class _HostTable:
    async def get_secret(self, key: str) -> str | None:
        return None


def test_a_machine_with_a_declared_store_reads_keys_from_that_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "machine_store_declared", lambda: True)
    assert isinstance(module.gateway_key_values(_HostTable()), NodeSecretStore)


def test_a_machine_with_no_declared_store_keeps_the_host_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _HostTable()
    monkeypatch.setattr(module, "machine_store_declared", lambda: False)
    assert module.gateway_key_values(table) is table
