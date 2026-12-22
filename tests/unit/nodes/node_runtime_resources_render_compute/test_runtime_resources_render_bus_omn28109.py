# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28109: node_runtime_resources_render_compute's declared command and event topics carry one render."""

from __future__ import annotations

from importlib import resources

import pytest
import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.models.runtime_resources import (
    ModelRuntimeResourcesRenderRequest,
    ModelRuntimeResourcesRenderResult,
)
from omnimarket.nodes.node_runtime_resources_render_compute import runtime_render
from omnimarket.nodes.node_runtime_resources_render_compute.handlers.handler_runtime_resources_render import (
    HandlerRuntimeResourcesRender,
)

COMMAND_TOPIC = "onex.cmd.omnimarket.runtime-resources-render-requested.v1"
RENDERED_TOPIC = "onex.evt.omnimarket.runtime-resources-rendered.v1"
NODE = "omnimarket.nodes.node_runtime_resources_render_compute"


@pytest.mark.unit
async def test_render_command_on_the_bus_answers_on_the_declared_event_topic() -> None:
    contract = yaml.safe_load(
        resources.files(NODE).joinpath("contract.yaml").read_text(encoding="utf-8")
    )
    assert contract["event_bus"]["subscribe_topics"] == [COMMAND_TOPIC]
    assert contract["event_bus"]["publish_topics"] == [RENDERED_TOPIC]
    manifest = yaml.safe_dump({"apiVersion": "v1", "kind": "ConfigMap"})
    handler = HandlerRuntimeResourcesRender()
    bus = EventBusInmemory(environment="test", group="omn28109")
    await bus.start()
    answers: list[ModelRuntimeResourcesRenderResult] = []

    async def on_command(message: object) -> None:
        request = ModelRuntimeResourcesRenderRequest.model_validate_json(
            message.value  # type: ignore[attr-defined]
        )
        result = handler.handle(request)
        await bus.publish(RENDERED_TOPIC, None, result.model_dump_json().encode())

    async def on_rendered(message: object) -> None:
        answers.append(
            ModelRuntimeResourcesRenderResult.model_validate_json(
                message.value  # type: ignore[attr-defined]
            )
        )

    try:
        await bus.subscribe(COMMAND_TOPIC, on_message=on_command, group_id="render")
        await bus.subscribe(RENDERED_TOPIC, on_message=on_rendered, group_id="read")
        request = runtime_render.build_request(manifest, "lab", environ={})
        await bus.publish(COMMAND_TOPIC, None, request.model_dump_json().encode())
    finally:
        await bus.close()
    assert [(a.filled, a.overridden) for a in answers] == [(0, ())]
