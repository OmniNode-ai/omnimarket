# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one closed grammar of a contract's parameters, results and values (OMN-28423).

A type is a primitive, ``datetime``, a record or enum an import line brings in, ``tuple[X, ...]``,
``frozenset[X]`` or ``X | None``. It is read as a syntax tree; any other form is refused by name.
"""

from __future__ import annotations

import ast
import json
from datetime import datetime
from enum import StrEnum


class EnumValueType(StrEnum):
    INT = "int"
    FLOAT = "float"
    STR = "str"
    BOOL = "bool"
    LIST_INT = "list[int]"
    LIST_STR = "list[str]"
    NONE = "None"


DATETIME = "datetime"
_PRIMITIVE_NAMES = ("int", "float", "str", "bool")


def _refuse(type_name: str, form: str) -> ValueError:
    return ValueError(f"the type {type_name!r} cannot be stated: {form}")


def _node(type_name: str) -> ast.expr:
    try:
        return ast.parse(type_name, mode="eval").body
    except SyntaxError:
        raise _refuse(type_name, "it is no Python expression") from None


def _is_none(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _element(node: ast.expr, type_name: str) -> None:
    """A member of a tuple or frozenset: a primitive, datetime or a record."""
    if isinstance(node, ast.Name) and (
        node.id in (*_PRIMITIVE_NAMES, DATETIME) or node.id[:1].isupper()
    ):
        return
    raise _refuse(type_name, f"the member form {ast.unparse(node)!r}")


def _walk(node: ast.expr, type_name: str, *, optional: bool = True) -> None:
    if _is_none(node):
        return
    if isinstance(node, ast.Name):
        _element(node, type_name)
        return
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr) and optional:
        if _is_none(node.right) and not _is_none(node.left):
            _walk(node.left, type_name, optional=False)
            return
        raise _refuse(type_name, "a union other than X | None")
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        base, inner = node.value.id, node.slice
        if (
            base == "list"
            and isinstance(inner, ast.Name)
            and inner.id in ("int", "str")
        ):
            return
        if base == "frozenset":
            _element(inner, type_name)
            return
        if (
            base == "tuple"
            and isinstance(inner, ast.Tuple)
            and len(inner.elts) == 2
            and isinstance(inner.elts[1], ast.Constant)
            and inner.elts[1].value is Ellipsis
        ):
            _element(inner.elts[0], type_name)
            return
    raise _refuse(type_name, f"the form {ast.unparse(node)!r}")


def checked_type(type_name: str) -> str:
    """The type in its one written form, or a refusal that names the form."""
    node = _node(type_name)
    _walk(node, type_name)
    return ast.unparse(node)


def _names(type_name: str) -> list[str]:
    return [n.id for n in ast.walk(_node(type_name)) if isinstance(n, ast.Name)]


def record_name(type_name: str) -> str:
    """The record a type names, or an empty text when it names none."""
    checked_type(type_name)
    return next((n for n in _names(type_name) if n[:1].isupper()), "")


def uses_datetime(type_name: str) -> bool:
    return DATETIME in _names(type_name)


def uses_frozenset(type_name: str) -> bool:
    return "frozenset" in _names(type_name)


def _matches(node: ast.expr, value: object) -> bool:
    if _is_none(node):
        return value is None
    if isinstance(node, ast.BinOp):
        return value is None or _matches(node.left, value)
    if isinstance(node, ast.Name):
        if node.id[:1].isupper():
            # Only the type itself can judge a record; the import test asks it before the first call.
            return True
        if node.id == DATETIME:
            if type(value) is not str:
                return False
            try:
                return datetime.fromisoformat(value).utcoffset() is not None
            except ValueError:
                return False
        return type(value).__name__ == node.id
    if not (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)):
        raise _refuse(ast.unparse(node), "no value form")
    if not isinstance(value, tuple):
        return False
    inner = node.slice.elts[0] if isinstance(node.slice, ast.Tuple) else node.slice
    if node.value.id == "frozenset":
        keys = [json.dumps(item, sort_keys=True) for item in value]
        if len(set(keys)) != len(keys):
            return False
    return all(_matches(inner, item) for item in value)


def matches(type_name: str, value: object) -> bool:
    """Whether a JSON value is a value of the type; records are judged later by their own type."""
    return _matches(_node(type_name), value)


def canonical_value(type_name: str, value: object) -> object:
    """The value with every frozenset in its one order; a tuple keeps its own."""
    node = _node(type_name)
    if isinstance(node, ast.BinOp):
        node = node.left
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "frozenset"
        and isinstance(value, tuple)
    ):
        return tuple(sorted(value, key=lambda i: json.dumps(i, sort_keys=True)))
    return value


def _source(node: ast.expr, value: object) -> str:
    if value is None:
        return "None"
    if isinstance(node, ast.BinOp):
        return _source(node.left, value)
    if isinstance(node, ast.Name):
        if node.id == DATETIME:
            return f"datetime.fromisoformat({value!r})"
        return repr(value)
    if not (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and isinstance(value, tuple)
    ):
        raise _refuse(ast.unparse(node), "no value form")
    inner = node.slice.elts[0] if isinstance(node.slice, ast.Tuple) else node.slice
    items = [_source(inner, item) for item in value]
    if node.value.id == "list":
        return "[" + ", ".join(items) + "]"
    if node.value.id == "frozenset":
        return "frozenset([" + ", ".join(items) + "])"
    return "(" + "".join(f"{item}, " for item in items) + ")"


def value_source(type_name: str, value: object) -> str:
    """A value that names no record, as Python source."""
    return _source(_node(type_name), canonical_value(type_name, value))


__all__ = [
    "EnumValueType",
    "canonical_value",
    "checked_type",
    "matches",
    "record_name",
    "uses_datetime",
    "uses_frozenset",
    "value_source",
]
