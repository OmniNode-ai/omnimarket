# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that builds the round's ports, container and handler."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from datetime import datetime
from importlib import resources
from pathlib import Path

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.node_ab_inference_effect.handlers.handler_ab_inference_effect import (
    HandlerAbInferenceEffect,
)
from omnimarket.nodes.node_ab_inference_effect.models.model_inference_request import (
    ModelInferenceRequest,
)
from omnimarket.nodes.node_ab_inference_effect.models.model_inference_result import (
    ModelInferenceResult,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.handler_code_finding_round import (
    PORTS_PROTOCOL,
    HandlerCodeFindingRound,
)
from omnimarket.nodes.node_code_finding_round_effect.models.model_code_finding_round import (
    ModelRoundSettings,
)

NODE_PACKAGE = "omnimarket.nodes.node_code_finding_round_effect"
# Git reads these over its working directory, so a command inherits none of them.
_GIT_LOCATION = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


def read_settings(path: Path) -> ModelRoundSettings:
    """The settings file named on the command line; there is no default."""
    return ModelRoundSettings.model_validate(yaml.safe_load(path.read_text("utf-8")))


def declared_topics() -> dict[str, str]:
    text = resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    return {
        str(k): str(v) for k, v in yaml.safe_load(text)["publish_topic_names"].items()
    }


class LocalCodeFindingRoundPorts:
    """This machine's commands, its lab models and its bus lane."""

    def __init__(
        self, settings: ModelRoundSettings, inference: HandlerAbInferenceEffect
    ) -> None:
        self._settings = settings
        self._inference = inference

    def settings(self) -> ModelRoundSettings:
        return self._settings

    def topics(self) -> Mapping[str, str]:
        return declared_topics()

    def now(self) -> datetime:
        return datetime.now().astimezone()

    def run(
        self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: int
    ) -> tuple[int, str, str]:
        unset = [part for name in _GIT_LOCATION for part in ("-u", name)]
        added = [f"{name}={value}" for name, value in env.items()]
        done = subprocess.run(
            ["env", *unset, *added, *argv],
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return done.returncode, done.stdout, done.stderr

    async def ask(self, request: ModelInferenceRequest) -> ModelInferenceResult:
        return await self._inference.handle(request)

    async def publish(
        self, events: Sequence[tuple[str, dict[str, object]]], lane: str
    ) -> None:
        from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

        async with open_lane_bus(
            bus="kafka",
            lane=lane,
            kafka_bootstrap=None,
            root=Path(root) if (root := self._settings.bus_workspace_root) else None,
        ) as bus:
            for topic, payload in events:
                envelope = ModelEventEnvelope[dict[str, object]](
                    payload=payload, event_type=".".join(topic.split(".")[2:])
                )
                await bus.publish(
                    topic,
                    str(payload.get("key") or payload.get("agent")).encode(),
                    json.dumps(envelope.model_dump(mode="json")).encode(),
                )


def handler_for(ports: object) -> HandlerCodeFindingRound:
    """The handler as the runtime builds it: from a container holding the ports."""
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=PORTS_PROTOCOL, instance=ports
        )
    )
    return HandlerCodeFindingRound(container)


def build_handler(settings_path: Path) -> HandlerCodeFindingRound:
    settings = read_settings(settings_path)
    inference = HandlerAbInferenceEffect(
        allowed_endpoint_urls={
            m.base_url.rstrip("/") for m in (settings.judge, settings.second_reader)
        }
    )
    return handler_for(LocalCodeFindingRoundPorts(settings, inference))
