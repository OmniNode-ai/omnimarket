# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""On a store machine the declared store's own refs are what is set up and what routes (OMN-21148).

The host-local table is empty by ruling on a machine that declares a store, so the listing and the
in-process own-key route read the store's ``/tenant-inference-credentials`` folder (names only),
filtered to ``cred_localinstall_<provider>_`` refs. Nothing is written locally. Placeholders only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.routing.local_byok_route import (
    substitute_any_registered_byok_route,
    substitute_local_byok_route,
)
from omnimarket.inference.local_byok_credential_adapter import (
    registered_local_byok_providers,
    resolve_local_byok_credential_ref,
)
from omnimarket.nodes.node_model_setup_effect import credential_read_adapter
from tests.unit.delegation import test_omn21148_local_row_never_shadows_store_ref as fx

pytestmark = pytest.mark.unit

_REF = "cred_localinstall_openrouter_0123456789abcdef0123456789abcdef"


class _ListingStore(fx._StoreHolding):
    async def list_keys(self, prefix: str | None = None) -> list[str]:
        return [f"{(prefix or '').rstrip('/')}/{name}" for name in self.values]


def _declared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, names: list[str]
) -> None:
    fx._declare_store(monkeypatch, tmp_path)
    store = _ListingStore(dict.fromkeys(names, "placeholder"))

    def store_for(_overlay: Any, **_kwargs: Any) -> Any:
        return store

    monkeypatch.setattr(fx.handler_secret_store, "secret_store_for", store_for)


def test_store_ref_lists_provider_set_up_and_routes_with_empty_local_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = tmp_path / "delegation.sqlite"
    _declared(monkeypatch, tmp_path, [_REF, "cred_other_openrouter_ab", "unrelated"])

    assert credential_read_adapter.registered_providers(db_path=db) == ("openrouter",)
    assert registered_local_byok_providers(db_path=db) == ("openrouter",)
    assert resolve_local_byok_credential_ref("openrouter", db_path=db) == _REF
    routed = substitute_local_byok_route(fx._house_rung(), db_path=db)
    assert routed.secret_ref == _REF
    assert not (routed.secret_ref or "").startswith("llm.")
    assert not db.exists()
    assert (
        substitute_any_registered_byok_route(fx._house_rung(), db_path=db).secret_ref
        == _REF
    )


def test_empty_store_lists_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = tmp_path / "delegation.sqlite"
    _declared(monkeypatch, tmp_path, [])
    assert credential_read_adapter.registered_providers(db_path=db) == ()
    assert registered_local_byok_providers(db_path=db) == ()
    assert resolve_local_byok_credential_ref("openrouter", db_path=db) is None
    assert substitute_local_byok_route(fx._house_rung(), db_path=db) == fx._house_rung()


def test_no_declared_store_keeps_the_local_table(tmp_path: Path) -> None:
    from omnimarket.inference.local_byok_credential_adapter import (
        register_local_byok_credential,
    )

    db = tmp_path / "delegation.sqlite"
    own = register_local_byok_credential("openrouter", "placeholder-key", db_path=db)
    assert credential_read_adapter.registered_providers(db_path=db) == ("openrouter",)
    assert resolve_local_byok_credential_ref("openrouter", db_path=db) == own
