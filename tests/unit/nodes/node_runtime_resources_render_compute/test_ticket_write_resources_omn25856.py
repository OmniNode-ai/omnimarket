# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856: the ticket write member's resources come from the store; a store record without the node refuses."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import document_digest
from omnimarket.models.runtime_resources import (
    ModelRuntimeResourcesRenderResult,
    RuntimeResourcesRefusedError,
)
from omnimarket.nodes.node_runtime_resources_render_compute import runtime_render
from omnimarket.nodes.node_runtime_resources_render_compute.handlers.handler_runtime_resources_render import (
    HandlerRuntimeResourcesRender,
)

NODE = "omnimarket.nodes.node_linear_ticket_write_effect"
CONTAINER = "omninode-runtime"
BOUNDS = ("requests", "limits")
RESOURCES = ("cpu", "memory")


def _resources() -> dict[str, dict[str, str]]:
    return {
        bound: {r: f"${{runtime_resources.{CONTAINER}.{bound}.{r}}}" for r in RESOURCES}
        for bound in BOUNDS
    }


def _manifest() -> str:
    """The shape of the lab dev ticket write member Deployment: one container, placeholders only."""
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "ticket-write",
            "annotations": {"omninode/runtime-resources-node": NODE},
        },
        "spec": {
            "template": {
                "spec": {"containers": [{"name": CONTAINER, "resources": _resources()}]}
            }
        },
    }
    return yaml.safe_dump(deployment, sort_keys=False)


def _store(document: dict[str, Any]) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    now = datetime.now(UTC).isoformat()
    asyncio.run(
        store.write_version(
            {
                "overlay_id": "runtime_resources",
                "revision": 1,
                "heartbeat_at": now,
                "document": document,
                "digest": document_digest(document),
                "source_ref": "test",
                "loaded_by": "test",
                "loaded_at": now,
            }
        )
    )
    return store


def _render(
    manifest: str, environment: str, **kwargs: Any
) -> ModelRuntimeResourcesRenderResult:
    request = runtime_render.build_request(manifest, environment, **kwargs)
    return HandlerRuntimeResourcesRender().handle(request)


def _containers(rendered: str) -> dict[str, dict[str, Any]]:
    deployment = next(iter(yaml.safe_load_all(rendered)))
    return {
        c["name"]: c["resources"]
        for c in deployment["spec"]["template"]["spec"]["containers"]
    }


@pytest.mark.unit
def test_ticket_write_member_resources_from_store_override_the_contract_default() -> (
    None
):
    document = {
        "lab": {
            "node_linear_ticket_write_effect": {
                "omninode-runtime": {"limits": {"memory": "6Gi"}}
            }
        }
    }
    rendered = _render(_manifest(), "lab", environ={}, store=_store(document)).manifest
    assert "${runtime_resources." not in rendered
    block = _containers(rendered)[CONTAINER]
    assert set(block) == set(BOUNDS)
    assert block["requests"] == {"cpu": "500m", "memory": "1Gi"}
    assert block["limits"] == {"cpu": "4", "memory": "6Gi"}


@pytest.mark.unit
def test_ticket_write_member_resources_from_store_empty_record_refuses() -> None:
    with pytest.raises(RuntimeResourcesRefusedError):
        _render(_manifest(), "lab", environ={}, store=InMemoryOverlayStore())


@pytest.mark.unit
def test_ticket_write_member_resources_from_store_other_node_only_refuses() -> None:
    document = {
        "lab": {"node_dod_verify": {"omninode-runtime": {"limits": {"memory": "6Gi"}}}}
    }
    with pytest.raises(RuntimeResourcesRefusedError):
        _render(_manifest(), "lab", environ={}, store=_store(document))


@pytest.mark.unit
def test_ticket_write_member_resources_from_store_other_environment_refuses() -> None:
    document = {
        "dev": {
            "node_linear_ticket_write_effect": {
                "omninode-runtime": {"limits": {"memory": "6Gi"}}
            }
        }
    }
    with pytest.raises(RuntimeResourcesRefusedError):
        _render(_manifest(), "lab", environ={}, store=_store(document))
