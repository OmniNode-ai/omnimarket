# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command door keeps no overlay entry: queue bounds are contract defaults, claims and tenants come from the store.

Ruling 2026-12-11T22:33:08Z: the overlay entries are frozen, so a setting is a default in the node's own contract or is read
through the injected settings store. ``limits`` is the contract default; ``claims`` and ``tenants`` are store references.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_gateway_command_door_effect.overlay import load_overlay
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_gateway_command_door_effect"
)
EXAMPLE = yaml.safe_load((NODE_DIR / "overlay.example.yaml").read_text())


class _Store:
    def __init__(self, document: dict[str, object] | None) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if self._document is None:
            return None
        return {"overlay_id": overlay_id, "document": self._document}


def _store(document: dict[str, object] | None) -> ProtocolOverlayStore:
    return cast(ProtocolOverlayStore, _Store(document))


def _store_document() -> dict[str, object]:
    return {"claims": EXAMPLE["claims"], "tenants": EXAMPLE["tenants"]}


def test_the_node_requires_no_overlay_file() -> None:
    requirement = overlay_requirement(NODE_DIR)
    assert requirement is not None
    assert requirement.required is False
    assert requirement.uncovered_settings == ()


def test_limits_default_to_the_contract_and_the_store_supplies_the_rest() -> None:
    overlay = load_overlay({}, store=_store(_store_document()))
    assert overlay.limits.model_dump(mode="json") == {
        **EXAMPLE["limits"],
        "allowed_kinds": list(EXAMPLE["limits"]["allowed_kinds"]),
    }
    assert len(overlay.tenants) == 1


def test_a_stored_limit_overrides_one_default_and_keeps_the_others() -> None:
    document = {**_store_document(), "limits": {"max_wait_s": 5}}
    overlay = load_overlay({}, store=_store(document))
    assert overlay.limits.max_wait_s == 5
    assert overlay.limits.lease_s == EXAMPLE["limits"]["lease_s"]


def test_a_store_with_no_claims_is_refused() -> None:
    with pytest.raises(NodeOverlayError):
        load_overlay({}, store=_store({"tenants": EXAMPLE["tenants"]}))


def test_the_mount_factory_loads_its_overlay_with_an_explicit_default() -> None:
    from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_http_mount_overlay_check import (
        loads_overlay_without_default,
    )

    source = (NODE_DIR / "asgi.py").read_text(encoding="utf-8")
    assert loads_overlay_without_default(source) is False


def test_with_no_store_and_no_file_the_door_is_closed_and_refuses_every_token() -> None:
    import asyncio

    from omnimarket.nodes.node_gateway_command_door_effect.asgi import create_app

    app = create_app(environ={})
    sent: list[dict[str, object]] = []

    async def _receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/v1/gateway/commands/pull",
        "query_string": b"runtime_id=r1",
        "headers": [(b"authorization", b"Bearer abc.def.ghi")],
    }
    asyncio.run(cast(Any, app)(scope, _receive, _send))
    assert sent[0]["status"] == 401


def test_a_stored_document_still_wins_over_the_closed_default() -> None:
    from omnimarket.nodes.node_gateway_command_door_effect.overlay import (
        closed_overlay,
    )

    overlay = load_overlay(
        {}, store=_store(_store_document()), default=closed_overlay(), files=False
    )
    assert len(overlay.tenants) == 1
    assert len(overlay.claims.jwks_keys) == 1


def test_the_closed_default_holds_no_tenant_and_no_key() -> None:
    from omnimarket.nodes.node_gateway_command_door_effect.overlay import (
        closed_overlay,
    )

    closed = closed_overlay()
    assert closed.tenants == ()
    assert closed.claims.jwks_keys == ()
    assert closed.limits.model_dump(mode="json")["allowed_kinds"] == [
        "delegation-request"
    ]
