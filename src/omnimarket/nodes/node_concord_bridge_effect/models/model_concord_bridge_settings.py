# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings in force: the contract's defaults, the store's overrides and the caller's, all validated."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.overlay_documents.model_concord_bridge_overlay import (
    ModelConcordBridgeResources,
)


class ModelConcordBridgeSettings(BaseModel):
    """Every value has to come from somewhere; this model supplies none. ``kubeconfig`` is a fact of one machine."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    namespace: str
    workload_name: str
    account_name: str
    account_certificate_seconds: int
    concord_package: str
    concord_version: str
    node_image: str
    runtime_image: str
    node_selector: dict[str, str]
    storage_class: str
    state_storage: str
    backup_storage: str
    backup_interval_seconds: int
    backup_keep: int
    resources: ModelConcordBridgeResources
    backup_resources: ModelConcordBridgeResources
    ack_timeout_seconds: float
    max_redeliveries: int
    monitor_beat_milliseconds: int
    lock_wait_seconds: float
    call_timeout_seconds: float
    poll_seconds: float
    reconnect_retry_seconds: float
    reconnect_deadline_seconds: float
    keepalive_seconds: float
    keepalive_timeout_seconds: float
    replay_tools: tuple[str, ...]
    client_python: str
    kubectl: str
    kubeconfig: str | None = None
    state_dir: str
    session_env: str
    agent_env: str
    entrypoint_env: str
    forward_env: tuple[str, ...]
    passthrough_commands: tuple[str, ...]
