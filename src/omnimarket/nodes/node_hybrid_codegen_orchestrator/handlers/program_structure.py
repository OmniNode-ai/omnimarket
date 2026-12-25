# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write, by program, everything of a generated node that follows from its spec (OMN-28368).

Pure text rendering: no file access, no model call. The same spec gives the same bytes.
"""

from __future__ import annotations

import ast
import keyword
import re

from pydantic import ValidationError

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

# A row may hold one list of rows of its own, and no deeper.
_ROW_LEVELS = 2

_CONTAINER_RE = re.compile(r"^(?P<outer>list|dict)\[(?P<inner>.+)\]$")


class UnknownFieldTypeError(ValueError):
    """A declared field type the table does not hold."""

    def __init__(self, field: str, type_name: str) -> None:
        super().__init__(f"field '{field}' declares unknown type '{type_name}'")
        self.field = field
        self.type_name = type_name


class UnboundableFieldError(UnknownFieldTypeError):
    """A declared minimum or maximum on a field that is not a number."""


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


def _field_type(
    name: str, field: ModelCodegenDeclaredField, row_class: str | None = None
) -> str:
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
    if row_class is not None:
        if base not in ("list", "array"):
            raise UnknownFieldTypeError(name, f"rows on {base}")
        annotation = f"list[{row_class}]"
    elif base == _ENUM:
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


def _bound_arguments(
    name: str, field: ModelCodegenDeclaredField, annotation: str
) -> str:
    """``ge=`` and ``le=`` arguments of a declared minimum and maximum."""
    bounds = (("ge", field.minimum), ("le", field.maximum))
    declared = [(key, value) for key, value in bounds if value is not None]
    if not declared:
        return ""
    base = annotation.removesuffix(" | None")
    if base not in ("int", "float"):
        raise UnboundableFieldError(name, f"minimum or maximum on {base}")
    return ", ".join(
        f"{key}={int(value) if base == 'int' and value.is_integer() else value!r}"
        for key, value in declared
    )


def _field_line(
    name: str,
    field: ModelCodegenDeclaredField,
    *,
    bounded: bool = False,
    row_class: str | None = None,
) -> str:
    if (
        not name.isidentifier()
        or keyword.iskeyword(name)
        or name.startswith("_")
        or name in _RESERVED_NAMES
    ):
        raise UnusableFieldNameError(name)
    annotation = _field_type(name, field, row_class)
    required = field.required is True or (
        field.required is None and field.default is None
    )
    bounds = _bound_arguments(name, field, annotation) if bounded else ""
    if required:
        value = f" = Field({bounds})" if bounds else ""
        return f"    {name}: {annotation}{value}\n"
    if field.default is None and not annotation.endswith("| None"):
        annotation = f"{annotation} | None"
    default = repr(field.default)
    if bounds:
        default = f"Field(default={default}, {bounds})"
    return f"    {name}: {annotation} = {default}\n"


def _class_source(class_name: str, docstring: str, config: str, lines: str) -> str:
    return (
        f"class {class_name}(BaseModel):\n"
        f'    """{docstring}"""\n'
        "\n"
        f"    model_config = ConfigDict({config})\n"
        "\n"
        f"{lines}"
    )


def _row_class(
    rows: dict[str, str],
    prefix: str,
    name: str,
    field: ModelCodegenDeclaredField,
    *,
    bounded: bool,
    level: int = 1,
) -> str | None:
    """The row model of a list field that names its row fields, added to ``rows``.

    ``rows`` maps each class name to its source, nested classes first. Two lists that
    declare the same rows share one class, so one helper of the decision takes both.
    """
    try:
        declared = field.row_declaration()
    except ValidationError as error:
        raise UnknownFieldTypeError(name, f"rows {field.items}") from error
    if declared is None:
        return None
    if level > _ROW_LEVELS:
        raise UnknownFieldTypeError(name, "rows nested more than one level deep")
    stem = prefix + "".join(part.capitalize() for part in name.split("_"))
    lines = "".join(
        _field_line(
            sub_name,
            sub_field,
            bounded=bounded,
            row_class=_row_class(
                rows, stem, sub_name, sub_field, bounded=bounded, level=level + 1
            ),
        )
        for sub_name, sub_field in declared.fields.items()
    )
    # Strict mode takes no text for a number or a flag. It would also refuse the
    # text form of a UUID or a time, so a row that holds one is left lax.
    config = 'frozen=True, extra="forbid"'
    if not re.search(r"\b(UUID|datetime)\b", lines):
        config = f"{config}, strict=True"
    docstring = "One row of a declared list."
    class_name = f"{stem}Row"
    for known, source in rows.items():
        if source == _class_source(known, docstring, config, lines):
            return known
    if class_name in rows:
        raise UnusableFieldNameError(name)
    rows[class_name] = _class_source(class_name, docstring, config, lines)
    return class_name


def _model_class(
    class_name: str,
    fields: dict[str, ModelCodegenDeclaredField],
    what: str,
    *,
    bounded: bool,
    rows: dict[str, str],
    prefix: str,
) -> str:
    lines = "".join(
        _field_line(
            name,
            field,
            bounded=bounded,
            row_class=_row_class(rows, prefix, name, field, bounded=bounded),
        )
        for name, field in fields.items()
    )
    return _class_source(
        class_name, f"{what} of the node.", 'frozen=True, extra="forbid"', lines
    )


def _import_block(body: str, *, compact: bool) -> str:
    """The imports the rendered models need, in a fixed order."""
    lines = ["from __future__ import annotations", ""]
    if re.search(r"\bdatetime\b", body):
        lines.append("from datetime import datetime")
    if "Literal[" in body:
        lines.append("from typing import Literal")
    if re.search(r"\bUUID\b", body):
        lines.append("from uuid import UUID")
    names = "BaseModel, ConfigDict"
    if "= Field(" in body:
        names = f"{names}, Field"
    if not (compact and lines[-1] == ""):
        lines.append("")
    lines.append(f"from pydantic import {names}")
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
    compute = spec.archetype == "compute"
    rows: dict[str, str] = {}
    prefix = f"Model{spec.node_name}"
    declared = [
        _model_class(
            class_name, fields, what, bounded=compute, rows=rows, prefix=prefix
        )
        for class_name, fields, what in (
            (request, spec.inputs, "The declared input"),
            (result, spec.outputs, "The declared output"),
        )
    ]
    classes = "\n\n".join((*rows.values(), *declared))
    models_source = _import_block(classes, compact=compute) + "\n\n" + classes
    stem = package_stem(spec.node_name)
    handler_imports = (
        "from __future__ import annotations\n"
        "\n"
        f"from ..models.model_{stem} import {request}, {result}\n"
    )
    class_name = spec.handler_class_name
    method = (
        f"    def {spec.handler_method}(self, request: {request}) -> {result}:\n"
        "        return decide(request)\n"
    )
    docstring = f'    """Handler of the {spec.node_name} node."""\n'
    if compute:
        handler_class = f"class {class_name}:\n{docstring}\n{method}"
    else:
        handler_class = (
            f"class {spec.base_class}:\n"
            f'    """Base class of the generated node."""\n'
            "\n"
            "\n"
            f"class {class_name}({spec.base_class}):\n{docstring}\n{method}"
        )
    return ModelDecisionFrame(
        models_source=models_source,
        handler_imports=handler_imports,
        handler_class=handler_class,
        decide_signature=f"def decide(request: {request}) -> {result}:",
        row_models=tuple(rows),
    )


def single_module(models_source: str, handler_source: str) -> str:
    """One module text for the type check: the models stand before the handler."""
    if not models_source:
        return handler_source
    # Whole statements are dropped: the formatter may wrap the models import.
    dropped: set[int] = set()
    for node in ast.parse(handler_source).body:
        if isinstance(node, ast.ImportFrom) and (
            node.module == "__future__" or node.level
        ):
            dropped.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    body = "".join(
        line
        for number, line in enumerate(handler_source.splitlines(keepends=True), 1)
        if number not in dropped
    )
    return f"{models_source}\n\n{body.lstrip()}"


__all__ = [
    "UnboundableFieldError",
    "UnknownFieldTypeError",
    "UnusableFieldNameError",
    "model_names",
    "package_stem",
    "render_decision_frame",
    "single_module",
]
