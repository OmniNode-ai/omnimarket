# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host-local ``cred_localinstall_`` row never shadows a store-declared reference (OMN-21148).

Lab lanes on two hosts carried ``delegation_reason=route-refused:credential_absent`` because a
stale ``cred_localinstall_openrouter_<id>`` row in the host-local delegation database replaced the
rung's ``llm.openrouter.api_key`` reference, and the store holds no value under the tenant ref.
Rows here are placeholders: no real key value.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.handlers.routing.local_byok_route import substitute_local_byok_route
from omnimarket.inference.local_byok_credential_adapter import (
    register_local_byok_credential,
)
from omnimarket.inference.secret_store_resolver import injected_secret_store

pytestmark = pytest.mark.unit

_STORE_REF = "llm.openrouter.api_key"


class _DictStore:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    async def get_secret(self, key: str) -> str | None:
        return self._values.get(key)

    async def set_secret(self, key: str, value: str) -> bool:
        return False

    async def delete_secret(self, key: str) -> bool:
        return False

    async def list_keys(self, prefix: str | None = None) -> list[str]:
        return list(self._values)

    async def health_check(self) -> bool:
        return True

    async def close(self, timeout_seconds: float | None = None) -> None:
        return None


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


def test_stale_local_row_is_ignored_when_the_store_declares_the_reference(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = tmp_path / "delegation.sqlite"
    stale = register_local_byok_credential("openrouter", "placeholder-key", db_path=db)
    with injected_secret_store(_DictStore({_STORE_REF: "placeholder-store-value"})):
        routed = substitute_local_byok_route(_house_rung(), db_path=db)
    assert routed.secret_ref == _STORE_REF
    assert routed.backend_id == "cloud-openrouter"
    assert stale in caplog.text


def test_local_row_still_routes_when_the_store_declares_nothing(
    tmp_path: Path,
) -> None:
    db = tmp_path / "delegation.sqlite"
    own = register_local_byok_credential("openrouter", "placeholder-key", db_path=db)
    with injected_secret_store(_DictStore({})):
        routed = substitute_local_byok_route(_house_rung(), db_path=db)
    assert routed.secret_ref == own
