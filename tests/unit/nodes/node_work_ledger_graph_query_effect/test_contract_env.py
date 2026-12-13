# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The query effect reads its environment by the names its own contract declares."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_work_ledger_graph_query_effect.handlers.contract_env import (
    read_declared_env,
)


def test_declared_variable_is_read_by_the_contract_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORK_LEDGER_VECTOR_INDEX_PATH", "/tmp/index.sqlite")
    assert read_declared_env("WORK_LEDGER_VECTOR_INDEX_PATH") == "/tmp/index.sqlite"


def test_unset_declared_variable_reads_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_STATE_DIR", raising=False)
    assert read_declared_env("ONEX_STATE_DIR") is None


def test_undeclared_key_is_refused() -> None:
    with pytest.raises(KeyError):
        read_declared_env("NOT_IN_THE_CONTRACT")
