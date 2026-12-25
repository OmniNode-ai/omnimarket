# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write, by program, everything of a generated node that follows from its spec (OMN-28368).

Pure text rendering: no file access, no model call. The same spec gives the same bytes.
"""

from __future__ import annotations

import keyword
import re

from omnimarket.models.model_codegen_spec import (
    ModelCodegenDeclaredField,
    ModelCodegenSpec,
    ModelDecisionFrame,
)

# Declared contract type -> Python annotation; both spellings of a type share one.
# ``object`` and ``dict`` declare a mapping and no members, so the values stay
# ``object``; ``list``, ``array`` and ``tuple`` declare no item type either.
_TYPE_TABLE: dict[str, str] = {
    "str": "str",
    "string": "str",
    "int": "int",
    "integer": "int",
    "bool": "bool",
    "boolean": "bool",
    "float": "float",
    "number": "float",
    "uuid": "UUID",
    "UUID": "UUID",
    "datetime": "datetime",
    "object": "dict[str, object]",
    "dict": "dict[str, object]",
    "list": "list[object]",
    "array": "list[object]",
    "tuple": "tuple[object, ...]",
}

# An enum that declares no members is a string: no member is invented.
_ENUM = "enum"

_RESERVED_NAMES = frozenset(
    {"str", "int", "bool", "float", "object", "dict", "list", "tuple"}
    | {"UUID", "datetime", "model_config"}
)

_CONTAINER_RE = re.compile(r"^(?P<outer>list|dict)\[(?P<inner>.+)\]$")


class UnknownFieldTypeError(ValueError):
    """A declared field type the table does not hold."""

    def __init__(self, field: str, type_name: str) -> None:
        super().__init__(f"field '{field}' declares unknown type '{type_name}'")
        self.field = field
        self.type_name = type_name


class UnusableFieldNameError(ValueError):
    """A declared field name that cannot be an attribute of a model."""

    def __init__(self, field: str) -> None:
        super().__init__(f"field '{field}' is not a usable attribute name")
        self.field = field


def package_stem(node_name: str) -> str:
    """Snake-case stem naming the generated node, without the ``node_`` prefix."""
    chars: list[str] = []
    for index, char in enumerate(node_name):
        if char.isupper() and index > 0:
            chars.append("_")
        chars.append(char.lower())
    stem = "".join(chars)
    return stem[len("node_") :] if stem.startswith("node_") else stem


def _annotation(name: str, declared: str) -> str:
    """The Python annotation of one declared type name."""
    text = declared.strip()
    if text in _TYPE_TABLE:
        return _TYPE_TABLE[text]
    container = _CONTAINER_RE.match(text)
    if container is not None:
        inner = container.group("inner")
        if container.group("outer") == "list":
            return f"list[{_annotation(name, inner)}]"
        key, separator, value = inner.partition(",")
        if separator and key.strip() in ("str", "string"):
            return f"dict[str, {_annotation(name, value)}]"
    if text.endswith("| null"):
        return f"{_annotation(name, text.removesuffix('| null'))} | None"
    raise UnknownFieldTypeError(name, declared)


def _field_type(name: str, field: ModelCodegenDeclaredField) -> str:
    """The annotation of one field, with its enum members, items and nullability."""
    declared = field.type
    nullable = field.nullable
    if isinstance(declared, list):
        others = [item for item in declared if item != "null"]
        if len(others) != 1:
            raise UnknownFieldTypeError(name, str(declared))
        nullable = nullable or len(others) != len(declared)
        declared = others[0]
    base = declared.removesuffix("| null").strip()
    nullable = nullable or base != declared.strip()
    if base == _ENUM:
        annotation = f"Literal[{', '.join(map(repr, field.enum))}]"
        if not field.enum:
            annotation = "str"
    elif field.items is not None and base in ("list", "array"):
        item = field.items.get("type")
        if set(field.items) != {"type"} or not isinstance(item, str):
            raise UnknownFieldTypeError(name, f"{base} of {field.items}")
        annotation = f"list[{_annotation(name, item)}]"
    else:
        annotation = _annotation(name, base)
    if field.schema_ref:
        raise UnknownFieldTypeError(name, field.schema_ref)
    if nullable and not annotation.endswith("| None"):
        annotation = f"{annotation} | None"
    return annotation


def _field_line(name: str, field: ModelCodegenDeclaredField) -> str:
    if (
        not name.isidentifier()
        or keyword.iskeyword(name)
        or name.startswith("_")
        or name in _RESERVED_NAMES
    ):
        raise UnusableFieldNameError(name)
    annotation = _field_type(name, field)
    required = field.required is True or (
        field.required is None and field.default is None
    )
    if required:
        return f"    {name}: {annotation}\n"
    if field.default is None and not annotation.endswith("| None"):
        annotation = f"{annotation} | None"
    return f"    {name}: {annotation} = {field.default!r}\n"


def _model_class(
    class_name: str, fields: dict[str, ModelCodegenDeclaredField], what: str
) -> str:
    lines = "".join(_field_line(name, field) for name, field in fields.items())
    return (
        f"class {class_name}(BaseModel):\n"
        f'    """{what} of the node."""\n'
        "\n"
        '    model_config = ConfigDict(frozen=True, extra="forbid")\n'
        "\n"
        f"{lines}"
    )


def _import_block(body: str) -> str:
    """The imports the rendered models need, in a fixed order."""
    lines = ["from __future__ import annotations", ""]
    if re.search(r"\bdatetime\b", body):
        lines.append("from datetime import datetime")
    if "Literal[" in body:
        lines.append("from typing import Literal")
    if re.search(r"\bUUID\b", body):
        lines.append("from uuid import UUID")
    lines += ["", "from pydantic import BaseModel, ConfigDict"]
    return "\n".join(lines) + "\n"


def model_names(spec: ModelCodegenSpec) -> tuple[str, str]:
    """The request and result class names of a spec."""
    return f"Model{spec.node_name}Request", f"Model{spec.node_name}Result"


def render_decision_frame(spec: ModelCodegenSpec) -> ModelDecisionFrame:
    """Render the models, the handler class and the decision signature.

    Raises:
        UnknownFieldTypeError: a declared type is not in the table.
        UnusableFieldNameError: a declared name cannot be a model attribute.
    """
    request, result = model_names(spec)
    classes = (
        _model_class(request, spec.inputs, "The declared input")
        + "\n\n"
        + _model_class(result, spec.outputs, "The declared output")
    )
    models_source = _import_block(classes) + "\n\n" + classes
    stem = package_stem(spec.node_name)
    handler_imports = (
        "from __future__ import annotations\n"
        "\n"
        f"from ..models.model_{stem} import {request}, {result}\n"
    )
    handler_class = (
        f"class {spec.base_class}:\n"
        f'    """Base class of the generated node."""\n'
        "\n"
        "\n"
        f"class {spec.node_name}({spec.base_class}):\n"
        f'    """Handler of the {spec.node_name} node."""\n'
        "\n"
        f"    def {spec.handler_method}(self, request: {request}) -> {result}:\n"
        "        return decide(request)\n"
    )
    return ModelDecisionFrame(
        models_source=models_source,
        handler_imports=handler_imports,
        handler_class=handler_class,
        decide_signature=f"def decide(request: {request}) -> {result}:",
    )


def single_module(models_source: str, handler_source: str) -> str:
    """One module text for the type check: the models stand before the handler."""
    if not models_source:
        return handler_source
    body = "".join(
        line
        for line in handler_source.splitlines(keepends=True)
        if not line.startswith(("from __future__ ", "from ..models."))
    )
    return f"{models_source}\n\n{body.lstrip()}"


__all__ = [
    "UnknownFieldTypeError",
    "UnusableFieldNameError",
    "model_names",
    "package_stem",
    "render_decision_frame",
    "single_module",
]
