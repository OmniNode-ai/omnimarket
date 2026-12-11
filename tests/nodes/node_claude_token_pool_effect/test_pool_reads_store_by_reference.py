# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""On a machine whose overlay names a secret store, the pool reads each token from it by reference (OMN-21148).

Keys live only in the store (RULING 2026-12-10T02:37:10Z): the host-local credential table holds no
pool token on such a machine. ``resolve`` and ``export`` read the label's store reference
(``secret://onex/claude_oauth/<label>``); a store miss refuses naming that reference although a
local copy exists; ``add`` stores nothing locally. A machine with no store block keeps its table.
Every token is fake; labels only.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import SecretStr

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.nodes.node_claude_token_pool_effect.handlers.adapter_pool_token_reader import (
    PoolTokenStoreReader,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    ClaudeTokenPoolRefusedError,
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    _load_namespaces,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_secret_store_effect/contract.yaml"
)


class FakeReader:
    """A declared store: answers by reference, never by a local row."""

    def __init__(self, held: dict[str, str], declared: bool = True) -> None:
        self.held = held
        self._declared = declared
        self.read: list[str] = []

    def declared(self) -> bool:
        return self._declared

    def reference(self, label: str) -> str:
        return f"secret://onex/claude_oauth/{label}"

    async def get(self, label: str) -> str | None:
        self.read.append(label)
        return self.held.get(label)


def pool(tmp: Path, reader: FakeReader) -> HandlerClaudeTokenPool:
    return HandlerClaudeTokenPool(
        store=LocalByokCredentialStore(db_path=tmp / "store" / "e.sqlite"),
        token_reader=reader,
        status_path=tmp / "cache" / "claude-token-pool.json",
        host="host-a",
    )


def add_local(handler: HandlerClaudeTokenPool, label: str, token: str) -> None:
    """Seed the pool file and the local table the way an older install left them."""
    handler._token_reader, saved = None, handler._token_reader
    try:
        handler.handle(
            ModelClaudeTokenPoolRequest(
                operation="add", label=label, setup_token_output=SecretStr(token)
            )
        )
    finally:
        handler._token_reader = saved


def req(operation: str, label: str | None = None, **extra: object):
    return ModelClaudeTokenPoolRequest(operation=operation, label=label, **extra)


def test_resolve_hands_out_the_token_the_store_holds_not_the_local_copy(
    tmp_path: Path,
) -> None:
    reader = FakeReader({"acct-a": "sk-ant-oat01-" + "s" * 40})
    handler = pool(tmp_path, reader)
    add_local(handler, "acct-a", "sk-ant-oat01-" + "l" * 40)
    result = handler.handle(req("resolve"))
    assert result.chosen == "acct-a"
    assert reader.read == ["acct-a"]
    assert handler.secret("acct-a") == SecretStr("sk-ant-oat01-" + "s" * 40)


def test_a_store_miss_refuses_naming_the_store_reference_although_a_local_copy_exists(
    tmp_path: Path,
) -> None:
    reader = FakeReader({})
    handler = pool(tmp_path, reader)
    add_local(handler, "acct-a", "sk-ant-oat01-" + "l" * 40)
    with pytest.raises(ClaudeTokenPoolRefusedError) as refusal:
        handler.handle(req("resolve"))
    assert "secret://onex/claude_oauth/acct-a" in str(refusal.value)
    assert "l" * 40 not in str(refusal.value)


def test_export_of_a_store_miss_names_the_store_reference(tmp_path: Path) -> None:
    handler = pool(tmp_path, FakeReader({}))
    add_local(handler, "acct-a", "sk-ant-oat01-" + "l" * 40)
    with pytest.raises(
        ClaudeTokenPoolRefusedError, match="secret://onex/claude_oauth/acct-a"
    ):
        handler.handle(req("export", "acct-a"))


def test_add_on_a_declared_store_machine_stores_nothing_locally(tmp_path: Path) -> None:
    handler = pool(tmp_path, FakeReader({}))
    with pytest.raises(
        ClaudeTokenPoolRefusedError, match="secret://onex/claude_oauth/acct-a"
    ):
        handler.handle(
            req(
                "add",
                "acct-a",
                setup_token_output=SecretStr("sk-ant-oat01-" + "l" * 40),
            )
        )
    assert asyncio.run(handler._store.get_secret("lab.claude-oauth.acct-a")) is None


def test_a_machine_with_no_declared_store_keeps_its_local_table(tmp_path: Path) -> None:
    """Negative control: with no store block the pool reads its own table, as before."""
    reader = FakeReader({}, declared=False)
    handler = pool(tmp_path, reader)
    add_local(handler, "acct-a", "sk-ant-oat01-" + "l" * 40)
    assert handler.handle(req("resolve")).chosen == "acct-a"
    assert reader.read == []


def test_the_contract_declares_the_claude_oauth_namespace() -> None:
    namespace = _load_namespaces(_CONTRACT)["claude_oauth"]
    assert namespace.folder == "/claude-oauth-tokens"
    assert namespace.key_template.format(name="acct-a") == "acct-a"


def test_the_real_reader_names_the_reference_of_a_label() -> None:
    assert (
        PoolTokenStoreReader().reference("acct-a")
        == "secret://onex/claude_oauth/acct-a"
    )
