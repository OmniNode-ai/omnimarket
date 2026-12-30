# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28109: a customer runtime's limits are rendered from the contract default or the store, never a manifest literal."""

from __future__ import annotations

import asyncio
import io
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

NODE = "omnimarket.nodes.node_llm_delegation_call_effect"
BOUNDS = ("requests", "limits")
RESOURCES = ("cpu", "memory")


def _resources(name: str) -> dict[str, dict[str, str]]:
    return {
        bound: {r: f"${{runtime_resources.{name}.{bound}.{r}}}" for r in RESOURCES}
        for bound in BOUNDS
    }


def _manifest(
    resources: dict[str, Any] | None = None, *, annotated: bool = True
) -> str:
    """The shape of the lab customer runtime Deployment: one init container and one container, placeholders only."""
    metadata: dict[str, Any] = {"name": "customer-runtime-jonah"}
    if annotated:
        metadata["annotations"] = {"omninode/runtime-resources-node": NODE}
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": metadata,
        "spec": {
            "template": {
                "spec": {
                    "initContainers": [
                        {"name": "prepare", "resources": _resources("prepare")}
                    ],
                    "containers": [
                        {
                            "name": "customer-runtime",
                            "resources": resources or _resources("customer-runtime"),
                        }
                    ],
                }
            }
        },
    }
    config = {"apiVersion": "v1", "kind": "ConfigMap", "data": {"a": "b\nc\n"}}
    return yaml.safe_dump_all([config, deployment], sort_keys=False)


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
    deployment = list(yaml.safe_load_all(rendered))[1]
    pod = deployment["spec"]["template"]["spec"]
    return {
        c["name"]: c["resources"] for c in pod["initContainers"] + pod["containers"]
    }


def _override(limit_memory: str, environment: str = "lab") -> dict[str, Any]:
    return {
        environment: {
            "node_llm_delegation_call_effect": {
                "customer-runtime": {"limits": {"memory": limit_memory}}
            }
        }
    }


@pytest.mark.unit
def test_customer_runtime_manifest_from_store_renders_the_contract_default() -> None:
    rendered = _render(_manifest(), "lab", environ={}).manifest
    assert "${runtime_resources." not in rendered
    blocks = _containers(rendered)
    assert set(blocks) == {"prepare", "customer-runtime"}
    for block in blocks.values():
        assert set(block) == set(BOUNDS)
        assert all(set(block[b]) == set(RESOURCES) for b in BOUNDS)
    assert next(iter(yaml.safe_load_all(rendered)))["data"] == {"a": "b\nc\n"}


@pytest.mark.unit
def test_customer_runtime_manifest_from_store_takes_the_store_override() -> None:
    default = _containers(_render(_manifest(), "lab", environ={}).manifest)
    result = _render(_manifest(), "lab", environ={}, store=_store(_override("777Mi")))
    blocks = _containers(result.manifest)
    assert blocks["customer-runtime"]["limits"]["memory"] == "777Mi"
    assert (
        blocks["customer-runtime"]["limits"]["cpu"]
        == (default["customer-runtime"]["limits"]["cpu"])
    )
    assert blocks["prepare"] == default["prepare"]
    assert result.overridden == ("customer-runtime.limits.memory",)


@pytest.mark.unit
def test_customer_runtime_manifest_from_store_ignores_another_environment() -> None:
    store = _store(_override("777Mi", environment="staging"))
    result = _render(_manifest(), "lab", environ={}, store=store)
    assert result.overridden == ()
    assert "777Mi" not in result.manifest


@pytest.mark.unit
@pytest.mark.parametrize(
    "document",
    [
        _override("100Mi"),  # below the contract's declared need
        _override("lots"),  # not a quantity
        {"lab": {"node_llm_delegation_call_effect": {"no-such": {}}}},
    ],
    ids=["below-need", "not-a-quantity", "unknown-container"],
)
def test_customer_runtime_manifest_from_store_refuses_a_bad_override(
    document: dict[str, Any],
) -> None:
    with pytest.raises((RuntimeResourcesRefusedError, ValueError)):
        _render(_manifest(), "lab", environ={}, store=_store(document))


@pytest.mark.unit
@pytest.mark.parametrize(
    "manifest",
    [
        _manifest({"limits": {"cpu": "1", "memory": "1Gi"}}),  # a literal
        _manifest(_resources("prepare")),  # another container's placeholders
        _manifest({"limits": _resources("customer-runtime")["limits"]}),  # partial
        _manifest(annotated=False),  # placeholders nobody fills
    ],
    ids=["literal", "other-container", "partial", "unannotated"],
)
def test_customer_runtime_manifest_from_store_refuses_the_manifest(
    manifest: str,
) -> None:
    with pytest.raises(RuntimeResourcesRefusedError):
        _render(manifest, "lab", environ={})


@pytest.mark.unit
def test_customer_runtime_manifest_from_store_command_refuses_with_no_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(_manifest(annotated=False)))
    assert runtime_render.main(["--environment", "lab"]) == 1
    assert capsys.readouterr().out == ""


@pytest.mark.unit
def test_customer_runtime_manifest_from_store_setting_is_settable() -> None:
    from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
        load_settable_settings,
    )
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        _contract,
    )

    key = "lab.node_llm_delegation_call_effect.customer-runtime.limits.memory"
    paths = [
        path
        for spec in load_settable_settings(_contract())
        if spec.overlay_id == "runtime_resources"
        and (path := spec.resolve(key)) is not None
    ]
    assert paths == [
        "lab/node_llm_delegation_call_effect/customer-runtime/limits/memory"
    ]
