# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerNodeFrameCompute: write a node's handler frame from its one protocol (OMN-28641).

COMPUTE, Definition-B: ``handle(ModelNodeFrameComputeRequest) -> ModelNodeFrameComputeResult``. The protocol is read
from source text with Python's own parser, so no code of the request is imported or run. From it the program writes
the models, the handler and one plain typed decision without a body for each method. The same request gives the same
bytes. What cannot be expressed is refused by method and parameter, and then nothing is written.

Compute: the decisions run in declaration order; a parameter named like an earlier method takes its result, every
other parameter is a field of the request, and a result no later method takes is a field of the result. Reducer: one
decision ``(state, event)`` that returns one record holding the new state; the handler keeps nothing between calls.
Records are imported by absolute package path.
"""

from __future__ import annotations

import ast
import keyword
import math
import re
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel

from omnimarket.codegen.models import ModelGeneratedFile
from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameEnum,
    ModelFrameField,
    ModelFrameMethod,
    ModelFrameRecord,
    ModelFrameRefusal,
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
    ModelNodeFrameDecision,
)

_PRIMITIVES = ("int", "float", "str", "bool", "datetime")
_RESERVED_NAMES = frozenset(
    (
        "self",
        "request",
        "handle",
        "int",
        "float",
        "str",
        "bool",
        "datetime",
        "list",
        "tuple",
        "frozenset",
        "model_config",
    )
)
_FRAME_IMPORTS = ("__future__", "typing", "enum", "pydantic", "datetime")
# Names the written modules bind themselves; a protocol may not declare them.
_CARRIED_NAMES = ("BaseModel", "ConfigDict", "StrEnum", "Protocol", "datetime")
# Where each name the frame reads by itself comes from; an import from elsewhere rebinds it.
_ORIGINS = {
    "int": ("builtins", "int"),
    "float": ("builtins", "float"),
    "str": ("builtins", "str"),
    "bool": ("builtins", "bool"),
    "list": ("builtins", "list"),
    "tuple": ("builtins", "tuple"),
    "frozenset": ("builtins", "frozenset"),
    "datetime": ("datetime", "datetime"),
    "BaseModel": ("pydantic", "BaseModel"),
    "StrEnum": ("enum", "StrEnum"),
    "Protocol": ("typing", "Protocol"),
}
_ONLY = "only imports, records, enums and one protocol"
_NOT_AN_ENUM = "an enum is a StrEnum of text values"
_BAD_DOC = "a docstring the frame cannot carry"
_SPDX = (
    "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n# SPDX-License-Identifier: MIT\n"
)


def stem_text(node_name: str) -> str:
    """Snake-case stem naming the written node, without the ``node_`` prefix."""
    chars: list[str] = []
    for index, char in enumerate(node_name):
        if char.isupper() and index > 0:
            chars.append("_")
        chars.append(char.lower())
    stem = "".join(chars)
    return stem[len("node_") :] if stem.startswith("node_") else stem


def kind_refusal(kind: EnumCodeNodeKind) -> ModelFrameRefusal | None:
    """
    None for EnumCodeNodeKind.COMPUTE and REDUCER. For EFFECT: ModelFrameRefusal(reason="the kind effect is not built yet").
    For ORCHESTRATOR: ModelFrameRefusal(reason="the kind orchestrator cannot be expressed").
    """
    if kind in (EnumCodeNodeKind.COMPUTE, EnumCodeNodeKind.REDUCER):
        return None
    if kind is EnumCodeNodeKind.EFFECT:
        return ModelFrameRefusal(reason="the kind effect is not built yet")
    if kind is EnumCodeNodeKind.ORCHESTRATOR:
        return ModelFrameRefusal(reason="the kind orchestrator cannot be expressed")
    return None


def foreign_names(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    """
    The names this import statement binds that the frame cannot carry, each with the reason. The bound name of an
    alias is its asname, or else its name (for ast.Import: the part of the name before the first ".").
    A relative import (ImportFrom with level > 0): every bound name, reason "a relative import".
    Otherwise, per alias: a bound name in _ORIGINS is carried only when the statement is an ImportFrom and
    (node.module, alias.name) equals _ORIGINS[bound]; any other bound name is carried only when the statement is an
    ImportFrom and node.module is in _FRAME_IMPORTS. Every name not carried has the reason
    "an import the frame does not carry".
    """
    result: dict[str, str] = {}
    module = node.module if isinstance(node, ast.ImportFrom) else None
    is_from = isinstance(node, ast.ImportFrom)
    if isinstance(node, ast.ImportFrom) and node.level > 0:
        for alias in node.names:
            bound = alias.asname or alias.name
            result[bound] = "a relative import"
        return result
    for alias in node.names:
        if alias.asname:
            bound = alias.asname
        elif is_from:
            bound = alias.name
        else:
            bound = alias.name.split(".")[0]
        if bound in _ORIGINS:
            carried = is_from and (module, alias.name) == _ORIGINS[bound]
        else:
            carried = is_from and module in _FRAME_IMPORTS
        if not carried:
            result[bound] = "an import the frame does not carry"
    return result


def foreign_use(node: ast.expr, foreign: Mapping[str, str]) -> str | None:
    """
    The reason of the first name (by source position: lineno, col_offset) used anywhere inside the expression `node`
    (every ast.Name of ast.walk) that is a key of `foreign`, or None when the expression uses none of them.
    """
    matches = [
        child
        for child in ast.walk(node)
        if isinstance(child, ast.Name) and child.id in foreign
    ]
    if not matches:
        return None
    first = min(matches, key=lambda child: (child.lineno, child.col_offset))
    return foreign[first.id]


def type_text(node: ast.expr, known: frozenset[str]) -> str | None:
    """
    The type table. Return the one written form of a type annotation, or None when the table does not know it.
    Known: a name in _PRIMITIVES; a name in `known` (records and enums declared beside the protocol);
    the constant None, written "None"; `X | None` where X is any known form except None and except another union
    (None must be on the right); list[int] and list[str] only; tuple[X, ...] and frozenset[X] where X is a name
    in _PRIMITIVES or in `known`. Everything else returns None, also a string annotation.
    The returned text is ast.unparse(node).
    """
    if isinstance(node, ast.Constant):
        return "None" if node.value is None else None
    if isinstance(node, ast.Name):
        return ast.unparse(node) if node.id in _PRIMITIVES or node.id in known else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        if not (isinstance(node.right, ast.Constant) and node.right.value is None):
            return None
        if isinstance(node.left, (ast.BinOp, ast.Constant)):
            return None
        return ast.unparse(node) if type_text(node.left, known) is not None else None
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        if node.value.id == "list":
            if isinstance(node.slice, ast.Name) and node.slice.id in ("int", "str"):
                return ast.unparse(node)
            return None
        if node.value.id == "frozenset":
            if isinstance(node.slice, ast.Name) and (
                node.slice.id in _PRIMITIVES or node.slice.id in known
            ):
                return ast.unparse(node)
            return None
        if node.value.id == "tuple":
            if (
                isinstance(node.slice, ast.Tuple)
                and len(node.slice.elts) == 2
                and isinstance(node.slice.elts[0], ast.Name)
                and (
                    node.slice.elts[0].id in _PRIMITIVES
                    or node.slice.elts[0].id in known
                )
                and isinstance(node.slice.elts[1], ast.Constant)
                and node.slice.elts[1].value is Ellipsis
            ):
                return ast.unparse(node)
            return None
        return None
    return None


def text_literal(value: str) -> str:
    """
    A Python string literal in double quotes that evaluates to exactly `value`, for every character. Character by
    character: a backslash is written as two backslashes, a double quote as backslash and double quote, every other
    character for which str.isprintable() is true as it is, and every other character as repr(character)[1:-1].
    """
    parts = []
    for character in value:
        if character == "\\":
            parts.append("\\\\")
        elif character == '"':
            parts.append('\\"')
        elif character.isprintable():
            parts.append(character)
        else:
            parts.append(repr(character)[1:-1])
    return '"' + "".join(parts) + '"'


def default_text(node: ast.expr) -> str | None:
    """
    The written form of a default that is a constant, or None when the default is not a constant.
    A constant is: an int, float, str, bool or None literal, or a unary minus on an int or float literal (not on bool).
    A str is written with text_literal (double quotes); every other constant with repr.
    bytes, Ellipsis, names, calls, attributes, lists, tuples, dicts and sets are not constants.
    """
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, str):
            return text_literal(value)
        if value is None or type(value) in (int, float, bool):
            return repr(value)
        return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        operand = node.operand
        if isinstance(operand, ast.Constant):
            number = operand.value
            if isinstance(number, int | float) and not isinstance(number, bool):
                return repr(-number)
    return None


def default_refusal(node: ast.expr) -> str | None:
    """
    Why a default value cannot be written, or None. In this order: default_text(node) (of this module) is None ->
    "a default that is not a constant"; the constant (or the operand of a unary minus) is a float that is not
    math.isfinite -> "a default that is not a finite number"; the constant is a str holding a lone surrogate (a
    character from U+D800 to U+DFFF) -> "a default text with a lone surrogate"; else None.
    """
    if default_text(node) is None:
        return "a default that is not a constant"
    constant = node
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        constant = node.operand
    if isinstance(constant, ast.Constant):
        value = constant.value
        if isinstance(value, float) and not math.isfinite(value):
            return "a default that is not a finite number"
        if isinstance(value, str) and any(
            "\ud800" <= char <= "\udfff" for char in value
        ):
            return "a default text with a lone surrogate"
    return None


def name_refusal(name: str) -> str | None:
    """
    Why a method, parameter or field name cannot be used, or None. In this order:
    "not a usable name" when the name is not an identifier, is a keyword (keyword.iskeyword) or starts with "_".
    "a reserved name" when it is in _RESERVED_NAMES.
    "a name BaseModel already holds" when hasattr(BaseModel, name).
    """
    if not name.isidentifier() or keyword.iskeyword(name) or name.startswith("_"):
        return "not a usable name"
    if name in _RESERVED_NAMES:
        return "a reserved name"
    if hasattr(BaseModel, name):
        return "a name BaseModel already holds"
    return None


def method_form_refusal(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """
    Why the form of a protocol method cannot be expressed, or None. Check in this order:
    1. any decorator whose ast.unparse ends with "property" -> "a property"
    2. any other decorator -> "a decorated method"
    3. A yield or yield-from in the method's own body (not inside a nested function or lambda) counts as yielding.
       The return annotation's base name is the Name id or the last Attribute part, of the annotation or of the
       subscript's value.
    4. AsyncFunctionDef that yields, or base name in AsyncGenerator, AsyncIterator, AsyncIterable -> "an async generator"
    5. a yielding def, or base name in Generator, Iterator, Iterable -> "a generator"
    6. any other AsyncFunctionDef -> "an async method"
    7. node.type_params not empty -> "a method with type parameters"
    otherwise None.
    """
    for decorator in node.decorator_list:
        if ast.unparse(decorator).endswith("property"):
            return "a property"
    if node.decorator_list:
        return "a decorated method"

    def _yields() -> bool:
        stack: list[ast.AST] = list(node.body)
        while stack:
            current = stack.pop()
            if isinstance(current, (ast.Yield, ast.YieldFrom)):
                return True
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            stack.extend(ast.iter_child_nodes(current))
        return False

    yields = _yields()
    base_name = None
    if node.returns is not None:
        target = (
            node.returns.value
            if isinstance(node.returns, ast.Subscript)
            else node.returns
        )
        if isinstance(target, ast.Name):
            base_name = target.id
        elif isinstance(target, ast.Attribute):
            base_name = target.attr
    is_async = isinstance(node, ast.AsyncFunctionDef)
    if base_name in ("AsyncGenerator", "AsyncIterator", "AsyncIterable") or (
        is_async and yields
    ):
        return "an async generator"
    if yields or base_name in ("Generator", "Iterator", "Iterable"):
        return "a generator"
    if is_async:
        return "an async method"
    if node.type_params:
        return "a method with type parameters"
    return None


def parameter_refusal(
    node: ast.FunctionDef, known: frozenset[str], foreign: Mapping[str, str]
) -> ModelFrameRefusal | None:
    """
    The first parameter (or return) of a protocol method the tables cannot express, as
    ModelFrameRefusal(method=node.name, parameter=..., reason=...), or None. It uses type_text, default_text and
    name_refusal, which already exist in this module. Check in this order:
    1. node.args.posonlyargs not empty: parameter = its first name, reason "a positional-only parameter"
    2. there is no first of node.args.args or it is not named "self": parameter "self", reason "a method takes self first"
    3. *args: parameter "*" + name, reason "*args"
    4. **kwargs: parameter "**" + name, reason "**kwargs"
    5. each of node.args.args[1:] then node.args.kwonlyargs, in order, each checked fully before the next:
       name_refusal(name), if not None, is the reason;
       no annotation: "no type";
       a callback: the annotation's base name (Name id, last Attribute part, of a subscript its value; also the left
       side of `X | None`) is "Callable": "a callback";
       foreign_use(annotation, foreign), if not None, is the reason;
       type_text(annotation, known) is None: "a type the tables do not know";
       a default for which default_refusal is not None: that reason.
       (node.args.defaults align with the END of posonlyargs+args; node.args.kw_defaults aligns with kwonlyargs, None = no default)
    6. the return annotation, parameter "return": missing -> "no type"; foreign_use, if not None, is the reason;
       type_text None -> "a type the tables do not know".
    """
    if node.args.posonlyargs:
        return ModelFrameRefusal(
            method=node.name,
            parameter=node.args.posonlyargs[0].arg,
            reason="a positional-only parameter",
        )
    if not node.args.args or node.args.args[0].arg != "self":
        return ModelFrameRefusal(
            method=node.name, parameter="self", reason="a method takes self first"
        )
    if node.args.vararg is not None:
        return ModelFrameRefusal(
            method=node.name, parameter="*" + node.args.vararg.arg, reason="*args"
        )
    if node.args.kwarg is not None:
        return ModelFrameRefusal(
            method=node.name, parameter="**" + node.args.kwarg.arg, reason="**kwargs"
        )
    all_args = node.args.posonlyargs + node.args.args
    default_offset = len(all_args) - len(node.args.defaults)
    for index, arg in enumerate(node.args.args[1:], start=1):
        reason = name_refusal(arg.arg)
        if reason is not None:
            return ModelFrameRefusal(method=node.name, parameter=arg.arg, reason=reason)
        if arg.annotation is None:
            return ModelFrameRefusal(
                method=node.name, parameter=arg.arg, reason="no type"
            )
        base = arg.annotation
        if isinstance(base, ast.BinOp) and isinstance(base.op, ast.BitOr):
            base = base.left
        if isinstance(base, ast.Subscript):
            base = base.value
        base_name = (
            base.id
            if isinstance(base, ast.Name)
            else base.attr
            if isinstance(base, ast.Attribute)
            else None
        )
        if base_name == "Callable":
            return ModelFrameRefusal(
                method=node.name, parameter=arg.arg, reason="a callback"
            )
        reason = foreign_use(arg.annotation, foreign)
        if reason is None and type_text(arg.annotation, known) is None:
            reason = "a type the tables do not know"
        if reason is not None:
            return ModelFrameRefusal(method=node.name, parameter=arg.arg, reason=reason)
        combined_index = len(node.args.posonlyargs) + index
        if combined_index >= default_offset:
            reason = default_refusal(
                node.args.defaults[combined_index - default_offset]
            )
            if reason is not None:
                return ModelFrameRefusal(
                    method=node.name, parameter=arg.arg, reason=reason
                )
    for arg, kw_default in zip(
        node.args.kwonlyargs, node.args.kw_defaults, strict=True
    ):
        reason = name_refusal(arg.arg)
        if reason is not None:
            return ModelFrameRefusal(method=node.name, parameter=arg.arg, reason=reason)
        if arg.annotation is None:
            return ModelFrameRefusal(
                method=node.name, parameter=arg.arg, reason="no type"
            )
        base = arg.annotation
        if isinstance(base, ast.BinOp) and isinstance(base.op, ast.BitOr):
            base = base.left
        if isinstance(base, ast.Subscript):
            base = base.value
        base_name = (
            base.id
            if isinstance(base, ast.Name)
            else base.attr
            if isinstance(base, ast.Attribute)
            else None
        )
        if base_name == "Callable":
            return ModelFrameRefusal(
                method=node.name, parameter=arg.arg, reason="a callback"
            )
        reason = foreign_use(arg.annotation, foreign)
        if reason is None and type_text(arg.annotation, known) is None:
            reason = "a type the tables do not know"
        if reason is not None:
            return ModelFrameRefusal(method=node.name, parameter=arg.arg, reason=reason)
        if kw_default is not None:
            reason = default_refusal(kw_default)
            if reason is not None:
                return ModelFrameRefusal(
                    method=node.name, parameter=arg.arg, reason=reason
                )
    if node.returns is None:
        return ModelFrameRefusal(method=node.name, parameter="return", reason="no type")
    reason = foreign_use(node.returns, foreign)
    if reason is None and type_text(node.returns, known) is None:
        reason = "a type the tables do not know"
    if reason is not None:
        return ModelFrameRefusal(method=node.name, parameter="return", reason=reason)
    return None


def read_method(node: ast.FunctionDef, known: frozenset[str]) -> ModelFrameMethod:
    """
    The data of a protocol method that parameter_refusal accepted. It uses type_text and default_text of this module.
    name = node.name; parameters = node.args.args without the first (self), then node.args.kwonlyargs
    (those with keyword_only=True), each ModelFrameField(name=..., type=type_text(annotation, known),
    default=default_text(default) or None when there is no default, keyword_only=...); returns = type_text(node.returns, known);
    doc = ast.get_docstring(node) or "".
    (node.args.defaults align with the END of node.args.args; node.args.kw_defaults aligns with kwonlyargs, None = no default)
    """
    parameters: list[ModelFrameField] = []
    args = node.args.args[1:]
    defaults = node.args.defaults
    offset = len(node.args.args) - len(defaults)
    for index, arg in enumerate(args, start=1):
        default_node = defaults[index - offset] if index >= offset else None
        parameters.append(
            ModelFrameField(
                name=arg.arg,
                type=type_text(arg.annotation, known)
                if arg.annotation is not None
                else None,
                default=default_text(default_node)
                if default_node is not None
                else None,
            )
        )
    for arg, default_node in zip(
        node.args.kwonlyargs, node.args.kw_defaults, strict=True
    ):
        parameters.append(
            ModelFrameField(
                name=arg.arg,
                type=type_text(arg.annotation, known)
                if arg.annotation is not None
                else None,
                default=default_text(default_node)
                if default_node is not None
                else None,
                keyword_only=True,
            )
        )
    return ModelFrameMethod(
        name=node.name,
        parameters=tuple(parameters),
        returns=type_text(node.returns, known) if node.returns is not None else None,
        doc=ast.get_docstring(node) or "",
    )


def read_record(
    node: ast.ClassDef, known: frozenset[str], foreign: Mapping[str, str]
) -> tuple[ModelFrameRecord | None, ModelFrameRefusal | None]:
    """
    Read a record class declared beside the protocol. It uses type_text, default_text and name_refusal of this module.
    A refusal is ModelFrameRefusal(method=node.name, parameter=field name or "", reason=...), returned as (None, refusal).
    1. bases other than none or exactly the single Name BaseModel, or class keywords, or decorators ->
       parameter "", reason "a record is a plain class or a BaseModel"
    2. body: a docstring expression is skipped. Every other statement must be an annotated assignment to a Name,
       else parameter "", reason "a record holds only typed fields". A body of just `pass` is refused this way too.
    3. for each field in order: name_refusal(name) is the reason if not None; then foreign_use(annotation, foreign)
       if not None; then type_text(annotation, known) is None -> "a type the tables do not know"; a value for which
       default_refusal is not None -> that reason.
    4. no fields at all -> parameter "", reason "a record holds only typed fields".
    Success: (ModelFrameRecord(name=node.name, fields=...), None); a field with no value has default None.
    """

    def refuse(parameter: str, reason: str) -> tuple[None, ModelFrameRefusal]:
        return None, ModelFrameRefusal(
            method=node.name, parameter=parameter, reason=reason
        )

    if (
        node.decorator_list
        or node.keywords
        or not (
            not node.bases
            or (
                len(node.bases) == 1
                and isinstance(node.bases[0], ast.Name)
                and node.bases[0].id == "BaseModel"
            )
        )
    ):
        return refuse("", "a record is a plain class or a BaseModel")
    statements = list(node.body)
    if (
        statements
        and isinstance(statements[0], ast.Expr)
        and isinstance(statements[0].value, ast.Constant)
        and isinstance(statements[0].value.value, str)
    ):
        statements = statements[1:]
    for statement in statements:
        if not isinstance(statement, ast.AnnAssign) or not isinstance(
            statement.target, ast.Name
        ):
            return refuse("", "a record holds only typed fields")
    if not statements:
        return refuse("", "a record holds only typed fields")
    fields = []
    for statement in [s for s in statements if isinstance(s, ast.AnnAssign)]:
        assert isinstance(statement.target, ast.Name)
        name = statement.target.id
        reason = name_refusal(name)
        if reason is not None:
            return refuse(name, reason)
        foreign_reason = foreign_use(statement.annotation, foreign)
        if foreign_reason is not None:
            return refuse(name, foreign_reason)
        type_name = type_text(statement.annotation, known)
        if type_name is None:
            return refuse(name, "a type the tables do not know")
        default = None
        if statement.value is not None:
            unwritable = default_refusal(statement.value)
            if unwritable is not None:
                return refuse(name, unwritable)
            default = default_text(statement.value)
        fields.append(ModelFrameField(name=name, type=type_name, default=default))
    return ModelFrameRecord(name=node.name, fields=tuple(fields)), None


def read_enum(node: ast.ClassDef) -> ModelFrameEnum | None:
    """
    Read a string enum declared beside the protocol: bases exactly the single Name StrEnum, no decorators or keywords,
    a body of an optional docstring and one or more `NAME = "text"` assignments (one Name target, a str constant).
    Member names must not start with "_" and must be unique; a text holding a lone surrogate is not a text value. Return
    ModelFrameEnum(name=node.name, members=((NAME, text), ...)) in declaration order, else None.
    """
    if node.decorator_list or node.keywords:
        return None
    if len(node.bases) != 1:
        return None
    base = node.bases[0]
    if not isinstance(base, ast.Name) or base.id != "StrEnum":
        return None
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if not body:
        return None
    members = []
    seen = set()
    for stmt in body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            return None
        target = stmt.targets[0]
        if (
            not isinstance(target, ast.Name)
            or target.id.startswith("_")
            or target.id in seen
        ):
            return None
        if not isinstance(stmt.value, ast.Constant) or not isinstance(
            stmt.value.value, str
        ):
            return None
        if default_refusal(stmt.value) is not None:
            return None
        seen.add(target.id)
        members.append((target.id, stmt.value.value))
    return ModelFrameEnum(name=node.name, members=tuple(members))


def request_fields(
    methods: Sequence[ModelFrameMethod],
) -> tuple[tuple[ModelFrameField, ...], ModelFrameRefusal | None]:
    """
    The fields of a compute node's request. The methods are decisions run in order; a parameter named like an EARLIER
    method takes that method's result, every other parameter is a request field.
    Walk methods in order and their parameters in order. A refusal is
    ModelFrameRefusal(method=the method's name, parameter=the parameter's name, reason=...) and the function then
    returns ((), refusal):
    - named like an earlier method: its type must equal that method's returns, else reason
      "takes the result of '<name>', which is <returns>"; a default on it is refused with reason
      "a default on a parameter that takes a result".
    - named like this method or a later one: reason "names a decision that has not run yet".
    - otherwise a request field: if the name was seen, type and default must equal the first one, else reason
      "one request field with two types or defaults"; if new, append ModelFrameField(name, type, default)
      with keyword_only False.
    Success: (fields in first-appearance order, None).
    """
    all_names = {method.name for method in methods}
    earlier: dict[str, str] = {}
    seen: dict[str, tuple[str, str | None]] = {}
    fields: list[ModelFrameField] = []
    for method in methods:
        for param in method.parameters:
            if param.name in earlier:
                if param.type != earlier[param.name]:
                    return (), ModelFrameRefusal(
                        method=method.name,
                        parameter=param.name,
                        reason=f"takes the result of '{param.name}', which is {earlier[param.name]}",
                    )
                if param.default is not None:
                    return (), ModelFrameRefusal(
                        method=method.name,
                        parameter=param.name,
                        reason="a default on a parameter that takes a result",
                    )
            elif param.name in all_names:
                return (), ModelFrameRefusal(
                    method=method.name,
                    parameter=param.name,
                    reason="names a decision that has not run yet",
                )
            elif param.name in seen:
                if seen[param.name] != (param.type, param.default):
                    return (), ModelFrameRefusal(
                        method=method.name,
                        parameter=param.name,
                        reason="one request field with two types or defaults",
                    )
            else:
                seen[param.name] = (param.type, param.default)
                fields.append(
                    ModelFrameField(
                        name=param.name,
                        type=param.type,
                        default=param.default,
                        keyword_only=False,
                    )
                )
        earlier[method.name] = method.returns
    return tuple(fields), None


def result_fields(methods: Sequence[ModelFrameMethod]) -> tuple[ModelFrameField, ...]:
    """
    The fields of a compute node's result: every method, in order, whose result no LATER method takes (no later method
    has a parameter named like it) gives ModelFrameField(name=method name, type=method returns).
    """
    return tuple(
        ModelFrameField(name=method.name, type=method.returns)
        for index, method in enumerate(methods)
        if not any(
            parameter.name == method.name
            for later in methods[index + 1 :]
            for parameter in later.parameters
        )
    )


def reducer_refusal(
    methods: Sequence[ModelFrameMethod], records: Sequence[ModelFrameRecord]
) -> ModelFrameRefusal | None:
    """
    A reducer has exactly one decision `(state, event)` that returns ONE record holding the new state and the outputs.
    1. not exactly one method: ModelFrameRefusal(method=methods[1].name if there are two or more else "",
       reason="a reducer has one decision")
    2. parameter names are not exactly ("state", "event") in order: parameter = the first actual name that differs
       from the wanted one at its position, else the first extra name, else the first missing wanted name;
       reason "a reducer decision takes (state, event)"
    3. a parameter has a default: parameter = it, reason "a reducer decision takes (state, event)"
    4. the return type is not the name of a record in `records`, or that record has no field named "state" whose type
       equals the state parameter's type: parameter "return",
       reason "returns one record with a field 'state' of the state's type"
    All refusals but 1 carry method = the method's name. Otherwise None.
    """
    if len(methods) != 1:
        return ModelFrameRefusal(
            method=methods[1].name if len(methods) >= 2 else "",
            parameter="",
            reason="a reducer has one decision",
        )
    method = methods[0]
    wanted = ("state", "event")
    actual = tuple(parameter.name for parameter in method.parameters)
    for position, name in enumerate(actual):
        if position >= len(wanted) or name != wanted[position]:
            return ModelFrameRefusal(
                method=method.name,
                parameter=name,
                reason="a reducer decision takes (state, event)",
            )
    if len(actual) < len(wanted):
        return ModelFrameRefusal(
            method=method.name,
            parameter=wanted[len(actual)],
            reason="a reducer decision takes (state, event)",
        )
    for parameter in method.parameters:
        if parameter.default is not None:
            return ModelFrameRefusal(
                method=method.name,
                parameter=parameter.name,
                reason="a reducer decision takes (state, event)",
            )
    record = next((item for item in records if item.name == method.returns), None)
    if record is None or not any(
        field.name == "state" and field.type == method.parameters[0].type
        for field in record.fields
    ):
        return ModelFrameRefusal(
            method=method.name,
            parameter="return",
            reason="returns one record with a field 'state' of the state's type",
        )
    return None


def signature_text(method: ModelFrameMethod) -> str:
    """
    The `def` line of a plain decision, with no defaults, one parameter per line with a trailing comma:
        def name(
            a: int,
            *,
            b: str,
        ) -> R:
    A bare `*,` line stands before the first keyword-only parameter. With no parameters: `def name() -> R:`.
    Four-space indent. No trailing newline.
    """
    if not method.parameters:
        return f"def {method.name}() -> {method.returns}:"
    lines = [f"def {method.name}("]
    seen_keyword_only = False
    for parameter in method.parameters:
        if parameter.keyword_only and not seen_keyword_only:
            lines.append("    *,")
            seen_keyword_only = True
        lines.append(f"    {parameter.name}: {parameter.type},")
    lines.append(f") -> {method.returns}:")
    return "\n".join(lines)


def decision_text(method: ModelFrameMethod) -> str:
    """
    A decision without a body: signature_text(method) (already in this module), then, if method.doc is not empty, the
    docstring, then the line `    raise NotImplementedError`, ending in one newline.
    A one-line doc is written as four spaces, three double quotes, the doc, three double quotes.
    A doc of several lines is written as four spaces, three double quotes and the first line; then each further line
    indented by four spaces (an empty line stays empty, with no spaces); then a line of four spaces and three double quotes.
    """
    lines = [signature_text(method)]
    if method.doc:
        doc_lines = method.doc.split("\n")
        if len(doc_lines) == 1:
            lines.append(f'    """{doc_lines[0]}"""')
        else:
            lines.append(f'    """{doc_lines[0]}')
            for doc_line in doc_lines[1:]:
                lines.append(f"    {doc_line}" if doc_line else "")
            lines.append('    """')
    lines.append("    raise NotImplementedError")
    return "\n".join(lines) + "\n"


