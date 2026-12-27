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
import json
import re
from collections.abc import Iterator
from enum import StrEnum

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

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

# A type that is not in ``EnumValueType`` names a record an import line brings in, or a tuple of them.
_RECORD = re.compile(
    r"^(?:(?P<one>[A-Z][A-Za-z0-9_]*)|tuple\[(?P<many>[A-Z][A-Za-z0-9_]*), \.\.\.\])$"
)
_PRIMITIVES = frozenset(member.value for member in EnumValueType)


def record_name(type_name: str) -> str:
    """The record a type names, or an empty text for a primitive type."""
    if type_name in _PRIMITIVES:
        return ""
    found = _RECORD.match(type_name)
    if found is None:
        raise ValueError(f"not a primitive, a record or a tuple of one: {type_name!r}")
    return found["one"] or found["many"]


def _checked_type(type_name: str) -> str:
    record_name(type_name)
    return type_name


class ModelTypedValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    type: str
    value: (
        Scalar
        | tuple[int, ...]
        | tuple[str, ...]
        | tuple[JsonValue, ...]
        | dict[str, JsonValue]
    )

    @model_validator(mode="before")
    @classmethod
    def _lists_are_tuples(cls, data: object) -> object:
        if isinstance(data, dict) and isinstance(data.get("value"), list):
            data = {**data, "value": tuple(data["value"])}
        return data

    @model_validator(mode="after")
    def _matches_type(self) -> ModelTypedValue:
        value = self.value
        if record_name(self.type):
            # Only the type itself can judge a record; the import test asks it before the first model call.
            return self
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
        }[EnumValueType(self.type)]
        if not matches:
            raise ValueError(f"value {value!r} is not of type {self.type}")
        return self

    def canonical(self) -> str:
        return json.dumps(self.value, sort_keys=True)

    def literal(self) -> str:
        """The value as Python source; a record is read from its JSON by its own type."""
        if record_name(self.type):
            return f"_TypeAdapter({self.type}).validate_json({self.canonical()!r}, strict=True)"
        return repr(list(self.value) if isinstance(self.value, tuple) else self.value)


class ModelParameter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=_NAME)
    type: str

    _known_type = field_validator("type")(_checked_type)


class ModelArgument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=_NAME)
    value: ModelTypedValue


class ModelStatedCall(BaseModel):
    """One call a right body makes: the function and the value of each of its parameters."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    function: str = Field(pattern=_NAME)
    arguments: tuple[ModelArgument, ...]

    def by_name(self) -> dict[str, tuple[str, str]]:
        return {a.name: (a.value.type, a.value.canonical()) for a in self.arguments}

    def text(self) -> str:
        args = ", ".join(f"{a.name}={a.value.value!r}" for a in self.arguments)
        return f"{self.function}({args})"


class ModelCallAlternative(BaseModel):
    """Another set of calls a right body may make, allowed by name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=_NAME)
    calls: tuple[ModelStatedCall, ...]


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
    returns_type: str | None = Field(
        default=None,
        description="Written by the loop only: any value of this type, and no error.",
    )
    source: EnumCheckSource
    calls: tuple[ModelStatedCall, ...] | None = Field(
        default=None,
        description="The calls a right body makes; an empty list says it makes none.",
    )
    alternatives: tuple[ModelCallAlternative, ...] = Field(
        default=(),
        description="Other named sets of calls; without one, a stated call may not be left out.",
    )

    def call_ways(self) -> tuple[tuple[ModelStatedCall, ...], ...]:
        """Every allowed set of calls; empty when the check states none."""
        if self.calls is None:
            return ()
        return (self.calls, *(a.calls for a in self.alternatives))

    def stated_calls(self) -> Iterator[ModelStatedCall]:
        for way in self.call_ways():
            yield from way

    def values(self) -> Iterator[tuple[str, ModelTypedValue]]:
        """Every value of the check, with the words that name it."""
        for argument in self.arguments:
            yield f"input {argument.name}", argument.value
        if self.expected is not None:
            yield "expected result", self.expected
        for call in self.stated_calls():
            for argument in call.arguments:
                yield f"call {call.function} input {argument.name}", argument.value

    @model_validator(mode="after")
    def _one_expectation(self) -> ModelDoneCheck:
        expectations = (self.expected, self.expected_error, self.returns_type)
        if sum(e is not None for e in expectations) != 1:
            raise ValueError(
                f"check {self.id} needs exactly one of expected and expected_error"
            )
        if self.expected_error is not None:
            error = getattr(builtins, self.expected_error, None)
            if not (isinstance(error, type) and issubclass(error, Exception)):
                raise ValueError(f"check {self.id}: not a builtin error name")
        if not self.requirements:
            raise ValueError(f"check {self.id} names no requirement")
        names = [a.name for a in self.alternatives]
        if names and self.calls is None:
            raise ValueError(f"check {self.id} names alternatives but states no calls")
        if len(set(names)) != len(names):
            raise ValueError(f"check {self.id}: alternative names must be unique")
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
    if any(alias.name == "*" for alias in body[0].names):
        raise ValueError(f"an import line names what it imports: {line!r}")
    if isinstance(body[0], ast.ImportFrom) and body[0].module == "__future__":
        raise ValueError(f"a future import is written by the program: {line!r}")


