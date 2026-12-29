# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The part of the endpoint registry document the model server watch reads.

The full registry model is private to its node, so this module declares only
the fields the scheduled lab state alarm needs.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelDeclaredModelServer(BaseModel):
    """One declared model server endpoint."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str
    base_url: str = ""
    health_check_path: str | None = None


class ModelDeclaredModelServers(BaseModel):
    """The declared model server endpoints of the endpoint registry."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    endpoints: tuple[ModelDeclaredModelServer, ...]


__all__ = ["ModelDeclaredModelServer", "ModelDeclaredModelServers"]
