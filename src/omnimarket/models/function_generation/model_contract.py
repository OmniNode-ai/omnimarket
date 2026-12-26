# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one typed contract of a generation run: every rule, limit of behaviour and expected value (OMN-28423).

A program writes the signature, the test file of each level, the stand-ins and each prompt from it; the model
writes one function body. Nothing of the contract lives in a handler. Validation refuses, before any model call,
an item without a check, a requirement no check names, a check that names no requirement, a value of the wrong
type and a call the contract does not hold.

It composes the declared code interface (``ModelCodeInterface``) rather than extending ``ModelCodeName``, whose
``signature`` and ``requirement`` are caller text while here the program derives both from typed fields.
``ModelCodegenSpec`` holds one free-text rule per node and ``ModelTicketContract`` acceptance is per ticket, so
neither carries a per-function definition of done.
"""

from __future__ import annotations

import ast
import builtins
import hashlib
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_code_job import (
    EnumCodeNodeKind,
    ModelCodeInterface,
    ModelCodeName,
)

_NAME = r"^[a-z_][a-z0-9_]*$"


class EnumValueType(StrEnum):
    INT = "int"
    FLOAT = "float"
    STR = "str"
    BOOL = "bool"
    LIST_INT = "list[int]"
    LIST_STR = "list[str]"
    NONE = "None"


class EnumCheckSource(StrEnum):
    """Where an expected value comes from. The model that writes the code is never one."""

    RULE = "rule"
    RECORDED_DATA = "recorded_data"
    INDEPENDENT_WRITER = "independent_writer"


Scalar = bool | int | float | str | None


class ModelTypedValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    type: EnumValueType
    value: Scalar | tuple[int, ...] | tuple[str, ...]

    @model_validator(mode="before")
    @classmethod
    def _lists_are_tuples(cls, data: object) -> object:
        if isinstance(data, dict) and isinstance(data.get("value"), list):
            data = {**data, "value": tuple(data["value"])}
        if isinstance(data, dict) and isinstance(data.get("type"), str):
            data = {**data, "type": EnumValueType(data["type"])}
        return data

    @model_validator(mode="after")
    def _matches_type(self) -> ModelTypedValue:
        value = self.value
        matches = {
            EnumValueType.INT: type(value) is int,
            EnumValueType.FLOAT: type(value) is float,
            EnumValueType.STR: type(value) is str,
            EnumValueType.BOOL: type(value) is bool,
            EnumValueType.LIST_INT: isinstance(value, tuple)
            and all(type(item) is int for item in value),
            EnumValueType.LIST_STR: isinstance(value, tuple)
            and all(type(item) is str for item in value),
            EnumValueType.NONE: value is None,
        }[self.type]
        if not matches:
            raise ValueError(f"value {value!r} is not of type {self.type.value}")
        return self

    def literal(self) -> str:
        """The value as Python source."""
        return repr(list(self.value) if isinstance(self.value, tuple) else self.value)


class ModelParameter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=_NAME)
    type: EnumValueType


class ModelArgument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=_NAME)
    value: ModelTypedValue


class ModelRequirement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int = Field(ge=1)
    text: str = Field(min_length=1)


class ModelDoneCheck(BaseModel):
    """One typed check: what it proves, the input, the expected result or error, and where that comes from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=_NAME)
    function: str = Field(pattern=_NAME, description="The function the check calls.")
    requirements: tuple[int, ...]
    arguments: tuple[ModelArgument, ...]
    expected: ModelTypedValue | None = None
    expected_error: str | None = None
    source: EnumCheckSource

    @model_validator(mode="after")
    def _one_expectation(self) -> ModelDoneCheck:
        if (self.expected is None) == (self.expected_error is None):
            raise ValueError(
                f"check {self.id} needs exactly one of expected and expected_error"
            )
        if self.expected_error is not None:
            error = getattr(builtins, self.expected_error, None)
            if not (isinstance(error, type) and issubclass(error, Exception)):
                raise ValueError(f"check {self.id}: not a builtin error name")
        if not self.requirements:
            raise ValueError(f"check {self.id} names no requirement")
        return self


