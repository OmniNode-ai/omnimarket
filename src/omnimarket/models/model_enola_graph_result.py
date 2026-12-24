# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed result of one Enola reading, shared by the node and its readers (OMN-27611)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EnolaFindingType = Literal[
    "CONTRACT_HANDLER_GONE",
    "HANDLER_WITHOUT_CONTRACT",
    "HANDLER_WITHOUT_TEST",
    "CODE_UNREACHED",
    "CODE_TESTS_ONLY",
    "DISPATCH_TARGET_UNKNOWN",
    "SIGNATURE_BREAKS_CALLER",
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelEnolaPlace(_Frozen):
    path: str
    line: int = Field(ge=1)
    note: str = ""


class ModelEnolaFinding(_Frozen):
    """One claim. ``unknown_reason`` is set when the graph could not settle it."""

    finding_type: EnolaFindingType
    repo: str
    file_path: str
    line: int = Field(ge=1)
    symbol: str
    detail: str
    evidence: tuple[ModelEnolaPlace, ...] = ()
    unknown_reason: str | None = None


class ModelEnolaCoverage(_Frozen):
    """What the graph held, so an empty list is never read as a clean one."""

    facts: int = 0
    symbols: int = 0
    contracts_with_handlers: int = 0
    handler_references: int = 0
    handler_references_resolved: int = 0
    dispatch_tables: int = 0
    files_seen: int = 0
    files_parsed: int = 0


class ModelEnolaCallSite(_Frozen):
    """One use of a changed name, at the line that makes it."""

    path: str
    line: int = Field(ge=1)
    caller: str
    is_test: bool = False


class ModelEnolaCallers(_Frozen):
    """Who uses one name that changed since the base commit.

    ``line`` to ``end_line`` is the definition, and it and the sites are numbered as
    at the head commit, or as at the base commit when the name was removed.
    """

    symbol: str
    path: str
    line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    change: Literal["added", "changed", "removed"]
    sites: tuple[ModelEnolaCallSite, ...] = ()
    total: int = Field(default=0, ge=0, description="Sites before the limit.")


class ModelEnolaGraphResult(_Frozen):
    correlation_id: str
    status: Literal["completed", "refused", "failed"]
    reason: str = ""
    repo: str = ""
    sha: str = ""
    base_sha: str | None = None
    tool_version: str = ""
    extractor_version: str = ""
    binary_sha256: str = ""
    snapshot_id: str = ""
    seconds: float = 0.0
    coverage: ModelEnolaCoverage = ModelEnolaCoverage()
    totals: dict[str, int] = Field(
        default_factory=dict, description="Findings per type before the limit."
    )
    unknown_totals: dict[str, int] = Field(default_factory=dict)
    findings: tuple[ModelEnolaFinding, ...] = ()
    unknowns: tuple[ModelEnolaFinding, ...] = ()
    callers: tuple[ModelEnolaCallers, ...] = Field(
        default=(),
        description="One entry per name changed since base_sha; empty with no base.",
    )
