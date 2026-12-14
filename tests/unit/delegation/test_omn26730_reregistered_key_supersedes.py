# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A re-registered own key replaces the key it was registered over (OMN-26730).

The dev proof tenant registered its OpenRouter key with the model
``qwen/qwen3.8-27b`` on 2026-11-30 while its earlier registrations, made under
the same name with ``qwen/qwen3-coder``, were still live. The pool spread the
tenant's delegations over every live key by a hash of the correlation id, so
the receipt of run 460a2bff-6fb6-4279-bc99-c5e7d321f114 named
``qwen/qwen3-coder``, a model the customer no longer chose.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    TENANT_CREDENTIALS_TABLE,
    _select_pool_secret_ref,
)

pytestmark = pytest.mark.unit

_TENANT = "8044e4eb-0e41-4f94-ad61-ab63064f4198"
_NOW = datetime(2026, 11, 30, 21, 41, tzinfo=UTC)


class _Catalog:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def query(
        self, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        if table != TENANT_CREDENTIALS_TABLE:
            return []
        return [
            dict(r)
            for r in self._rows
            if all(r.get(k) == v for k, v in (filters or {}).items())
        ]


def _row(ref: str, name: str, created_at: datetime | str) -> dict[str, Any]:
    return {
        "api_key_ref": ref,
        "tenant_id": _TENANT,
        "provider": "openrouter",
        "name": name,
        "created_at": created_at,
        "revoked_at": None,
        "expires_at": None,
        "bound_host": None,
    }


def _choose(rows: list[dict[str, Any]], correlation: str) -> str | None:
    return _select_pool_secret_ref(
        _Catalog(rows),
        tenant_id=_TENANT,
        provider="openrouter",
        overlay_secret_ref=None,
        selector_key=correlation,
        now=_NOW,
    )


_OLD_A = _row("ref-old-a", "openrouter", datetime(2026, 11, 27, 1, 8, tzinfo=UTC))
_OLD_B = _row("ref-old-b", "openrouter", "2026-11-27T05:40:00+00:00")
_NEW = _row("ref-new", "openrouter", datetime(2026, 11, 30, 21, 40, tzinfo=UTC))


def test_every_request_runs_on_the_newest_key_of_the_same_name() -> None:
    chosen = {_choose([_OLD_A, _OLD_B, _NEW], f"corr-{n}") for n in range(64)}
    assert chosen == {"ref-new"}


def test_a_key_of_another_name_stays_in_the_pool() -> None:
    other = _row("ref-other", "second-account", datetime(2026, 11, 1, tzinfo=UTC))
    chosen = {_choose([_OLD_A, _NEW, other], f"corr-{n}") for n in range(64)}
    assert chosen == {"ref-new", "ref-other"}


def test_a_revoked_newest_key_lets_the_older_live_key_answer() -> None:
    gone = dict(_NEW, revoked_at=datetime(2026, 11, 30, 21, 45, tzinfo=UTC))
    assert {_choose([_OLD_A, gone], f"corr-{n}") for n in range(16)} == {"ref-old-a"}
