# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared, immutable models of a code job's declared interface, size and limit (OMN-28244).

A code job declares the names it must write. Its size of work is computed from that declaration, never taken from a
caller, and is compared with a limit the settings store holds per served model. No limit value is written here.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from omnimarket.models.overlay_store.model_overlay_store import document_digest


class EnumCodeNodeKind(StrEnum):
    """The node kind that owns a declared name; a split groups by it first."""

    COMPUTE = "compute"
    REDUCER = "reducer"
    EFFECT = "effect"
    ORCHESTRATOR = "orchestrator"


class ModelCodeName(BaseModel):
    """One function or class the job must write."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)?$")
    signature: str = Field(min_length=1)
    requirement: str = Field(min_length=1)
    node_kind: EnumCodeNodeKind
    path: str = Field(min_length=1, description="Worktree-relative module file.")
    calls: tuple[str, ...] = Field(
        default=(), description="Other declared names this one calls."
    )
    new_constants: tuple[str, ...] = Field(
        default=(),
        description="Module constants this name's requirement asks for; written by the same part.",
    )


class ModelCodeInterface(BaseModel):
    """The declared interface of a code job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(
        default="",
        description="Served model the job is to be sized for; empty reads its limit as unknown.",
    )
    summary: str = Field(default="", description="What the whole change is for.")
    names: tuple[ModelCodeName, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_names(self) -> ModelCodeInterface:
        declared = [item.name for item in self.names]
        if len(set(declared)) != len(declared):
            raise ValueError("declared names must be unique")
        short = [name.rpartition(".")[2] for name in declared]
        if len(set(short)) != len(short):
            raise ValueError("declared names must be unique by their last part")
        constants = [c for item in self.names for c in item.new_constants]
        for constant in constants:
            if not constant.isidentifier():
                raise ValueError(f"new constant is not a Python identifier: {constant}")
        if len(set(constants)) != len(constants) or set(constants) & set(short):
            raise ValueError(
                "new constants must be unique and distinct from declared names"
            )
        for item in self.names:
            unknown = sorted(set(item.calls) - set(declared))
            if unknown:
                raise ValueError(
                    f"{item.name} calls names that are not declared: {', '.join(unknown)}"
                )
        return self


class ModelCodeNameSize(BaseModel):
    """The expected answer tokens of one declared name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    expected_answer_tokens: int = Field(ge=1)


class ModelSizeOfWork(BaseModel):
    """Size of a code job, computed from its declared interface."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    functions_to_write: int = Field(ge=1)
    expected_answer_tokens: int = Field(ge=1)
    per_name: tuple[ModelCodeNameSize, ...] = Field(min_length=1)
    estimator: str = Field(min_length=1, description="Rubric rule that sized it.")


class ModelCodeAnswerLimit(BaseModel):
    """One served model's limit on the expected answer of a single code call."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1)
    expected_answer_tokens: int = Field(ge=1)


class ModelCodeAnswerLimits(BaseModel):
    """The settings store document of the code answer limits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    limits: tuple[ModelCodeAnswerLimit, ...]


class EnumCodeLimitState(StrEnum):
    STORED = "stored"
    UNKNOWN = "unknown"


#: The settings store record that holds the limits, per served model.
CODE_ANSWER_LIMITS_OVERLAY_ID = "code_answer_size_limits"


class ModelCodeLimitRecord(BaseModel):
    """The settings store's record of the limits, as far as the limit's reader takes it (OMN-28659).

    The digest is checked as ``ModelOverlayStoreRecord`` checks it. A record that names no overlay, or states no
    revision, gives neither revision nor digest.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    document: dict[str, JsonValue]
    limits: ModelCodeAnswerLimits
    overlay_id: str | None = None
    revision: int | None = Field(default=None, ge=0, strict=True)
    digest: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _unnamed_gives_no_identity(cls, data: object) -> object:
        if not isinstance(data, Mapping):
            return data
        document = data.get("document")
        named = data if "overlay_id" in data else {"document": document}
        return {**named, "limits": document}

    @model_validator(mode="after")
    def _identity_fits(self) -> ModelCodeLimitRecord:
        stated = self.model_fields_set
        if "overlay_id" in stated and self.overlay_id != CODE_ANSWER_LIMITS_OVERLAY_ID:
            raise ValueError("the record names another overlay")
        if "digest" in stated and self.digest != document_digest(self.document):
            raise ValueError("the digest is not the document's hash")
        if "revision" not in stated:
            return self.model_copy(update={"digest": None})
        if self.revision is None or "digest" not in stated:
            raise ValueError("a revision is a whole number beside a digest")
        return self


class ModelCodeLimitReading(BaseModel):
    """What the settings store said about one model's limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumCodeLimitState
    model: str = ""
    expected_answer_tokens: int | None = None
    reason: str = Field(
        default="",
        description="Why the limit is unknown. store_not_declared: no store could be "
        "named, so nothing was asked; no_record: a store answered and holds none.",
    )
    #: Both from the record the limit was read from, or neither. A reader built before OMN-28659 refuses them.
    revision: int | None = Field(default=None, ge=0)
    digest: str | None = Field(default=None, min_length=64, max_length=64)

    @model_validator(mode="after")
    def _validate_state(self) -> ModelCodeLimitReading:
        stored = self.state is EnumCodeLimitState.STORED
        if stored != (self.expected_answer_tokens is not None) or stored == bool(
            self.reason
        ):
            raise ValueError("a stored limit has a value; an unknown one has a reason")
        given = self.revision is not None
        if given != (self.digest is not None) or (given and not stored):
            raise ValueError("revision and digest come together, on a stored limit")
        return self


class EnumCodeFit(StrEnum):
    """Whether a code job fits one call. An unknown limit never reads as fits."""

    FITS = "fits"
    OVER = "over"
    LIMIT_UNKNOWN = "limit_unknown"


class ModelCodeMeasure(BaseModel):
    """A code job's size, the stored limit and whether it fits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    size_of_work: ModelSizeOfWork
    limit: ModelCodeLimitReading
    fit: EnumCodeFit


class ModelCodeSource(BaseModel):
    """One module file's source text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(min_length=1)
    source: str


__all__ = [
    "CODE_ANSWER_LIMITS_OVERLAY_ID",
    "EnumCodeFit",
    "EnumCodeLimitState",
    "EnumCodeNodeKind",
    "ModelCodeAnswerLimit",
    "ModelCodeAnswerLimits",
    "ModelCodeInterface",
    "ModelCodeLimitReading",
    "ModelCodeLimitRecord",
    "ModelCodeMeasure",
    "ModelCodeName",
    "ModelCodeNameSize",
    "ModelCodeSource",
    "ModelSizeOfWork",
]
