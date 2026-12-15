# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway, tenant and provider key nodes read their settings from the injected settings store (OMN-27465).

Each node resolves its settings document from the store it is given, its own contract default second, and opens no
overlay root or overlay clone. A machine with no clone and no root runs the same loaders.

Exemplar followed: test_customer_path_settings_store_omn27465.py (the fake store and the poisoned root).
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import node_overlay_reader
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError

pytestmark = pytest.mark.unit

SRC = Path(node_overlay_reader.__file__).resolve().parents[1]

#: The customer-path modules moved off the overlay reader; none may name an overlay root or its resolver again.
MOVED_MODULES = (
    "nodes/node_gateway_batch_ingest_effect/overlay.py",
    "nodes/node_gateway_batch_ingest_effect/asgi.py",
    "nodes/node_gateway_command_door_effect/overlay.py",
    "nodes/node_gateway_command_door_effect/asgi.py",
    "nodes/node_gateway_workflow_terminal_effect/handlers/wiring_overlay.py",
    "nodes/node_tenant_outbox_flush_effect/overlay.py",
    "nodes/node_tenant_outbox_flush_effect/runtime_tenant_outbox_flush.py",
    "nodes/node_tenant_provision_effect/overlay.py",
    "nodes/node_stability_gateway_key_provision_effect/overlay.py",
    "nodes/node_stability_gateway_key_provision_effect/runtime_stability_gateway_key_provision.py",
    "nodes/node_tenant_api_key_effect/__main__.py",
    "nodes/node_tenant_api_key_effect/handlers/handler_tenant_api_key_register.py",
    "nodes/node_tenant_provision_effect/runtime_tenant_provision.py",
    "nodes/node_tenant_provision_effect/handlers/handler_tenant_read.py",
    "nodes/node_tenant_provision_effect/handlers/handler_tenant_provision.py",
    "nodes/node_tenant_plan_assign_effect/runtime_tenant_plan_assign.py",
    "nodes/node_tenant_plan_assign_effect/handlers/handler_tenant_plan_assign.py",
    "nodes/node_tenant_outbox_flush_scheduled_effect/handlers/handler_tenant_outbox_flush_scheduled.py",
)
FORBIDDEN = (
    "OVERLA" + "YS_CLONE",
    "ONEX_SKILL_OVERLAY" + "_ROOTS",
    "overlay" + "_roots",
    "node_overlay" + "_reader",
    "overlay" + "_keys",
)


class _FakeStore:
    def __init__(self, documents: Mapping[str, Any]) -> None:
        self.documents = dict(documents)
        self.reads: list[str] = []

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.reads.append(overlay_id)
        document = self.documents.get(overlay_id)
        return None if document is None else {"document": document}


@pytest.fixture
def no_root_opened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[], list[str]]:
    """Fail the test when anything searches an overlay root; a poisoned root and clone sit in the environment."""
    opened: list[str] = []

    def _refuse(*args: object, **kwargs: object) -> None:
        opened.append("overlay root search")
        raise AssertionError("a customer-path node opened an overlay root")

    monkeypatch.setattr(node_overlay_reader, "find_node_overlay", _refuse)
    monkeypatch.setattr(node_overlay_reader, "resolved_overlay_roots", _refuse)
    poisoned = tmp_path / "clone"
    poisoned.mkdir()
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(poisoned))
    monkeypatch.setenv("OVERLAYS_CLONE", str(poisoned))
    return lambda: opened


@pytest.mark.parametrize("relative", MOVED_MODULES)
def test_customer_path_reads_store_not_clone_module_names_no_root(
    relative: str,
) -> None:
    text = (SRC / relative).read_text(encoding="utf-8")
    assert [name for name in FORBIDDEN if name in text] == []


@pytest.mark.parametrize(
    "module",
    [
        "omnimarket.nodes.node_gateway_batch_ingest_effect.overlay",
        "omnimarket.nodes.node_gateway_command_door_effect.overlay",
        "omnimarket.nodes.node_tenant_outbox_flush_effect.overlay",
        "omnimarket.nodes.node_tenant_provision_effect.overlay",
        "omnimarket.nodes.node_stability_gateway_key_provision_effect.overlay",
    ],
)
def test_customer_path_reads_store_not_clone_loader_takes_a_store_and_no_file(
    module: str,
) -> None:
    params = inspect.signature(importlib.import_module(module).load_overlay).parameters
    assert "store" in params
    assert "files" not in params


def test_customer_path_reads_store_not_clone_tenant_provision_from_store(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_tenant_provision_effect import overlay

    document: dict[str, Any] = {
        "lane": "dev",
        "realms": [],
        "database": {
            "dsn_secret": "tenant-identity-dsn",
            "secret_resolver_config_path": "/etc/onex/secrets.yaml",
            "max_pool_size": 2,
            "query_timeout_seconds": 5,
        },
    }
    store = _FakeStore({overlay.NODE_NAME: document})
    loaded = overlay.load_overlay({}, store=store)
    assert loaded.lane == "dev"
    assert store.reads == [overlay.NODE_NAME]
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_empty_store_refuses_by_name(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_tenant_provision_effect import overlay

    with pytest.raises(NodeOverlayNotFoundError, match=overlay.NODE_NAME):
        overlay.load_overlay({}, store=_FakeStore({}))
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_command_door_default(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_gateway_command_door_effect import overlay

    loaded = overlay.load_overlay(
        {}, store=_FakeStore({}), default=overlay.closed_overlay()
    )
    assert loaded.tenants == ()
    assert loaded.limits.max_body_bytes > 0
    assert no_root_opened() == []


def test_customer_path_reads_store_not_clone_batch_ingest_refuses_without_store_record(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_gateway_batch_ingest_effect import overlay

    with pytest.raises(NodeOverlayNotFoundError):
        overlay.load_overlay({}, store=_FakeStore({}))
    assert no_root_opened() == []
