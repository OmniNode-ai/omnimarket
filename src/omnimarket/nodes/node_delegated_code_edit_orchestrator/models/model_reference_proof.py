# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Content-free commit check evidence for the known answer (OMN-28992)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
GitId = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Count = Annotated[int, Field(ge=0)]
Precheck = Literal[
    "not_prechecked",
    "missing_proof",
    "unresolved_base",
    "binding_mismatch",
    "invalid_scope",
    "checks_failed",
    "passed",
]


class ModelReferenceBinding(BaseModel):
    """Resolutions from the real job, recomputed independently at admission."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    base: GitId
    frame: GitId
    question: Digest
    writable: Digest


class ModelReferenceProof(BaseModel):
    """Output of the isolated checker. Never put the reference in the job."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    reference_id: Digest
    binding: ModelReferenceBinding
    tree: GitId
    changed: Count
    outside: Count
    rc: int
    passed: Count
    failed: Count
    skipped: Count
