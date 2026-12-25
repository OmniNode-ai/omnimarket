# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Requests for the declared installs of the lab host table: public host keys into known_hosts, ssh aliases into ssh config."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.overlay_keys import ModelLabHostsTable


class ModelLabHostDeclaredHostKeysInstallRequest(BaseModel):
    """Install the declared host keys of every declaring row into the named hosts' known_hosts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: tuple[str, ...] = ()
    table: ModelLabHostsTable | None = None
    table_path: str | None = None
    dry_run: bool = False
    local_host: str | None = None
    timeout_s: int = Field(default=30, ge=1)


class ModelLabHostSshAliasesInstallRequest(BaseModel):
    """Render an ssh alias for every ``ssh_reachable`` row into the named hosts' ~/.ssh/config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: tuple[str, ...] = ()
    table: ModelLabHostsTable | None = None
    table_path: str | None = None
    dry_run: bool = False
    local_host: str | None = None
    timeout_s: int = Field(default=30, ge=1)
