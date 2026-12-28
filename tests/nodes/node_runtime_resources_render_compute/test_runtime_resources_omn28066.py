# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28066: the renderer takes the contract default or the store's row, and the set refuses a malformed quantity."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_runtime_resources_render_compute import runtime_render
from omnimarket.nodes.node_runtime_resources_render_compute.handlers.handler_runtime_resources_render import (
    HandlerRuntimeResourcesRender,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY = "runtime_resources"
NODE = "node_lane_fill_tick_effect"
KEY = f"lab.{NODE}.fill-tick.limits.memory"


def _manifest() -> str:
    """The fill-tick CronJob's shape: every quantity of both containers is a placeholder."""

    def container(name: str) -> dict[str, Any]:
        return {
            "name": name,
            "resources": {
                bound: {
                    r: f"${{runtime_resources.{name}.{bound}.{r}}}"
                    for r in ("cpu", "memory")
                }
                for bound in ("requests", "limits")
            },
        }

    pod = {
        "initContainers": [container("prepare")],
        "containers": [container("fill-tick")],
    }
    return yaml.safe_dump(
        {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "metadata": {
                "name": "fill-tick",
                "annotations": {
                    "omninode/runtime-resources-node": f"omnimarket.nodes.{NODE}"
                },
            },
            "spec": {"jobTemplate": {"spec": {"template": {"spec": pod}}}},
        }
    )


def _store(document: dict[str, Any]) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    now = datetime.now(UTC).isoformat()
    asyncio.run(
        store.write_version(
            {
                "overlay_id": OVERLAY,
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


def _fill_tick_limit_memory(store: InMemoryOverlayStore) -> str:
    request = runtime_render.build_request(_manifest(), "lab", environ={}, store=store)
    rendered = yaml.safe_load(HandlerRuntimeResourcesRender().handle(request).manifest)
    pod = rendered["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return str(pod["containers"][0]["resources"]["limits"]["memory"])


def _row(quantity: str) -> dict[str, Any]:
    return {"lab": {NODE: {"fill-tick": {"limits": {"memory": quantity}}}}}


def test_render_runtime_resources_yields_the_contract_default_with_no_store_key() -> (
    None
):
    assert _fill_tick_limit_memory(_store({})) == "4Gi"


def test_render_runtime_resources_yields_the_store_value_when_it_holds_the_key() -> (
    None
):
    assert _fill_tick_limit_memory(_store(_row("5Gi"))) == "5Gi"


def _request(key: str, value: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


def test_store_row_is_a_declared_setting() -> None:
    keys = {
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY
    }
    assert "{environment}.{node}.{container}.limits.memory" in keys


async def test_store_row_accepts_a_well_formed_quantity_at_the_set() -> None:
    handler, bus, _ = build({})
    await handler.handle(_request("document", _row("5Gi")))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    assert record["document"] == _row("5Gi")


@pytest.mark.parametrize(
    "document",
    [
        _row("lots"),
        _row("4GiB"),
        _row(""),
        {"lab": {NODE: {"fill-tick": {"limits": {"cpu": "one"}}}}},
        {"lab": {NODE: {"fill-tick": {"requests": {"cpu": "1Gi"}}}}},
    ],
    ids=["word", "bad-unit", "empty", "cpu-word", "cpu-memory-unit"],
)
async def test_store_row_refuses_a_malformed_quantity_at_the_set(
    document: dict[str, Any],
) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request("document", document))
    assert bus.published == []
