# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The diff to judge and the overlay documents that declare settings."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelUndeclaredReadCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    diff_text: str = Field(
        description="A unified diff (git diff), judged by its added lines"
    )
    overlay_documents: dict[str, Any] = Field(
        description="Overlay document name to its parsed content, every overlay of the roots the caller read"
    )
    contract_documents: dict[str, Any] = Field(
        default_factory=dict,
        description="Node directory (src/<package>/nodes/<node>) to its parsed contract.yaml; only the reading node's own contract can declare an env read",
    )
    source_documents: dict[str, str] = Field(
        default_factory=dict,
        description="Python source of the package, keyed by path relative to the package directory, judged for overlay keys the settings setter does not declare",
    )
    settable_settings: list[dict[str, Any]] = Field(
        default_factory=list,
        description="The settable_settings rows of the settings setter's contract",
    )


__all__ = ["ModelUndeclaredReadCheckRequest"]
