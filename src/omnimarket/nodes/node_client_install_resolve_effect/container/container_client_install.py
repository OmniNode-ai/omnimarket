# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the contract's config and the effects the handler resolves."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.nodes.node_client_install_resolve_effect.handlers.adapter_install_runtime import (
    SubprocessInstallRuntime,
)
from omnimarket.nodes.node_client_install_resolve_effect.models.model_client_install import (
    ModelInstallCheckConfig,
)
from omnimarket.nodes.node_client_install_resolve_effect.protocols.client_install_runtime import (
    ProtocolClientInstallRuntime,
)


@dataclass(frozen=True)
class ContainerInstallResolve:
    runtime: ProtocolClientInstallRuntime
    config: ModelInstallCheckConfig


def load_install_check_config() -> ModelInstallCheckConfig:
    """The ``config`` block of this node's contract.yaml."""
    contract = (
        resources.files("omnimarket.nodes.node_client_install_resolve_effect")
        / "contract.yaml"
    )
    data = yaml.safe_load(contract.read_text(encoding="utf-8"))
    config = dict(data["config"])
    for field in ("index_url", "json_url_template", "files_origin"):
        config[field] = service_endpoint_url(config.pop(f"{field}_ref"))
    return ModelInstallCheckConfig.model_validate(config)


def create_client_install_container(
    runtime: ProtocolClientInstallRuntime | None = None,
) -> ModelONEXContainer:
    bindings = ContainerInstallResolve(
        runtime or SubprocessInstallRuntime(), load_install_check_config()
    )
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=ContainerInstallResolve,
            instance=bindings,
        )
    )
    return container
