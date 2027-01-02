# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and answer of the operation that writes a contract's models as Swift types."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameEnum,
    ModelFrameRecord,
    ModelFrameRefusal,
)

_STRICT = ConfigDict(frozen=True, extra="forbid")


class ModelNodeFrameSwiftRequest(BaseModel):
    """The module text that holds a contract's records and string enums."""

    model_config = _STRICT

    models_source: str = Field(min_length=1)


class ModelSwiftUnionMember(BaseModel):
    """One end of a union: the word its tag holds and its other fields."""

    model_config = _STRICT

    word: str
    record: ModelFrameRecord


class ModelSwiftUnion(BaseModel):
    """A model that is one of several closed records, chosen by the word in its tag field."""

    model_config = _STRICT

    name: str
    tag: str
    members: tuple[ModelSwiftUnionMember, ...]


class ModelNodeFrameSwiftResult(BaseModel):
    """The Swift text of every declared type with what was read for it, or the refusal and no text."""

    model_config = _STRICT

    swift_source: str = ""
    records: tuple[ModelFrameRecord, ...] = ()
    enums: tuple[ModelFrameEnum, ...] = ()
    unions: tuple[ModelSwiftUnion, ...] = ()
    refusals: tuple[ModelFrameRefusal, ...] = ()
