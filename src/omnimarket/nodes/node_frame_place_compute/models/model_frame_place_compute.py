# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_frame_place_compute."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.codegen.models import ModelGeneratedFile


class EnumPlaceOperation(StrEnum):
    """One closed set of the protocol."""

    TYPES_TO_SHARED = "types_to_shared"
    OPEN_FUNCTION = "open_function"
    BODY = "body"


class EnumPlaceRefusal(StrEnum):
    """One closed set of the protocol."""

    PATH_OUTSIDE_TREE = "path_outside_tree"
    PATH_NAMED_TWICE = "path_named_twice"
    FILE_DIGEST_MISMATCH = "file_digest_mismatch"
    ANSWER_NAMED_TWICE = "answer_named_twice"
    ANSWER_DIGEST_MISMATCH = "answer_digest_mismatch"
    FILE_NOT_GIVEN = "file_not_given"
    ANSWER_NOT_GIVEN = "answer_not_given"
    SOURCE_DOES_NOT_PARSE = "source_does_not_parse"
    WILDCARD_IMPORT = "wildcard_import"
    ANSWER_NOT_ONE_FUNCTION = "answer_not_one_function"
    DEFINITION_NOT_FOUND = "definition_not_found"
    DEFINITION_TWICE = "definition_twice"
    TARGET_NOT_OPEN = "target_not_open"
    REPLACED_DIGEST_MISMATCH = "replaced_digest_mismatch"
    ANSWER_SIGNATURE_DIFFERS = "answer_signature_differs"
    ANSWER_STILL_OPEN = "answer_still_open"
    SOURCE_NOT_ONE_DEFINITION = "source_not_one_definition"
    SOURCE_NOT_OPEN = "source_not_open"
    IMPORT_LINE_MISSING = "import_line_missing"
    IMPORT_CONFLICT = "import_conflict"
    IMPORT_LINE_COMMENTED = "import_line_commented"
    MODULE_DOES_NOT_COMPILE = "module_does_not_compile"
    UNRESOLVED_NAME = "unresolved_name"
    LINES_AMBIGUOUS = "lines_ambiguous"
    PLACEMENT_NOT_FAITHFUL = "placement_not_faithful"


class EnumPlaceClause(StrEnum):
    """One closed set of the protocol."""

    EXPECTED_TREE = "expected_tree"
    BINDING = "binding"


class ModelPlaceFile(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file: ModelGeneratedFile
    sha256: str


class ModelPlaceAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer_id: str
    text: str
    sha256: str


class ModelPlaceImport(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    module: str
    name: str
    alias: str = ""


class ModelPlaceOperation(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumPlaceOperation
    path: str
    name: str
    imports: tuple[ModelPlaceImport, ...]
    source: str = ""
    before_class: str = ""
    answer_id: str = ""
    replaces_sha256: str = ""


class ModelPlaceRefusal(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumPlaceRefusal
    path: str
    name: str
    clause: EnumPlaceClause | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ModelPlaceRange(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relative_path: str
    present_first: int
    present_last: int
    returned_first: int
    returned_last: int


class ModelPlaceLines(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    first: int
    last: int
    count: int


class ModelPlaceText(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    refusal: ModelPlaceRefusal | None


class ModelFramePlaceComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: tuple[ModelPlaceFile, ...]
    answers: tuple[ModelPlaceAnswer, ...]
    placements: tuple[ModelPlaceOperation, ...]


class ModelFramePlaceComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    files: tuple[ModelGeneratedFile, ...]
    ranges: tuple[ModelPlaceRange, ...]
    refusal: ModelPlaceRefusal | None
    digest: str
