# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that builds the reading's ports, container and handler."""

from __future__ import annotations

from collections.abc import Sequence
from importlib import resources
from pathlib import Path

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.node_enola_graph_effect.adapters.enola_process import execute
from omnimarket.nodes.node_enola_graph_effect.handlers.handler_enola_graph import (
    PORTS_PROTOCOL,
    HandlerEnolaGraph,
)
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaSettings,
)
from omnimarket.nodes.node_enola_graph_effect.protocols.protocol_enola_ports import (
    ProtocolEnolaPorts,
)

NODE_PACKAGE = "omnimarket.nodes.node_enola_graph_effect"


def read_settings(path: Path) -> ModelEnolaSettings:
    """The host's file named on the command line, with the release the contract pins."""
    contract = resources.files(NODE_PACKAGE).joinpath("contract.yaml")
    release = yaml.safe_load(contract.read_text("utf-8"))["release"]
    host = yaml.safe_load(path.read_text("utf-8"))
    return ModelEnolaSettings.model_validate({**host, "release": release})


class HostEnolaPorts:
    """This host's settings and its own processes."""

    def __init__(self, settings: ModelEnolaSettings) -> None:
        self._settings = settings

    def settings(self) -> ModelEnolaSettings:
        return self._settings

    def run(self, argv: Sequence[str], timeout: int) -> tuple[int, str]:
        return execute(argv, timeout)


def handler_for(ports: ProtocolEnolaPorts) -> HandlerEnolaGraph:
    """The handler as the runtime builds it: from a container holding the ports."""
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=PORTS_PROTOCOL, instance=ports
        )
    )
    return HandlerEnolaGraph(container)


def build_handler(settings: ModelEnolaSettings) -> HandlerEnolaGraph:
    return handler_for(HostEnolaPorts(settings))
