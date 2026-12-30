# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC10: the workspace number saved with a Claude key goes with that key.

What can go wrong, written down before the code:

1. Another key is chosen than before, because the number is read on the way.
2. The number of one key is sent with another key of the same company.
3. A key without a number, a revoked key or a provider without workspaces sends one.
4. A store that cannot be read, or has no such column yet, ends the task.
5. The number shows in a log or in an error.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.delegation.wire import ModelRoutingIntent

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer import routing_intent_decider
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_routing_intent import (
    HandlerRoutingIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    apply_credential_registered,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.routing.tenant_overlay_resolver import (
    BYOK_ALL_TASK_TYPES,
    TENANT_CREDENTIALS_TABLE,
    TENANT_OVERLAY_TABLE,
    ProtocolTenantOverlayReader,
)
from tests.unit.delegation.provider_stand_in import (
    TASK,
    TENANT,
    StandIn,
    every_provider_is_here,
    from_the_cloud,
    row_url,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

RECEIPT = (
    Path(__file__).parents[2]
    / "fixtures/receipts/provider_request_fields_2026_12_30.json"
)
MODEL = next(
    sent["model"]
    for sent in json.loads(RECEIPT.read_text(encoding="utf-8"))["requests_before"][
        "requests"
    ]
    if sent["provider"] == "anthropic"
)
HEADER = "anthropic-workspace-id"
NOW = datetime(2026, 12, 30, tzinfo=UTC)
#: Key, workspace, and whether it was revoked or has run out.
KEYS = {
    "a": ("wrkspc_first", {}),
    "b": ("wrkspc_second", {}),
    "c": (None, {}),
    "d": ("wrkspc_revoked", {"revoked_at": "2026-12-01T00:00:00+00:00"}),
    "e": ("wrkspc_expired", {"expires_at": "2026-12-01T00:00:00+00:00"}),
}
#: The key of each of 64 requests, written down on the code before this change.
CHOSEN_BEFORE = "cccbabaabcabccccccbcccaababbaabbbcbccaacbaacacacaacabbbcbbabaaab"


class Store:
    """The two tables that a route is read from."""

    def __init__(self, provider: str, *, numbers: bool = True) -> None:
        self.keys: list[dict[str, object]] = [
            {
                "api_key_ref": f"cred_acme_{provider}_{name}",
                "tenant_id": TENANT,
                "provider": provider,
                "name": name,
                "models": [MODEL],
                **ended,
                **({"workspace_id": workspace} if numbers else {}),
            }
            for name, (workspace, ended) in KEYS.items()
        ]
        self.route: dict[str, object] = {
            "tenant_id": TENANT,
            "task_type": BYOK_ALL_TASK_TYPES,
            "backend_id": f"byok-{provider}",
            "provider": provider,
            "endpoint_url": row_url(provider),
            "model_name": MODEL,
            "secret_ref": f"cred_acme_{provider}_a",
        }

    def query(
        self, table: str, filters: dict[str, object] | None = None
    ) -> list[dict[str, object]]:
        rows = {
            TENANT_OVERLAY_TABLE: [self.route],
            TENANT_CREDENTIALS_TABLE: self.keys,
        }.get(table, [])
        wanted = (filters or {}).items()
        return [row for row in rows if all(row.get(k) == v for k, v in wanted)]


def _decision(
    store: ProtocolTenantOverlayReader, number: int = 0
) -> ModelRoutingDecision:
    """What the handler that the runtime builds decides for one request."""
    handler = HandlerRoutingIntent(ModelONEXContainer())
    handler._tenant_overlay_db = store
    request = ModelDelegationRequest(
        prompt=TASK,
        task_type="document",
        correlation_id=uuid5(NAMESPACE_URL, f"request-{number}"),
        tenant_id=TENANT,
        emitted_at=NOW,
    )
    return asyncio.run(handler.handle(ModelRoutingIntent(payload=request)))


def _route(store: Store, number: int) -> tuple[str, dict[str, str] | None]:
    """The last letter of the chosen key, and the headers of the route."""
    decision = _decision(store, number)
    assert decision.api_key_ref is not None
    return decision.api_key_ref[-1], decision.extra_headers


@pytest.fixture(autouse=True)
def _every_kept_key_has_its_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        routing_intent_decider, "_tenant_key_secret_resolves", lambda _ref: True
    )


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    with every_provider_is_here(monkeypatch) as here:
        yield here


@pytest.mark.parametrize("numbers", [True, False])
def test_the_same_key_is_chosen_as_before(numbers: bool) -> None:
    store = Store("anthropic", numbers=numbers)

    chosen = "".join(_route(store, number)[0] for number in range(64))

    assert chosen == CHOSEN_BEFORE
    assert set(chosen) == {"a", "b", "c"}


def test_each_key_goes_with_its_own_number_or_none() -> None:
    store = Store("anthropic")

    sent = dict(_route(store, number) for number in range(64))

    assert sent == {
        "a": {HEADER: "wrkspc_first"},
        "b": {HEADER: "wrkspc_second"},
        "c": None,
    }


@pytest.mark.parametrize(
    ("provider", "expected"),
    [("anthropic", {"anthropic-workspace-id": "wrkspc_test"}), ("openai", None)],
)
def test_the_workspace_kept_with_the_key_reaches_the_route(
    provider: str, expected: dict[str, str] | None, tmp_path: Path
) -> None:
    db = SqliteDatabaseAdapter(tmp_path / "credentials.sqlite")
    apply_credential_registered(
        {
            "tenant_id": TENANT,
            "provider": provider,
            "name": "test-key",
            "api_key_ref": "cred_test_omn26688",
            "models": [MODEL],
            "metadata": {"model": MODEL},
            "workspace_id": "wrkspc_test",
        },
        db,
    )
    decision = _decision(db)

    assert decision.api_key_ref == "cred_test_omn26688"
    assert decision.extra_headers == expected


def test_no_number_where_the_provider_has_no_workspaces_or_the_store_no_column() -> (
    None
):
    openai, old = Store("openai"), Store("anthropic", numbers=False)

    assert {_route(openai, n)[1] is None for n in range(16)} == {True}
    assert {_route(old, n)[1] is None for n in range(16)} == {True}


def test_a_store_that_fails_at_the_number_does_not_end_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store("anthropic")
    read = store.query

    def _fails_for_one_key(
        table: str, filters: dict[str, object] | None = None
    ) -> list[dict[str, object]]:
        if filters and "api_key_ref" in filters:
            raise RuntimeError("the store is away")
        return read(table, filters)

    monkeypatch.setattr(store, "query", _fails_for_one_key)

    assert _route(store, 0)[1] is None


@pytest.mark.parametrize("plan", ["api_native", "api"])
def test_the_number_shows_in_no_log_and_no_error(
    plan: str, stand_in: StandIn, caplog: pytest.LogCaptureFixture
) -> None:
    row = resolve_byok_provider_backend("anthropic", plan)
    assert row is not None
    caplog.set_level(logging.DEBUG)
    _key, headers = next(
        found
        for found in (_route(Store("anthropic"), n) for n in range(64))
        if found[1]
    )
    assert headers is not None
    number = headers[HEADER]
    said = f"workspace {number} has no credit"
    for status in (401, 200):
        stand_in.says = (status, {"type": "error", "error": {"message": said}})
        answer = from_the_cloud(
            "anthropic", MODEL, url=row.endpoint_url, extra_headers={HEADER: number}
        )
        assert stand_in.urls[-1] == row.endpoint_url
        assert stand_in.headers[-1][HEADER] == number
        assert "has no credit" in answer.error_message
        assert number not in answer.model_dump_json()
    assert number not in caplog.text


def test_a_key_without_a_number_sends_no_such_header(stand_in: StandIn) -> None:
    from_the_cloud("anthropic", MODEL)

    assert HEADER not in stand_in.headers[0]
