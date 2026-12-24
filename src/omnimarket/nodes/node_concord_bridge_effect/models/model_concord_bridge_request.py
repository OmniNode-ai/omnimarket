# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a caller asks the Concord bridge node to write."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class ModelConcordBridgeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``render``: the session machine's files and the pod's manifest. ``account-request``: a private key and a
    #: certificate signing request for the limited account. ``account-kubeconfig``: its kubeconfig, once signed.
    operation: Literal["render", "account-request", "account-kubeconfig"]
    output_dir: str = Field(min_length=1)
    #: Settings the caller gives for this one run; they win over the store and the contract.
    overrides: dict[str, JsonValue] = Field(default_factory=dict)
    certificate: str | None = None
    certificate_authority: str | None = None
    server: str | None = Field(default=None, pattern=r"^https://[^\s]+$")
