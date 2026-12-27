# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the manual branch build separately from the scheduled deployment ports."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.handlers.lab_dev_build_reads import (
    HttpImageTagSource,
    read_registry,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_branch_image import (
    BranchImageBuilder,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_build_evidence import (
    BuildEvidence,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    roll_lock,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_branch_build import (
    HandlerLabBranchBuild,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabBranchBuildPorts,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    ROLL_LOCK_FILE,
)


def create_build_handler(
    builder: BranchImageBuilder,
    registry: HttpImageTagSource,
    *,
    registry_url: str,
    repository: str,
    state_dir: Path,
    settings: Mapping[str, Any],
) -> HandlerLabBranchBuild:
    """Resolve the configured registry and share the scheduled rollout's lock."""
    host = urlparse(registry_url)
    if (
        host.scheme not in {"http", "https"}
        or not host.hostname
        or host.username is not None
    ):
        raise ValueError("invalid registry authority")
    store = state_dir / str(settings["receipt_directory"])
    ports = LabBranchBuildPorts(
        builder=builder,
        registry=registry,
        newest_base_tag=lambda: read_registry(registry, repository).base_tag,
        lock=lambda: roll_lock(state_dir / ROLL_LOCK_FILE, 0),
        evidence=lambda request_id: BuildEvidence(store, request_id),
        destination=f"{host.netloc}/{repository}",
        repository=repository,
        prefix=str(settings["tag_prefix"]),
        timeout=int(settings["timeout_seconds"]),
    )
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=LabBranchBuildPorts, instance=ports
        )
    )
    return HandlerLabBranchBuild(container)
