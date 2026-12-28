# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Strict inputs and durable image evidence for the manual lab build operation."""

from __future__ import annotations

from hashlib import sha256
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class ModelLabBuildRequest(BaseModel):
    """Pin all source inputs. The caller cannot choose a registry or publish tag."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    request_id: UUID
    ref: str = Field(
        pattern=r"^refs/heads/[a-zA-Z0-9][a-zA-Z0-9._/-]*$", max_length=255
    )
    head: Commit
    dev_tip: Commit
    merge_base: Commit
    tree: Commit
    base_tag: str = Field(pattern=r"^[0-9]{8}T[0-9]{4}([0-9]{2})?Z-[a-f0-9]{8}$")
    base_digest: Digest


class ModelLabBuildIdentity(BaseModel):
    """The exact request, executing checkout and destination of this operation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    request: ModelLabBuildRequest
    installer_revision: Commit
    repository: str = Field(min_length=1)

    def fingerprint(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


class ModelLabBuildReceipt(BaseModel):
    """Only a verified readback can create a built receipt."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    identity: ModelLabBuildIdentity
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    tag: str = Field(pattern=r"^[a-z][a-z0-9-]{0,127}$")
    dev_commits_absent: int = Field(ge=0, le=0)
    phase: Literal["push_intent", "pushed", "built"]
    push_digest: Digest | None = None
    manifest_digest: Digest | None = None

    @model_validator(mode="after")
    def validate_evidence(self) -> Self:
        if self.fingerprint != self.identity.fingerprint() or not self.tag.endswith(
            "-" + self.fingerprint
        ):
            raise ValueError("receipt does not match its input pins")
        if (self.phase == "push_intent") != (self.push_digest is None):
            raise ValueError("push evidence inconsistent with phase")
        if (self.phase == "built") != (self.manifest_digest is not None):
            raise ValueError("registry evidence inconsistent with phase")
        if self.phase == "built" and self.manifest_digest != self.push_digest:
            raise ValueError("registry manifest differs from the push")
        if (
            self.phase == "built"
            and self.push_digest == self.identity.request.base_digest
        ):
            raise ValueError("base cannot satisfy a branch build")
        return self
