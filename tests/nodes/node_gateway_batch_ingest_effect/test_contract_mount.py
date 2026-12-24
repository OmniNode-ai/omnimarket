# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC20: the mount is declared in contract.yaml, is the only serving path, and bounds are overlay values."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_infra.models.model_http_mount import ModelHttpMount

from omnimarket.nodes.node_gateway_batch_ingest_effect import asgi
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
    load_overlay,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    batch,
    make_app,
    make_overlay,
    overlay_document,
    post,
    record,
)

NODE = Path(asgi.__file__).parent


def _contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        (NODE / "contract.yaml").read_text(encoding="utf-8")
    )
    return loaded


def test_contract_mount_declares_the_http_mount_the_runtime_loads() -> None:
    block = dict(_contract()["http_mount"])
    assert block["max_body_bytes"] == asgi.mount_ceiling()[1]
    if "max_body_bytes" not in ModelHttpMount.model_fields:
        # The locked omnibase-infra predates the runtime body cap (omnibase_infra#6079): its loader would refuse the
        # key, so the rest of the block is read through it and the ceiling is asserted from the contract above.
        del block["max_body_bytes"]
    mount = ModelHttpMount.from_contract_block(block)
    assert mount is not None
    assert mount.path_prefix == "/v1/gateway/batch-ingest"
    assert (
        mount.factory
        == "omnimarket.nodes.node_gateway_batch_ingest_effect.asgi:create_app"
    )
    module, _, attribute = mount.factory.partition(":")
    assert callable(getattr(importlib.import_module(module), attribute))


def test_contract_mount_removing_the_http_mount_block_fails_the_loader() -> None:
    contract = _contract()
    del contract["http_mount"]
    assert ModelHttpMount.from_contract_block(contract.get("http_mount")) is None


def test_contract_mount_is_the_only_serving_path() -> None:
    contract = _contract()
    assert contract.get("http_ingress") is None
    assert contract["event_bus"]["subscribe_topics"] == []


_CANONICAL_TOPICS = [
    "onex.evt.omnimarket.pool-usage-verdict-evaluated.v1",
    "onex.evt.omniclaude.tool-executed.v1",
    # OMN-27910: a local runtime's delegation terminals.
    "onex.evt.omnibase-infra.delegation-completed.v1",
    "onex.evt.omnibase-infra.delegation-failed.v1",
    # OMN-28107: a tenant machine's answer to an addressed inference request.
    "onex.evt.omnibase-infra.inference-response.v1",
    "onex.evt.omnibase-infra.inference-response-failed.v1",
    # OMN-28206: the liveness event the same machine sends first.
    "onex.evt.omnibase-infra.gateway-heartbeat.v1",
]


def test_contract_mount_publishes_exactly_the_canonical_topics() -> None:
    assert _contract()["event_bus"]["publish_topics"] == _CANONICAL_TOPICS
    assert [e["topic"] for e in _contract()["published_events"]] == _CANONICAL_TOPICS


def test_contract_mount_binds_the_handler_by_name_and_module() -> None:
    bound = _contract()["handler"]
    assert bound == {
        "name": "HandlerGatewayBatchIngest",
        "module": "omnimarket.nodes.node_gateway_batch_ingest_effect.handlers.handler_gateway_batch_ingest",
    }


def test_contract_mount_declares_every_overlay_topic() -> None:
    declared = set(_contract()["event_bus"]["publish_topics"])
    example = yaml.safe_load(
        (NODE / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    assert {t["topic"] for t in example["topics"]} <= declared


def test_contract_mount_the_example_overlay_validates_against_the_model() -> None:
    example = yaml.safe_load(
        (NODE / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    overlay = ModelBatchIngestOverlay.model_validate(example)
    assert overlay.limits.chunk_headroom_bytes > asgi.mount_ceiling()[1]


def test_contract_mount_factory_builds_the_app_from_the_settings_store(
    tmp_path: Path,
) -> None:
    document = overlay_document(
        chunk_headroom_bytes=asgi.mount_ceiling()[1] + 1, max_inflight_bytes=8_000_000
    )
    environ: dict[str, str] = {}
    assert load_overlay(environ, explicit=document).kafka.lane == "dev"
    app = asgi.create_app(overlay=ModelBatchIngestOverlay.model_validate(document))
    assert isinstance(app, asgi.BatchIngestApp)


def test_contract_mount_refuses_an_overlay_body_bound_above_the_mount_ceiling() -> None:
    document = overlay_document(
        max_body_bytes=asgi.mount_ceiling()[1] + 1, max_inflight_bytes=9_000_000
    )
    with pytest.raises(ValueError, match="http_mount"):
        asgi.create_app(overlay=ModelBatchIngestOverlay.model_validate(document))


@pytest.mark.parametrize(
    ("bound", "count", "status"),
    [(1, 1, 202), (1, 2, 422), (100, 100, 202), (100, 101, 422), (101, 101, 202)],
)
async def test_overlay_bounds_move_the_refusal_point_with_no_code_change(
    bound: int, count: int, status: int
) -> None:
    app, _ = make_app(
        make_overlay(max_batch_records=bound, max_body_bytes=60000, max_value_chars=100)
    )
    records = [record(value=f"r{i}".encode()) for i in range(count)]
    result = await post(app, batch(*records))
    assert result.status == status
    if status == 422:
        assert result.body["error"] == "batch-too-large"


def test_contract_mount_without_an_overlay_boots_and_answers_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    app = asgi.create_app()
    assert isinstance(app, asgi.UnconfiguredApp)

    sent: list[dict[str, object]] = []
    queue = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]

    async def receive() -> dict[str, object]:
        return queue.pop(0)

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    async def http_receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def run() -> None:
        await app({"type": "lifespan"}, receive, send)
        await app(
            {"type": "http", "path": "/v1/gateway/batch-ingest"}, http_receive, send
        )

    asyncio.run(run())
    assert [m["type"] for m in sent[:2]] == [
        "lifespan.startup.complete",
        "lifespan.shutdown.complete",
    ]
    assert sent[2]["status"] == 503
