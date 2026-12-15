# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and answer of the heavy-work guard (OMN-22598)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelHeavyWorkGuardRequest(BaseModel):
    """One PreToolUse payload with the host readings the caller took; the node reads none itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stdin_text: str = Field(
        description="The hook payload exactly as the hook received it on stdin."
    )
    environ: dict[str, str] = Field(
        default_factory=dict, description="The environment the caller passes in."
    )
    load1: float = Field(description="One-minute load of the host.")
    cores: int = Field(description="CPU count of the host.")
    plugin_registry_text: str = Field(
        default="",
        description="Text of the caller's installed_plugins.json; empty when unreadable.",
    )


class ModelHeavyWorkGuardAnswer(BaseModel):
    """Exit code (0 allow, 2 refuse) and the refusal text, empty when allowed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    reason: str = ""
