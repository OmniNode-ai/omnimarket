# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab copy lease node's overlay document: each key overrides one contract default."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, PositiveInt


class ModelLabCopyLeaseOverlay(BaseModel):
    """A key the document does not name takes the node's contract default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    lease_ttl_seconds: PositiveInt | None = None
    idle_window_seconds: PositiveInt | None = None
    hold_window_hours: PositiveInt | None = None
    ledger_reader_name: str | None = None
    api_timeout_seconds: PositiveInt | None = None
    cluster_hold_surfaces: tuple[str, ...] | None = None
    request_log_deployments: tuple[str, ...] | None = None
    ignored_request_paths: tuple[str, ...] | None = None
    data_volume_names: tuple[str, ...] | None = None
