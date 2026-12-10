# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab token pool resolves each Claude token by store reference (OMN-27130).

A store miss refuses by name; the host's local credential table is never read as a fallback.
Every token here is fake, assembled at run time.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    SECRET_REF_PREFIX,
    ClaudeTokenPoolRefusedError,
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 10, 5, 0, tzinfo=UTC)


def fake_token(seed: str) -> str:
    return "sk-ant-" + "oat01-" + (seed * 64)[:96]


class MemoryStore:
    """A store keyed by reference: stands in for the secret store, records every key read."""

    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.reads: list[str] = []

    async def get_secret(self, key: str) -> str | None:
        self.reads.append(key)
        return self.values.get(key)

    async def set_secret(self, key: str, value: str) -> bool:
        raise RuntimeError("read-only")


def _handler(tmp_path: Path, local: LocalByokCredentialStore, store: MemoryStore):
    return HandlerClaudeTokenPool(
        store=local,
        token_store=store,  # type: ignore[arg-type]
        status_path=tmp_path / "cache" / "pool.json",
        host="h201",
        now=lambda: NOW,
    )


def _seed_pool(handler: HandlerClaudeTokenPool, label: str) -> None:
    handler._pool_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "label": label,
        "fingerprint": "ab",
        "added_at": "2026-12-01T00:00:00Z",
        "until": None,
        "revoked_at": None,
        "limited_at": None,
    }
    handler._pool_path.write_text(
        json.dumps({"tokens": [entry], "current": None}) + "\n"
    )


def test_token_pool_reads_store_resolves_by_reference(tmp_path: Path) -> None:
    local = LocalByokCredentialStore(db_path=tmp_path / "store" / "e.sqlite")
    store = MemoryStore({SECRET_REF_PREFIX + "a": fake_token("a")})
    handler = _handler(tmp_path, local, store)
    _seed_pool(handler, "a")
    result = handler.handle(ModelClaudeTokenPoolRequest(operation="resolve"))
    assert result.token is not None
    assert result.token.get_secret_value() == fake_token("a")
    assert store.reads == [SECRET_REF_PREFIX + "a"]


def test_token_pool_reads_store_miss_refuses_by_name_without_local_fallback(
    tmp_path: Path,
) -> None:
    local = LocalByokCredentialStore(db_path=tmp_path / "store" / "e.sqlite")
    asyncio.run(local.set_secret(SECRET_REF_PREFIX + "a", fake_token("a")))
    store = MemoryStore({})
    handler = _handler(tmp_path, local, store)
    _seed_pool(handler, "a")
    with pytest.raises(ClaudeTokenPoolRefusedError) as refused:
        handler.handle(ModelClaudeTokenPoolRequest(operation="resolve"))
    assert SECRET_REF_PREFIX + "a" in str(refused.value)
    assert fake_token("a") not in str(refused.value)
