# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the Concord bridge: what the settings store may override of the contract's defaults.

Every key is optional and no default lives here: a key the document does not hold is the contract's default. Nothing
here holds a secret; the kubeconfig is a path to a file the operator of the machine holds.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_NAME = r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$"
_QUANTITY = r"^[0-9]+(\.[0-9]+)?(m|Ki|Mi|Gi)?$"


class ModelConcordBridgeQuantities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cpu: str = Field(pattern=_QUANTITY)
    memory: str = Field(pattern=_QUANTITY)


class ModelConcordBridgeResources(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    requests: ModelConcordBridgeQuantities
    limits: ModelConcordBridgeQuantities


class ModelConcordBridgeOverlay(BaseModel):
    """The ``node_concord_bridge_effect`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    namespace: str | None = Field(default=None, pattern=_NAME)
    workload_name: str | None = Field(default=None, pattern=_NAME)
    account_name: str | None = Field(default=None, pattern=_NAME)
    account_certificate_seconds: int | None = Field(default=None, ge=600)
    concord_package: str | None = Field(default=None, min_length=1)
    concord_version: str | None = Field(
        default=None, pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$"
    )
    node_image: str | None = Field(default=None, min_length=1)
    runtime_image: str | None = Field(default=None, min_length=1)
    node_selector: dict[str, str] | None = None
    storage_class: str | None = None
    state_storage: str | None = Field(default=None, pattern=_QUANTITY)
    backup_storage: str | None = Field(default=None, pattern=_QUANTITY)
    backup_interval_seconds: int | None = Field(default=None, ge=1)
    backup_keep: int | None = Field(default=None, ge=1)
    resources: ModelConcordBridgeResources | None = None
    backup_resources: ModelConcordBridgeResources | None = None
    ack_timeout_seconds: float | None = Field(default=None, gt=0)
    max_redeliveries: int | None = Field(default=None, ge=0)
    monitor_beat_milliseconds: int | None = Field(default=None, ge=250)
    lock_wait_seconds: float | None = Field(default=None, gt=0)
    call_timeout_seconds: float | None = Field(default=None, gt=0)
    poll_seconds: float | None = Field(default=None, gt=0)
    reconnect_retry_seconds: float | None = Field(default=None, gt=0)
    reconnect_deadline_seconds: float | None = Field(default=None, gt=0)
    keepalive_seconds: float | None = Field(default=None, gt=0)
    keepalive_timeout_seconds: float | None = Field(default=None, gt=0)
    replay_tools: tuple[str, ...] | None = None
    client_python: str | None = None
    kubectl: str | None = Field(default=None, min_length=1)
    kubeconfig: str | None = Field(default=None, min_length=1)
    state_dir: str | None = Field(default=None, min_length=1)
    session_env: str | None = Field(default=None, min_length=1)
    agent_env: str | None = Field(default=None, min_length=1)
    entrypoint_env: str | None = Field(default=None, min_length=1)
    forward_env: tuple[str, ...] | None = None
    passthrough_commands: tuple[str, ...] | None = None


__all__ = [
    "ModelConcordBridgeOverlay",
    "ModelConcordBridgeQuantities",
    "ModelConcordBridgeResources",
]