class ModelFunctionSpec(ModelLevelSpec):
    name: str = Field(pattern=_NAME)
    parameters: tuple[ModelParameter, ...]
    result: str
    errors: tuple[str, ...] = ()
    calls: tuple[str, ...] = ()
    wrong_body: str = Field(
        min_length=1,
        description="A planted wrong body its checks must refuse before they count.",
    )
    more_wrong_bodies: tuple[str, ...] = Field(
        default=(),
        description="Further wrong versions; a check counts when any one fails at its assertion.",
    )

    def wrong_versions(self) -> tuple[str, ...]:
        return (self.wrong_body, *self.more_wrong_bodies)

    _known_result = field_validator("result")(_checked_type)

    def signature(self) -> str:
        params = ", ".join(f"{p.name}: {p.type}" for p in self.parameters)
        return f"def {self.name}({params}) -> {self.result}:"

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
                if check.returns_type is not None:
                    raise ValueError(
                        f"check {check.id}: a check names its expected value or error"
                    )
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
        self._refuse_level_calls()
        self._refuse_wrong_types({f.name: f for f in functions})
        self._refuse_wrong_calls({f.name: f for f in functions})
        return self

    def imported_names(self) -> set[str]:
        return {
            alias.asname or alias.name
            for line in self.imports
            for node in ast.parse(line).body
            if isinstance(node, ast.Import | ast.ImportFrom)
            for alias in node.names
        }

    def checks(self) -> Iterator[ModelDoneCheck]:
        for part in self.parts:
            for function in part.functions:
                yield from function.done
            yield from part.level.done
        yield from self.workflow.done
        yield from self.runtime.done

    def record_types(self) -> tuple[str, ...]:
        """Every record the signatures and values name, in one order."""
        types = [
            t
            for f in self.functions().values()
            for t in (*(p.type for p in f.parameters), f.result)
        ]
        types += [value.type for c in self.checks() for _, value in c.values()]
        return tuple(sorted({name for t in types if (name := record_name(t))}))

    def _refuse_wrong_types(self, specs: dict[str, ModelFunctionSpec]) -> None:
        if missing := sorted(set(self.record_types()) - self.imported_names()):
            raise ValueError(f"no import line brings in the type {missing}")
        for check in self.checks():
            spec = specs[check.function]
            declared = {p.name: p.type for p in spec.parameters}
            given = {a.name: a.value.type for a in check.arguments}
            if given != declared:
                raise ValueError(
                    f"check {check.id}: inputs {given} are not the parameters {declared}"
                )
            if check.expected is not None and check.expected.type != spec.result:
                raise ValueError(
                    f"check {check.id} expects {check.expected.type}, "
                    f"{spec.name} returns {spec.result}"
                )

    def _refuse_level_calls(self) -> None:
        """A level above the function runs real callees, so no test there can assert a call."""
        levels = (*(p.level for p in self.parts), self.workflow, self.runtime)
        for spec in levels:
            for check in spec.done:
                if check.calls is not None:
                    raise ValueError(
                        f"check {check.id} states calls; only a function check asserts them"
                    )

    def _refuse_wrong_calls(self, specs: dict[str, ModelFunctionSpec]) -> None:
        for spec in specs.values():
            callees = {c for c in spec.calls if c in specs and c != spec.name}
            for check in spec.done:
                if callees and check.calls is None:
                    raise ValueError(
                        f"check {check.id}: {spec.name} calls {sorted(callees)}, "
                        "so the calls of a right body are stated"
                    )
                for call in check.stated_calls():
                    if call.function not in callees:
                        raise ValueError(
                            f"check {check.id}: {spec.name} does not call {call.function}"
                        )
                    declared = {p.name: p.type for p in specs[call.function].parameters}
                    if {k: v[0] for k, v in call.by_name().items()} != declared:
                        raise ValueError(
                            f"check {check.id}: the call {call.text()} does not match "
                            f"the parameters {declared}"
                        )

    def call_without_value(self) -> tuple[str, str] | None:
        """The first stated call the called function's own checks hold no value for."""
        specs = self.functions()
        for spec in specs.values():
            for check in spec.done:
                for call in check.stated_calls():
                    held = [
                        {
                            a.name: (a.value.type, a.value.canonical())
                            for a in own.arguments
                        }
                        for own in specs[call.function].done
                    ]
                    if call.by_name() not in held:
                        return call.function, (
                            f"check {check.id} states the call {call.text()}, "
                            f"for which the checks of {call.function} hold no value"
                        )
        return None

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
    "ModelStatedCall",
    "ModelTypedValue",
    "record_name",
]
