"""Result models: the files of one generated effect node."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelGeneratedFile(BaseModel):
    """One rendered file, path relative to the node package."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(..., description="Path relative to the generated node package.")
    content: str = Field(..., description="Rendered file text.")


class ModelMcpAdapterGenerateResult(BaseModel):
    """Rendered package of one effect node; nothing is written to disk."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(..., description="Mirrors the request correlation ID.")
    node_name: str = Field(..., description="Name of the generated effect node.")
    files: tuple[ModelGeneratedFile, ...] = Field(..., description="Rendered files.")


__all__: list[str] = ["ModelGeneratedFile", "ModelMcpAdapterGenerateResult"]
