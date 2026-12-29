# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Wire models of the codegen file-writer's answer (OMN-28669)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.codegen.models import ModelCodegenPipelineState


class ModelWrittenFile(BaseModel):
    """One written file, as the file-writer read it back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relative_path: str
    absolute_path: str
    sha256: str = Field(
        default="",
        description="Digest of the bytes read back; empty if the read failed.",
    )


class ModelFileWriteResult(BaseModel):
    """file-writer EFFECT output (carries state).

    The fields after ``written_paths`` default to empty so that an answer without
    them is read and then refused, not dropped at the wire.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: ModelCodegenPipelineState
    written_paths: tuple[str, ...]
    entries: tuple[ModelWrittenFile, ...] = ()
    asked_spec_root: str = Field(
        default="", description="The spec's target_root as asked, unresolved."
    )
    resolved_root: str = Field(
        default="", description="The command's target_root, resolved by the writer."
    )
    resolved_spec_root: str = Field(
        default="", description="The spec's target_root, resolved by the writer."
    )


__all__ = ["ModelFileWriteResult", "ModelWrittenFile"]