def enum_text(enum: ModelFrameEnum) -> str:
    """
    The class of one string enum, ending in one newline:
        class Name(StrEnum):
            <docstring: One closed set of the protocol.>

            A = "a"
    The docstring line is four spaces, three double quotes, the sentence "One closed set of the protocol.", three
    double quotes. Values are written with text_literal.
    """
    lines = [
        f"class {enum.name}(StrEnum):",
        '    """One closed set of the protocol."""',
        "",
    ]
    for member_name, value in enum.members:
        lines.append(f"    {member_name} = {text_literal(value)}")
    return "\n".join(lines) + "\n"


def class_text(name: str, fields: Sequence[ModelFrameField], doc: str) -> str:
    """
    A frozen model class, ending in one newline:
        class Name(BaseModel):
            <docstring line with doc between three double quotes>

            model_config = ConfigDict(frozen=True, extra="forbid")

            a: int
            b: str = "x"
    A field whose default is not None is written `name: type = default` (the default is already source text).
    """
    lines = [
        f"class {name}(BaseModel):",
        f'    """{doc}"""',
        "",
        '    model_config = ConfigDict(frozen=True, extra="forbid")',
    ]
    if fields:
        lines.append("")
        for field in fields:
            if field.default is not None:
                lines.append(f"    {field.name}: {field.type} = {field.default}")
            else:
                lines.append(f"    {field.name}: {field.type}")
    return "\n".join(lines) + "\n"


