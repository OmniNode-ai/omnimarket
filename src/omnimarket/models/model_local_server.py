# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model servers a person can run on their own computer (OMN-26620 AC190)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLocalServerKind(BaseModel):
    """One kind of server, as configs/model_catalog.yaml describes it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    #: The port it listens on unless its owner chose another.
    port: int
    #: No other server is usually on that port, so what answers there is this one.
    own_port: bool
    #: What a person types for it: ``onex models add ollama``.
    typed: tuple[str, ...]
    #: What its model list says of each model, when it says the same of all.
    owned_by: str | None = None


class ModelFoundServer(BaseModel):
    """A server that answered on this computer. Nothing about it is stored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    base_url: str
    #: Empty for a server that has no model yet.
    models: tuple[str, ...] = ()


__all__ = ["ModelFoundServer", "ModelLocalServerKind"]
