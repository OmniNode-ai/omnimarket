# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""On a machine that declares a secret store, every key is read from the store by reference (OMN-21148).

Lab lanes on three hosts carried ``delegation_reason=route-refused:credential_absent`` because a
stale ``cred_localinstall_openrouter_<id>`` row in the host-local delegation database replaced the
rung's ``llm.openrouter.api_key`` reference, and the store holds no value under that tenant ref.
The operator's ruling (2026-12-10): keys live only in the store. So on a machine whose overlay names
a store, the host-local credential table is not a source: a local row is never routed and never
answers a reference, a store miss refuses naming the store reference, and nothing writes a new key
to the machine. A machine with no ``secret_store`` block (a customer laptop) keeps its own database
as its store, unchanged. Every value here is a placeholder, never a real key.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.handlers.routing.local_byok_route import (
    registered_byok_routes,
    substitute_any_registered_byok_route,
    substitute_local_byok_route,
)
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    register_local_byok_credential,
)
from omnimarket.inference.secret_store_resolver import resolve_api_key_async
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretResolutionError,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
)
from omnimarket.nodes.node_secret_store_effect.handlers import handler_secret_store
from omnimarket.nodes.node_secret_store_effect.handlers.delegation_key_store import (
    machine_store_declared,
    node_reference_for,
)

pytestmark = pytest.mark.unit

_STORE_REF = "llm.openrouter.api_key"
_IDENTITY_FILE = ".onex-test-identity.env"


class _StoreHolding:
    """The declared store: answers only the keys it holds, and records every read."""

    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.read: list[str] = []

    async def get_secret(self, key: str) -> str | None:
        # The node reads a declared reference under its contract folder; the key is the last segment.
        self.read.append(key)
        return self.values.get(key.rsplit("/", 1)[-1])

    async def set_secret(self, key: str, value: str) -> bool:
        return False

    async def delete_secret(self, key: str) -> bool:
        return False

    async def list_keys(self, prefix: str | None = None) -> list[str]:
        return list(self.values)

    async def health_check(self) -> bool:
        return True

    async def close(self, timeout_seconds: float | None = None) -> None:
        return None


def _declare_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _StoreHolding:
    """Give this machine an overlay that names a store, as each lab host's does."""
    onex_home = tmp_path / "declared-onex-home"
    onex_home.mkdir()
    (onex_home / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "secret_store": {
                    "provider": "infisical",
                    "address": "https://secrets.example.test",
                    "project_id": "00000000-0000-0000-0000-000000000001",
                    "environment": "dev",
                    "client_id_ref": "TEST_CLIENT_ID",
                    "client_secret_ref": "TEST_CLIENT_SECRET",
                    "identity_file": _IDENTITY_FILE,
                }
            }
        ),
        encoding="utf-8",
    )
    identity = Path.home() / _IDENTITY_FILE
    identity.write_text(
        "TEST_CLIENT_ID=placeholder-id\nTEST_CLIENT_SECRET=placeholder-secret\n",
        encoding="utf-8",
    )
    identity.chmod(0o600)
    monkeypatch.setattr(
        "omnibase_infra.doctor.delegation_doctor_support.default_onex_home",
        lambda: onex_home,
    )
    store = _StoreHolding({})

    def store_for(_overlay: ModelSecretStoreOverlay, **_kwargs: Any) -> Any:
        return store

    monkeypatch.setattr(handler_secret_store, "secret_store_for", store_for)
    return store


def _house_rung() -> ModelResolvedDelegationBackend:
    return ModelResolvedDelegationBackend(
        backend_id="cloud-openrouter",
        model_id="placeholder/model",
        endpoint_ref="https://openrouter.ai/api/v1/chat/completions",
        tier="cheap_cloud",
        max_tokens=4096,
        timeout_ms=30000,
        secret_ref=_STORE_REF,
    )


def test_a_machine_with_a_store_block_declares_a_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert machine_store_declared() is False
    _declare_store(monkeypatch, tmp_path)
    assert machine_store_declared() is True


def test_stale_local_row_is_ignored_on_a_store_machine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = tmp_path / "delegation.sqlite"
    stale = register_local_byok_credential("openrouter", "placeholder-key", db_path=db)
    _declare_store(monkeypatch, tmp_path)

    routed = substitute_local_byok_route(_house_rung(), db_path=db)

    # The rung keeps the store's reference whether or not the store answers it today.
    assert routed.secret_ref == _STORE_REF
    assert routed.backend_id == "cloud-openrouter"
    assert "host-local credential row is not a source" in caplog.text
    assert stale not in caplog.text
    assert substitute_any_registered_byok_route(_house_rung(), db_path=db) == (
        _house_rung()
    )


def test_registered_tier_never_holds_a_local_row_on_a_store_machine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = tmp_path / "delegation.sqlite"
    register_local_byok_credential("openrouter", "placeholder-key", db_path=db)
    _declare_store(monkeypatch, tmp_path)
    for route in registered_byok_routes(db_path=db):
        assert not (route.secret_ref or "").startswith("cred_localinstall_")


def test_store_miss_refuses_naming_the_store_reference_and_never_reads_the_local_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = _declare_store(monkeypatch, tmp_path)
    # A stale copy of the same reference on this machine must not answer.
    asyncio.run(
        LocalByokCredentialStore().set_secret(_STORE_REF, "placeholder-local-copy")
    )

    with pytest.raises(SecretResolutionError) as refused:
        asyncio.run(resolve_api_key_async(_STORE_REF))

    message = str(refused.value)
    assert str(node_reference_for(_STORE_REF)) in message
    assert "placeholder-local-copy" not in message
    assert "onex secret set" not in message
    assert len(store.read) == 1
    assert store.read[0].endswith(f"/{_STORE_REF}")


def test_store_answer_is_the_value_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = _declare_store(monkeypatch, tmp_path)
    store.values[_STORE_REF] = "placeholder-store-value"
    asyncio.run(
        LocalByokCredentialStore().set_secret(_STORE_REF, "placeholder-local-copy")
    )
    resolved = asyncio.run(resolve_api_key_async(_STORE_REF))
    assert resolved is not None
    assert resolved.get_secret_value() == "placeholder-store-value"


def test_no_key_is_written_to_a_store_machine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _declare_store(monkeypatch, tmp_path)
    with pytest.raises(model_keys.ModelKeyRefusedError) as refused:
        model_keys.store_key(
            _STORE_REF, "placeholder-key", force=True, model_option="placeholder/model"
        )
    assert str(node_reference_for(_STORE_REF)) in str(refused.value)
    assert asyncio.run(LocalByokCredentialStore().get_secret(_STORE_REF)) is None


def test_local_row_still_routes_on_a_machine_whose_store_is_its_own_database(
    tmp_path: Path,
) -> None:
    db = tmp_path / "delegation.sqlite"
    own = register_local_byok_credential("openrouter", "placeholder-key", db_path=db)
    routed = substitute_local_byok_route(_house_rung(), db_path=db)
    assert routed.secret_ref == own