def models_header(body: str) -> str:
    """
    The import block of the generated models module for the class text `body`, ending in one newline:
        from __future__ import annotations

        from datetime import datetime
        from enum import StrEnum

        from pydantic import BaseModel, ConfigDict
    The datetime line only when `body` uses datetime as a whole word (use re with word boundaries); the StrEnum line
    only when `body` holds "(StrEnum)". With neither, there is exactly one empty line between the __future__ line and
    the pydantic line. Never two empty lines in a row.
    """
    lines = ["from __future__ import annotations", ""]
    optional = []
    if re.search(r"\bdatetime\b", body):
        optional.append("from datetime import datetime")
    if "(StrEnum)" in body:
        optional.append("from enum import StrEnum")
    if optional:
        lines.extend(optional)
        lines.append("")
    lines.append("from pydantic import BaseModel, ConfigDict")
    return "\n".join(lines) + "\n"


def records_import_text(module: str, names: Sequence[str]) -> str:
    """
    One absolute `from` import of the generated models, names sorted and without repeats, one per line with a trailing
    comma, ending in one newline:
        from pkg.models import (
            A,
            B,
        )
    With no names: the empty string.
    """
    unique = sorted(set(names))
    if not unique:
        return ""
    lines = "".join(f"    {name},\n" for name in unique)
    return f"from {module} import (\n{lines})\n"