class ModelLevelSpec(BaseModel):
    """The definition of done of one level: numbered requirements and the checks that prove them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requirements: tuple[ModelRequirement, ...]
    done: tuple[ModelDoneCheck, ...]


def _refuse_gaps(item: str, spec: ModelLevelSpec) -> None:
    if not spec.done:
        raise ValueError(f"{item} has no check")
    numbers = {requirement.number for requirement in spec.requirements}
    named = {number for check in spec.done for number in check.requirements}
    if unnamed := sorted(numbers - named):
        raise ValueError(f"{item}: no check names requirement {unnamed}")
    if unknown := sorted(named - numbers):
        raise ValueError(f"{item}: a check names an unknown requirement {unknown}")


def _refuse_non_import(line: str) -> None:
    try:
        body = ast.parse(line).body
    except SyntaxError:
        body = []
    one = len(body) == 1 and "\n" not in line
    if not one or not isinstance(body[0], ast.Import | ast.ImportFrom):
        raise ValueError(f"not one import statement: {line!r}")
    if isinstance(body[0], ast.ImportFrom) and body[0].module == "__future__":
        raise ValueError(f"a future import is written by the program: {line!r}")


class ModelFunctionSpec(ModelLevelSpec):
    name: str = Field(pattern=_NAME)
    parameters: tuple[ModelParameter, ...]
    result: EnumValueType
    errors: tuple[str, ...] = ()
    calls: tuple[str, ...] = ()
    wrong_body: str = Field(
        min_length=1,
        description="A planted wrong body its checks must refuse before they count.",
    )

    def signature(self) -> str:
        params = ", ".join(f"{p.name}: {p.type.value}" for p in self.parameters)
        return f"def {self.name}({params}) -> {self.result.value}:"

    def rule(self) -> str:
        lines = [f"{r.number}. {r.text}" for r in self.requirements]
        if self.errors:
            lines.append(f"Declared errors: {', '.join(self.errors)}")
        return "\n".join(lines)


class ModelPartSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=_NAME)
    functions: tuple[ModelFunctionSpec, ...] = Field(min_length=1)
    level: ModelLevelSpec


class ModelGenerationContract(BaseModel):
    """The whole run request's contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task: str = Field(min_length=1)
    imports: tuple[str, ...] = Field(
        default=(),
        description="One import statement each, for every name from outside the module that a body may use.",
    )
    parts: tuple[ModelPartSpec, ...] = Field(min_length=1)
    workflow: ModelLevelSpec
    runtime: ModelLevelSpec

    @model_validator(mode="after")
    def _complete(self) -> ModelGenerationContract:
        for line in self.imports:
            _refuse_non_import(line)
        functions = [f for part in self.parts for f in part.functions]
        names = [f.name for f in functions]
        if len(set(names)) != len(names):
            raise ValueError("function names must be unique")
        if len({p.name for p in self.parts}) != len(self.parts):
            raise ValueError("part names must be unique")
        levels = [
            *((f"function {f.name}", f) for f in functions),
            *((f"part {p.name}", p.level) for p in self.parts),
            ("workflow", self.workflow),
            ("runtime", self.runtime),
        ]
        ids: list[str] = []
        for item, spec in levels:
            _refuse_gaps(item, spec)
            ids.extend(check.id for check in spec.done)
            for check in spec.done:
                if check.function not in names:
                    raise ValueError(
                        f"{item}: check {check.id} calls an unknown function"
                    )
        if len(set(ids)) != len(ids):
            raise ValueError("check ids must be unique")
        for function in functions:
            own = {check.function for check in function.done}
            if own != {function.name}:
                raise ValueError(f"function {function.name}: its checks call it only")
            if unknown := sorted(
                c for c in function.calls if c not in names and not hasattr(builtins, c)
            ):
                raise ValueError(
                    f"function {function.name} calls what the contract does not hold: {unknown}"
                )
        return self

    def functions(self) -> dict[str, ModelFunctionSpec]:
        return {f.name: f for part in self.parts for f in part.functions}

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()

    def code_interface(self) -> ModelCodeInterface:
        return ModelCodeInterface(
            summary=self.task,
            names=tuple(
                ModelCodeName(
                    name=f.name,
                    signature=f.signature(),
                    requirement=f.rule(),
                    node_kind=EnumCodeNodeKind.COMPUTE,
                    path="module.py",
                    calls=tuple(c for c in f.calls if not hasattr(builtins, c)),
                )
                for f in self.functions().values()
            ),
        )


__all__ = [
    "EnumCheckSource",
    "EnumValueType",
    "ModelArgument",
    "ModelDoneCheck",
    "ModelFunctionSpec",
    "ModelGenerationContract",
    "ModelLevelSpec",
    "ModelParameter",
    "ModelPartSpec",
    "ModelRequirement",
    "ModelTypedValue",
]
