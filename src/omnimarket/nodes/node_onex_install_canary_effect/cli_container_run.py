# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command line's ContainerRunner: one container through node_docker_engine_effect (OMN-25070).

The repository's modules are imported on first use: only a container run needs its environment, and every other
run of the canary works on a plain python3 with nothing installed.
"""

from __future__ import annotations


def run_container_on_engine(
    image: str,
    volumes: tuple[str, ...],
    env: tuple[str, ...],
    command: tuple[str, ...],
) -> tuple[int, str]:
    """Run one container and return its exit code and the program's text."""
    from omnimarket.handlers.handler_packaged_contract_loader import (
        load_packaged_contract_section,
    )
    from omnimarket.models.docker_engine import (
        EnumDockerEngineOperation,
        ModelDockerEngineRequest,
    )
    from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
        HandlerDockerEngine,
    )

    config = load_packaged_contract_section("node_onex_install_canary_effect", "config")
    if not isinstance(config, dict):
        raise ValueError("node_onex_install_canary_effect: contract has no config")
    request = ModelDockerEngineRequest(
        operation=EnumDockerEngineOperation.RUN_CONTAINER,
        timeout_s=config["container_run_timeout_s"],
        reference=image,
        volumes=volumes,
        env=env,
        command=command,
    )
    engine = HandlerDockerEngine()
    result = engine.handle(request)
    return result.code, result.output + result.detail