def compute_handle_text(
    class_name: str,
    request: str,
    result: str,
    methods: Sequence[ModelFrameMethod],
    outputs: Sequence[ModelFrameField],
) -> str:
    """
    The handler class of a compute node, ending in one newline. It runs the decisions in order. For class_name
    HandlerX, request Req, result Res the text is (four spaces per indent level):
        class HandlerX:
            <docstring line: Handler of the node.>

            def handle(
                self,
                request: Req,
            ) -> Res:
                a_value = a(
                    p=request.p,
                )
                b_value = b(
                    a=a_value,
                )
                return Res(
                    b=b_value,
                )
    For each method: `<name>_value = <name>(` then one `<param>=<source>,` line per parameter and `)` on its own line;
    with no parameters the one line `<name>_value = <name>()`. A parameter whose name is an EARLIER method's name takes
    `<that>_value`, every other one `request.<param>`. The return builds `result` with one
    `<field.name>=<field.name>_value,` line per field of `outputs`.
    """
    lines = [
        f"class {class_name}:",
        '    """Handler of the node."""',
        "",
        "    def handle(",
        "        self,",
        f"        request: {request},",
        f"    ) -> {result}:",
    ]
    seen = set()
    for method in methods:
        if not method.parameters:
            lines.append(f"        {method.name}_value = {method.name}()")
        else:
            lines.append(f"        {method.name}_value = {method.name}(")
            for param in method.parameters:
                source = (
                    f"{param.name}_value"
                    if param.name in seen
                    else f"request.{param.name}"
                )
                lines.append(f"            {param.name}={source},")
            lines.append("        )")
        seen.add(method.name)
    lines.append(f"        return {result}(")
    for field in outputs:
        lines.append(f"            {field.name}={field.name}_value,")
    lines.append("        )")
    return "\n".join(lines) + "\n"


