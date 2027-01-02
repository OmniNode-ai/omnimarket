# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The answer of the declaration reading, and the node's request and result."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_declaration_reading import EnumDeclarationReading


class ModelDeclarationAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reading: EnumDeclarationReading
    outcome: str | None
    citation_candidates: tuple[str, ...]


class ModelLaneDeclarationLineComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line: str
    markers: tuple[str, ...]
    outcome_vocabulary: frozenset[str]


class ModelLaneDeclarationLineComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_declaration: ModelDeclarationAnswer


class ModelDeclarationMarkers(BaseModel):
    """The words that begin a declaration line, in the order of the closer's contract.

    It reads the closer's ``config`` section; the other keys of that section are not its concern.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    declaration_markers: Annotated[
        tuple[Annotated[str, Field(min_length=1)], ...], Field(min_length=1)
    ]
