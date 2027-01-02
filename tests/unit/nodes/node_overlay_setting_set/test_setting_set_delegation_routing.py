# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation routing overlay's local endpoints are declared settable (OMN-24052): a routing change is a store write.

The set is validated against the model the overlay loader validates with, so what the loader refuses a set refuses too, with
nothing written; a value that is set reads back through ``onex settings get`` on the same store.
"""

from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import JsonValue

from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "delegation_routing"
MODEL = "omnimarket.models.delegation.model_delegation_routing_overlay:ModelDelegationRoutingOverlay"
URL_A = "http://gpu-a.invalid:8000/v1/chat/completions"
URL_B = "http://gpu-b.invalid:8000/v1/chat/completions"
PLACEMENT = {"tier": "local", "fallback_for": ["qwen"], "max_context_tokens": 32768}


def backend(backend_id: str, url: str, model: str = "model-a") -> dict[str, JsonValue]:
    return {
        "backend_id": backend_id,
        "kind": "endpoint",
        "provider": "local",
        "tier": "local",
        "endpoint_url": url,
        "model_name": model,
    }


def routing_document() -> dict[str, JsonValue]:
    return {
        "schema_version": "delegation_routing_overlay.v1",
        "local_endpoints": {
            "backends": [backend("gpu-a", URL_A), backend("gpu-b", URL_B)]
        },
    }


def routing_record() -> dict[str, Any]:
    document = routing_document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def stored_documents(bus: Any) -> list[dict[str, Any]]:
    rows = [json.loads(v) for _topic, _key, v in bus.published]
    return [
        row["document"]
        for row in rows
        if row.get("overlay_id") == OVERLAY_ID and "document" in row
    ]


def test_the_contract_declares_the_routing_rows_with_the_loaders_model() -> None:
    rows = {
        row["key"]: row["path"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    }
    assert rows == {
        "local_endpoints": "local_endpoints",
        "local_endpoints.backends": "local_endpoints/backends",
        "local_endpoints.backends.{backend}.endpoint_url": "local_endpoints/backends/[backend_id={backend}]/endpoint_url",
        "local_endpoints.backends.{backend}.model_name": "local_endpoints/backends/[backend_id={backend}]/model_name",
        "local_endpoints.backends.{backend}.placement": "local_endpoints/backends/[backend_id={backend}]/placement",
        # OMN-27099: the Claude API backends and their ordered key slots.
        "claude_api": "claude_api",
        "claude_api.backends.{backend}.keys": "claude_api/backends/[backend_id={backend}]/keys",
        # OMN-28910: the backend each nightly eval rung is pinned to.
        "rung_eval_backends": "rung_eval_backends",
    }
    assert {
        row["document_model"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    } == {MODEL}


async def test_the_backends_list_is_set_and_stored() -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    backends: Any = [backend("gpu-a", URL_B, "model-b")]
    result = await handler.handle(request("local_endpoints.backends", backends))
    assert result.setting_path == "local_endpoints/backends"
    document = stored_documents(bus)[0]
    assert document["local_endpoints"] == {"backends": backends}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("endpoint_url", "http://gpu-z.invalid:9000/v1/chat/completions"),
        ("model_name", "model-z"),
        ("placement", PLACEMENT),
    ],
)
async def test_one_backends_field_is_set_and_the_other_backend_is_untouched(
    field: str, value: JsonValue
) -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    result = await handler.handle(
        request(f"local_endpoints.backends.gpu-b.{field}", value)
    )
    assert result.setting_path == (
        f"local_endpoints/backends/[backend_id=gpu-b]/{field}"
    )
    document: Any = stored_documents(bus)[0]
    backends = document["local_endpoints"]["backends"]
    assert backends[0] == backend("gpu-a", URL_A)
    assert backends[1][field] == value
    assert backends[1]["backend_id"] == "gpu-b"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("local_endpoints.backends.gpu-a.endpoint_url", ""),
        ("local_endpoints.backends.gpu-a.endpoint_url", 7),
        ("local_endpoints.backends.gpu-a.model_name", " "),
        ("local_endpoints.backends.gpu-a.placement", {"tier": ""}),
        ("local_endpoints.backends.gpu-a.placement", "local"),
        ("local_endpoints.backends", []),
        (
            "local_endpoints.backends",
            [backend("gpu-a", URL_A), backend("gpu-a", URL_B)],
        ),
        (
            "local_endpoints.backends",
            [{**backend("gpu-a", URL_A), "explicit_pin_only": True}],
        ),
        (
            "local_endpoints.backends",
            [{**backend("gpu-a", URL_A), "api_key_env": "SOME_KEY"}],
        ),
        ("local_endpoints", {"backends": [], "extra": 1}),
    ],
)
async def test_what_the_loader_refuses_is_refused_and_nothing_is_written(
    key: str, value: JsonValue
) -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(key, value))
    assert bus.published == []


@pytest.mark.parametrize(
    "key",
    [
        "harness_backends",
        "local_endpoints.backends.gpu-a.secret_ref",
        "local_endpoints.backends.gpu-a.api_key_env",
        "local_endpoints.backends.gpu-a",
    ],
)
async def test_an_undeclared_routing_key_is_still_refused(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(request(key, "x"))
    assert bus.published == []


async def test_the_first_set_creates_the_record_from_the_declared_first_document() -> (
    None
):
    handler, bus, _ = build({})
    value: JsonValue = {"backends": [backend("gpu-a", URL_A)]}
    await handler.handle(request("local_endpoints", value))
    assert stored_documents(bus)[0] == {
        "schema_version": "delegation_routing_overlay.v1",
        "local_endpoints": value,
    }


def test_a_set_writes_and_reads_back_on_a_scratch_store() -> None:
    """The write goes through the handler to the projection's store; ``onex settings get`` reads it back from that store."""
    handler, _bus, loop = build({OVERLAY_ID: routing_record()})
    url = "http://gpu-c.invalid:8000/v1/chat/completions"
    asyncio.run(
        handler.handle(request("local_endpoints.backends.gpu-b.endpoint_url", url))
    )
    stored = asyncio.run(loop.store.read_current(OVERLAY_ID))
    assert stored is not None
    assert (
        copy.deepcopy(stored["document"])["local_endpoints"]["backends"][1][
            "endpoint_url"
        ]
        == url
    )
    read = CliRunner().invoke(
        settings_group,
        ["get", OVERLAY_ID, "local_endpoints.backends.gpu-b.endpoint_url"],
        obj={"table": loop.store},
    )
    assert read.exit_code == 0, read.output
    assert json.loads(read.output) == url
    whole = CliRunner().invoke(
        settings_group,
        ["get", OVERLAY_ID, "local_endpoints.backends"],
        obj={"table": loop.store},
    )
    assert whole.exit_code == 0, whole.output
    assert json.loads(whole.output)[1]["endpoint_url"] == url