def reducer_handle_text(class_name: str, request: str, method: ModelFrameMethod) -> str:
    """
    The handler class of a reducer, ending in one newline. It keeps nothing between calls (four spaces per level):
        class HandlerX:
            <docstring line: Handler of the node; it keeps nothing between calls.>

            def handle(
                self,
                request: Req,
            ) -> <method.returns>:
                return <method.name>(
                    state=request.state,
                    event=request.event,
                )
    One `<param>=request.<param>,` line per parameter of the method.
    """
    lines = [
        f"class {class_name}:",
        '    """Handler of the node; it keeps nothing between calls."""',
        "",
        "    def handle(",
        "        self,",
        f"        request: {request},",
        f"    ) -> {method.returns}:",
        f"        return {method.name}(",
    ]
    for param in method.parameters:
        lines.append(f"            {param.name}=request.{param.name},")
    lines.append("        )")
    return "\n".join(lines) + "\n"


def _refused(*refusals: ModelFrameRefusal) -> ModelNodeFrameComputeResult:
    """A refused protocol: the refusals and no output at all."""
    return ModelNodeFrameComputeResult(refusals=refusals)


class HandlerNodeFrameCompute:
    """COMPUTE: write a node's handler frame from its one protocol; no file, clock or bus."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["compute"] = "compute"

    def handle(
        self, request: ModelNodeFrameComputeRequest
    ) -> ModelNodeFrameComputeResult:
        refusal = kind_refusal(request.node_kind)
        if refusal is not None:
            return _refused(refusal)
        try:
            tree = ast.parse(request.protocol_source)
        except SyntaxError as exc:
            return _refused(
                ModelFrameRefusal(reason=f"the source does not parse: {exc}")
            )

        stem = stem_text(request.node_name)
        handler_name = f"Handler{request.node_name}"
        request_model = f"Model{request.node_name}Request"
        result_model = f"Model{request.node_name}Result"
        taken = {handler_name, request_model, result_model, *_CARRIED_NAMES}
        records: list[ModelFrameRecord] = []
        enums: list[ModelFrameEnum] = []
        known: set[str] = set()
        protocol: ast.ClassDef | None = None
        foreign: dict[str, str] = {}
        for node in tree.body[1 if ast.get_docstring(tree) else 0 :]:
            if isinstance(node, ast.Import | ast.ImportFrom):
                # An import is refused where its name is used; only a star import hides which names it takes.
                foreign.update(foreign_names(node))
                if "*" in foreign:
                    return _refused(ModelFrameRefusal(reason=foreign["*"]))
                continue
            if not isinstance(node, ast.ClassDef):
                return _refused(ModelFrameRefusal(reason=_ONLY))
            foreign.pop(node.name, None)
            bases = [ast.unparse(base) for base in node.bases]
            base_reason = next(
                filter(None, (foreign_use(base, foreign) for base in node.bases)), None
            )
            if "Protocol" in bases:
                if node.name != request.protocol_name or protocol is not None:
                    return _refused(
                        ModelFrameRefusal(
                            method=node.name, reason="one protocol per node"
                        )
                    )
                if base_reason is not None:
                    return _refused(
                        ModelFrameRefusal(method=node.name, reason=base_reason)
                    )
                if len(bases) != 1 or node.keywords:
                    return _refused(
                        ModelFrameRefusal(
                            method=node.name, reason="a protocol has no further base"
                        )
                    )
                protocol = node
                continue
            if node.name in taken or node.name in known:
                return _refused(
                    ModelFrameRefusal(method=node.name, reason="a reserved name")
                )
            if base_reason is not None:
                return _refused(ModelFrameRefusal(method=node.name, reason=base_reason))
            if "StrEnum" in bases:
                enum = read_enum(node)
                if enum is None:
                    return _refused(
                        ModelFrameRefusal(method=node.name, reason=_NOT_AN_ENUM)
                    )
                enums.append(enum)
            else:
                record, refusal = read_record(node, frozenset(known), foreign)
                if refusal is not None or record is None:
                    return _refused(refusal or ModelFrameRefusal(reason=_ONLY))
                records.append(record)
            known.add(node.name)
        if protocol is None:
            return _refused(
                ModelFrameRefusal(
                    method=request.protocol_name, reason="no such protocol"
                )
            )

        methods: list[ModelFrameMethod] = []
        for item in protocol.body[1 if ast.get_docstring(protocol) else 0 :]:
            if not isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                return _refused(
                    ModelFrameRefusal(
                        method=ast.unparse(item).split(":")[0],
                        reason="a protocol holds only methods",
                    )
                )
            reason = method_form_refusal(item) or name_refusal(item.name)
            if reason is None and item.name in taken | known:
                reason = "a reserved name"
            if reason is None and item.name.endswith("_value"):
                reason = "a name ending in _value belongs to the handler"
            if reason is None and item.name in [m.name for m in methods]:
                reason = "two methods with one name"
            if reason is not None:
                return _refused(ModelFrameRefusal(method=item.name, reason=reason))
            assert isinstance(item, ast.FunctionDef)
            refusal = parameter_refusal(item, frozenset(known), foreign)
            if refusal is not None:
                return _refused(refusal)
            method = read_method(item, frozenset(known))
            if '"""' in method.doc or "\\" in method.doc or method.doc.endswith('"'):
                return _refused(ModelFrameRefusal(method=item.name, reason=_BAD_DOC))
            for parameter in method.parameters:
                if parameter.name in taken | known:
                    return _refused(
                        ModelFrameRefusal(
                            method=item.name,
                            parameter=parameter.name,
                            reason="a reserved name",
                        )
                    )
            methods.append(method)
        if not methods:
            return _refused(
                ModelFrameRefusal(
                    method=request.protocol_name, reason="a protocol with no method"
                )
            )

        outputs: tuple[ModelFrameField, ...] = ()
        if request.node_kind is EnumCodeNodeKind.REDUCER:
            refusal = reducer_refusal(methods, records)
            if refusal is not None:
                return _refused(refusal)
            inputs = methods[0].parameters
            result_name = methods[0].returns
        else:
            inputs, refusal = request_fields(methods)
            if refusal is not None:
                return _refused(refusal)
            outputs = result_fields(methods)
            result_name = result_model

        package = f"node_{stem}"
        models_module = f"{request.package_root}.{package}.models.model_{stem}"
        handler_module = f"{request.package_root}.{package}.handlers.handler_{stem}"
        classes = [enum_text(enum) for enum in enums]
        classes += [
            class_text(record.name, record.fields, "A record of the protocol.")
            for record in records
        ]
        classes.append(
            class_text(request_model, inputs, "The declared input of the node.")
        )
        if request.node_kind is EnumCodeNodeKind.COMPUTE:
            classes.append(
                class_text(result_model, outputs, "The declared output of the node.")
            )
        body = "\n\n".join(classes)
        models_source = (
            f'{_SPDX}"""Models of {package}."""\n\n{models_header(body)}\n\n{body}'
        )
        if request.node_kind is EnumCodeNodeKind.REDUCER:
            handler_class = reducer_handle_text(handler_name, request_model, methods[0])
        else:
            handler_class = compute_handle_text(
                handler_name, request_model, result_model, methods, outputs
            )
        decisions = [decision_text(method) for method in methods]
        code = "\n\n".join((handler_class, *decisions))
        imported = [
            name
            for name in (*known, request_model, result_model)
            if re.search(rf"\b{name}\b", code)
        ]
        stdlib = (
            "from datetime import datetime\n\n"
            if re.search(r"\bdatetime\b", code)
            else ""
        )
        handler_source = (
            f"{_SPDX}"
            f'"""Handler of {package}."""\n'
            "\n"
            "from __future__ import annotations\n"
            "\n"
            f"{stdlib}"
            f"{records_import_text(models_module, imported)}"
            "\n\n"
            f"{code}"
        )
        handler_path = f"{package}/handlers/handler_{stem}.py"
        models_path = f"{package}/models/model_{stem}.py"
        files = (
            (f"{package}/__init__.py", f'{_SPDX}"""{package}."""\n'),
            (
                f"{package}/handlers/__init__.py",
                f'{_SPDX}"""Handlers of {package}."""\n'
                "\n"
                f"from {handler_module} import (\n"
                f"    {handler_name},\n"
                ")\n"
                "\n"
                f'__all__ = ["{handler_name}"]\n',
            ),
            (handler_path, handler_source),
            (f"{package}/models/__init__.py", f'{_SPDX}"""Models."""\n'),
            (models_path, models_source),
        )
        return ModelNodeFrameComputeResult(
            files=tuple(
                ModelGeneratedFile(relative_path=path, content=content)
                for path, content in files
            ),
            handler_path=handler_path,
            models_path=models_path,
            models_module=models_module,
            request_model=request_model,
            result_model=result_name,
            decisions=tuple(
                ModelNodeFrameDecision(
                    name=method.name, signature=signature_text(method)
                )
                for method in methods
            ),
        )


__all__ = ["HandlerNodeFrameCompute"]
