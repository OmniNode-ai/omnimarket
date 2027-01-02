# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_node_frame_compute: the request, what was read from the protocol, and the written frame."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.codegen.models import ModelGeneratedFile
from omnimarket.models.model_code_job import EnumCodeNodeKind


class ModelFrameBody(BaseModel):
    """The stored answer for one decision: the source of one function."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(description="The decision (protocol method) the answer is for.")
    source: str


class ModelFrameVersionedReducer(BaseModel):
    """Which protocol method holds each rule of a reducer over row, row version and event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_fault: str = ""
    event_fault: str = ""
    first_refusal: str = ""
    result_row: str = ""
    intents: str = ""
    steps: dict[str, str] = Field(
        default_factory=dict, description="Event kind text to step method name."
    )
    result_record: str = ""


class ModelFramePick(BaseModel):
    """One field picked from an earlier decision's record result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: str
    parameter: str
    from_step: str
    field: str


class ModelNodeFrameComputeRequest(BaseModel):
    """One protocol, as source text, and the few declared facts of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_name: str = Field(min_length=1, pattern=r"^[A-Z][A-Za-z0-9]*$")
    node_kind: EnumCodeNodeKind
    protocol_name: str = Field(min_length=1)
    protocol_source: str = Field(
        min_length=1,
        description="Module text holding the protocol and the records it names.",
    )
    package_root: str = Field(
        default="omnimarket.nodes",
        pattern=r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$",
        description="Absolute import path the generated node package lies under.",
    )
    bodies: tuple[ModelFrameBody, ...] = ()
    versioned_reducer: ModelFrameVersionedReducer | None = None
    picks: tuple[ModelFramePick, ...] = Field(default=(), exclude_if=lambda v: not v)


class ModelFrameField(BaseModel):
    """A name, its type in its one written form, and its default source text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    type: str
    default: str | None = None
    keyword_only: bool = False


class ModelFrameRecord(BaseModel):
    """A record class declared beside the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    fields: tuple[ModelFrameField, ...]
    strict: bool = False


class ModelFrameEnum(BaseModel):
    """A string enum declared beside the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    members: tuple[tuple[str, str], ...]


class ModelFrameMethod(BaseModel):
    """One method of the protocol: one plain decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    parameters: tuple[ModelFrameField, ...]
    returns: str
    doc: str = ""


class ModelFrameRefusal(BaseModel):
    """Why the protocol cannot be expressed: the method, the parameter and the reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    method: str = ""
    parameter: str = ""
    reason: str


class ModelNodeFrameDecision(BaseModel):
    """One plain decision the frame leaves without a body."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    signature: str


class ModelFrameEntryPoint(BaseModel):
    """One proposed project entry point. No installer runs during generation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    group: Literal["onex.nodes", "onex.domain_plugins"]
    name: str
    target: str


class ModelFrameRegistration(BaseModel):
    """Exact registration targets and the paths the worker must reconcile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelFrameEntryPoint, ModelFrameEntryPoint]
    manual_files: tuple[str, ...]
    caller: str


class ModelNodeFrameComputeResult(BaseModel):
    """The written frame, or the refusals and nothing else."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: tuple[ModelGeneratedFile, ...] = ()
    handler_path: str = ""
    models_path: str = ""
    models_module: str = ""
    request_model: str = ""
    result_model: str = ""
    decisions: tuple[ModelNodeFrameDecision, ...] = ()
    refusals: tuple[ModelFrameRefusal, ...] = ()
    complete_files: tuple[ModelGeneratedFile, ...] = ()
    registration: ModelFrameRegistration | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


__all__ = [
    "ModelFrameBody",
    "ModelFrameEntryPoint",
    "ModelFrameEnum",
    "ModelFrameField",
    "ModelFrameMethod",
    "ModelFramePick",
    "ModelFrameRecord",
    "ModelFrameRefusal",
    "ModelFrameRegistration",
    "ModelFrameVersionedReducer",
    "ModelNodeFrameComputeRequest",
    "ModelNodeFrameComputeResult",
    "ModelNodeFrameDecision",
]
