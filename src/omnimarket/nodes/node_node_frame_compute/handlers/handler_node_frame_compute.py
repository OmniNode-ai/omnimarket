# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerNodeFrameCompute: write a node's handler frame from its one protocol (OMN-28641).

The command accepts a plain frame, a profile or a declared layout. In-process callers can pass a plain frame directly.
All three return ``ModelNodeFrameComputeResult``. The protocol is read
from source text with Python's own parser, so no code of the request is imported or run. From it the program writes
the models, the handler and one plain typed decision without a body for each method. The same request gives the same
bytes. What cannot be expressed is refused by method and parameter, and then nothing is written.

Compute decisions run in declaration order. A parameter takes a picked field, the whole result of an earlier
method with the same name, or a request field, in that order. Unconsumed results form the output. Reducer: one
decision ``(state, event)`` that returns one record holding the new state; the handler keeps nothing between calls.
Records are imported by absolute package path.

A record that declares ``model_config = ConfigDict(strict=True)`` is written strict, and the field forms
``AwareDatetime`` and ``Annotated[str, Field(min_length=N)]`` are written as declared. With the stored bodies of all
decisions the program also writes the complete handler module, taking each import a body needs from the protocol
source. A declared ``versioned_reducer`` writes the reducer over row, row version and event, whose ``handle`` only
dispatches by event kind, calls the decisions and assembles the result.

Every name a written file uses, quoted types at every depth included, is bound in that file, imported, or a builtin
that the protocol does not declare; anything else is refused by name and nothing is written.
"""

from __future__ import annotations

import ast
import builtins
import keyword
import math
import re
import sys
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel

from omnimarket.codegen.models import ModelGeneratedFile
from omnimarket.handlers.python_names import bound_and_read
from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameBody,
    ModelFrameEnum,
    ModelFrameField,
    ModelFrameMethod,
    ModelFramePick,
    ModelFrameRecord,
    ModelFrameRefusal,
    ModelFrameVersionedReducer,
    ModelNodeFrameComputeRequest,
    ModelNodeFrameComputeResult,
    ModelNodeFrameDecision,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_profile import (
    ModelNodeFrameCommandRequest,
    ModelNodeFrameProfileRequest,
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
_CARRIED_NAMES = (
    *("BaseModel", "ConfigDict", "StrEnum", "Protocol", "datetime"),
    "NotImplementedError",
)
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
# Where the names of the strict record and constrained field forms must come from.
_FORM_ORIGINS = {
    "Annotated": "typing",
    "AwareDatetime": "pydantic",
    "ConfigDict": "pydantic",
    "Field": "pydantic",
}
_RULE_ROLES = (
    "row_fault",
    "event_fault",
    "first_refusal",
    "result_row",
    "intents",
)
_LINE_END = r"(?<=\n)|(?<=\r)(?!\n)"
_ONLY = "only imports, records, enums and one protocol"
_NOT_AN_ENUM = "an enum is a StrEnum of text values"
_BAD_DOC = "a docstring the frame cannot carry"
_OTHER_SIGNATURE = "a decision with another signature"
_UNPLACED = "a name the frame cannot place"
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


def record_config(
    statements: Sequence[ast.stmt], config_is_pydantic: bool
) -> tuple[bool, str | None]:
    """
    Whether a record's model_config is the one strict ConfigDict form, or None.
    In this order: no model_config assignment, the known form, otherwise unknown.
    """

    def is_model_config_target(target: ast.expr) -> bool:
        return isinstance(target, ast.Name) and target.id == "model_config"

    def is_model_config_assignment(statement: ast.stmt) -> bool:
        if isinstance(statement, ast.Assign):
            return any(is_model_config_target(target) for target in statement.targets)
        if isinstance(statement, ast.AnnAssign):
            return is_model_config_target(statement.target)
        return False

    if not any(is_model_config_assignment(statement) for statement in statements):
        return (False, None)
    if not config_is_pydantic or not statements:
        return (False, "a record config the frame does not know")
    first = statements[0]
    if not isinstance(first, ast.Assign) or len(first.targets) != 1:
        return (False, "a record config the frame does not know")
    if not is_model_config_target(first.targets[0]):
        return (False, "a record config the frame does not know")
    if not isinstance(first.value, ast.Call):
        return (False, "a record config the frame does not know")
    if (
        not isinstance(first.value.func, ast.Name)
        or first.value.func.id != "ConfigDict"
    ):
        return (False, "a record config the frame does not know")
    if first.value.args or len(first.value.keywords) != 1:
        return (False, "a record config the frame does not know")
    keyword = first.value.keywords[0]
    if keyword.arg != "strict":
        return (False, "a record config the frame does not know")
    if not isinstance(keyword.value, ast.Constant) or keyword.value.value is not True:
        return (False, "a record config the frame does not know")
    if any(is_model_config_assignment(statement) for statement in statements[1:]):
        return (False, "a record config the frame does not know")
    return (True, None)


def constrained_type(
    node: ast.expr, means: frozenset[str]
) -> tuple[str | None, str | None]:
    """
    Whether an annotation is a known constrained field form, or None.
    In this order: AwareDatetime, Annotated[str, Field(min_length=N)],
    then an unknown Annotated subscript, then no constraint.
    """
    x = node
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.BitOr)
        and isinstance(node.right, ast.Constant)
        and node.right.value is None
    ):
        x = node.left
    if isinstance(x, ast.Name) and x.id == "AwareDatetime" and "AwareDatetime" in means:
        return (ast.unparse(node), None)
    if (
        isinstance(x, ast.Subscript)
        and isinstance(x.value, ast.Name)
        and x.value.id == "Annotated"
        and isinstance(x.slice, ast.Tuple)
        and len(x.slice.elts) == 2
        and isinstance(x.slice.elts[0], ast.Name)
        and x.slice.elts[0].id == "str"
        and isinstance(x.slice.elts[1], ast.Call)
        and isinstance(x.slice.elts[1].func, ast.Name)
        and x.slice.elts[1].func.id == "Field"
        and not x.slice.elts[1].args
        and len(x.slice.elts[1].keywords) == 1
        and x.slice.elts[1].keywords[0].arg == "min_length"
        and isinstance(x.slice.elts[1].keywords[0].value, ast.Constant)
        and type(x.slice.elts[1].keywords[0].value.value) is int
        and x.slice.elts[1].keywords[0].value.value >= 1
        and "Annotated" in means
        and "Field" in means
    ):
        return (ast.unparse(node), None)
    for child in ast.walk(node):
        if (
            isinstance(child, ast.Subscript)
            and isinstance(child.value, ast.Name)
            and child.value.id == "Annotated"
        ):
            return (None, "a constraint the frame does not know")
    return (None, None)


def import_table(tree: ast.Module) -> dict[str, frozenset[tuple[int, str, str, str]]]:
    """
    For each name the top-level imports of the source bind, the different imports that bind it, each
    (level, module, original name, alias). An `import x` statement has the module "". An alias equal to the
    original name is "". `from __future__` binds no name a body may use.
    """
    table: dict[str, set[tuple[int, str, str, str]]] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            level, module = node.level, node.module or ""
        elif isinstance(node, ast.Import):
            level, module = 0, ""
        else:
            continue
        if module == "__future__":
            continue
        for alias in node.names:
            bound = alias.asname or (
                alias.name if module or level else alias.name.split(".")[0]
            )
            renamed = alias.asname or ""
            if renamed == alias.name:
                renamed = ""
            table.setdefault(bound, set()).add((level, module, alias.name, renamed))
    return {name: frozenset(found) for name, found in table.items()}


def form_names(
    imports: Mapping[str, frozenset[tuple[int, str, str, str]]],
    declared: frozenset[str],
) -> frozenset[str]:
    """
    Those names of the constrained forms that mean pydantic's or typing's own object: bound by that one
    absolute import and by no class of the source.
    """
    return frozenset(
        name
        for name, module in _FORM_ORIGINS.items()
        if name not in declared
        and imports.get(name) == frozenset({(0, module, name, "")})
    )


def read_record(
    node: ast.ClassDef,
    known: frozenset[str],
    foreign: Mapping[str, str],
    means: frozenset[str] = frozenset(),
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
    strict, config_reason = record_config(statements, "ConfigDict" in means)
    if config_reason is not None:
        return refuse("model_config", config_reason)
    if strict:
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
        type_name, constraint_reason = constrained_type(statement.annotation, means)
        if constraint_reason is not None:
            return refuse(name, constraint_reason)
        if type_name is None:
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
    return ModelFrameRecord(name=node.name, fields=tuple(fields), strict=strict), None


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


type _Picks = Mapping[tuple[str, str], ModelFramePick]


def _resolve_picks(
    picks: Sequence[ModelFramePick],
    methods: Sequence[ModelFrameMethod],
    records: Sequence[ModelFrameRecord],
) -> tuple[_Picks, ModelFrameRefusal | None]:
    """Resolve explicit sources by parameter occurrence before matching whole results."""
    if not picks:
        return {}, None

    def refuse(pick: ModelFramePick, reason: str) -> tuple[_Picks, ModelFrameRefusal]:
        return {}, ModelFrameRefusal(
            method=pick.decision, parameter=pick.parameter, reason=reason
        )

    positions = {method.name: i for i, method in enumerate(methods)}
    by_name = {record.name: record for record in records}
    resolved: dict[tuple[str, str], ModelFramePick] = {}
    for pick in picks:
        key = (pick.decision, pick.parameter)
        if key in resolved:
            return refuse(pick, "two picks for one parameter")
        if pick.decision not in positions:
            return refuse(pick, "unknown pick decision")
        method = methods[positions[pick.decision]]
        parameters = [p for p in method.parameters if p.name == pick.parameter]
        if not parameters:
            return refuse(pick, "unknown pick parameter")
        if len(parameters) != 1:
            return refuse(pick, "ambiguous pick parameter")
        if parameters[0].default is not None:
            return refuse(pick, "default on a pick parameter")

        if pick.from_step not in positions:
            return refuse(pick, "unknown pick step")
        if pick.from_step == pick.decision:
            return refuse(pick, "pick from the same decision")
        if positions[pick.from_step] > positions[pick.decision]:
            return refuse(pick, "pick from a later decision")
        if pick.parameter in positions and pick.parameter != pick.from_step:
            return refuse(pick, "pick shadows another decision")

        producer = methods[positions[pick.from_step]]
        record = by_name.get(producer.returns)
        if record is None:
            return refuse(pick, "pick step does not return a record")
        if not pick.field.isidentifier():
            return refuse(pick, "pick needs a direct field name")
        fields = [f for f in record.fields if f.name == pick.field]
        if not fields:
            return refuse(pick, "unknown pick field")
        if len(fields) != 1:
            return refuse(pick, "ambiguous pick field")
        if fields[0].default is not None:
            return refuse(pick, "default on a picked field")
        if fields[0].type != parameters[0].type:
            return refuse(pick, "pick field and parameter have different types")
        resolved[key] = pick
    return resolved, None


def request_fields(
    methods: Sequence[ModelFrameMethod],
    picks: _Picks,
) -> tuple[tuple[ModelFrameField, ...], ModelFrameRefusal | None]:
    """
    Each pick supplies one parameter. Of the remaining parameters, one named like an earlier method takes that
    method's result. The rest are request fields.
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
            if (method.name, param.name) in picks:
                continue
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


def result_fields(
    methods: Sequence[ModelFrameMethod], picks: _Picks
) -> tuple[ModelFrameField, ...]:
    """After request validation, only earlier results can match a parameter name."""
    consumed = {param.name for method in methods for param in method.parameters}
    consumed.update(pick.from_step for pick in picks.values())
    return tuple(
        ModelFrameField(name=method.name, type=method.returns)
        for method in methods
        if method.name not in consumed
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


def class_text(
    name: str, fields: Sequence[ModelFrameField], doc: str, strict: bool = False
) -> str:
    """
    A frozen model class, ending in one newline:
        class Name(BaseModel):
            <docstring line with doc between three double quotes>

            model_config = ConfigDict(frozen=True, extra="forbid")

            a: int
            b: str = "x"
    A field whose default is not None is written `name: type = default` (the default is already source text).
    A strict record also refuses a value of another type and revalidates a built instance of itself.
    """
    lines = [
        f"class {name}(BaseModel):",
        f'    """{doc}"""',
        "",
    ]
    if strict:
        lines.append("    model_config = ConfigDict(")
        lines.append(
            '        frozen=True, extra="forbid", strict=True, revalidate_instances="always"'
        )
        lines.append("    )")
    else:
        lines.append('    model_config = ConfigDict(frozen=True, extra="forbid")')
    if fields:
        lines.append("")
        for field in fields:
            if field.default is not None:
                lines.append(f"    {field.name}: {field.type} = {field.default}")
            else:
                lines.append(f"    {field.name}: {field.type}")
    return "\n".join(lines) + "\n"


def models_header(body: str, forms: frozenset[str] = frozenset()) -> str:
    """
    The import block of the generated models module for the class text `body`, ending in one newline:
        from __future__ import annotations

        from datetime import datetime
        from enum import StrEnum

        from pydantic import BaseModel, ConfigDict
    The datetime line only when `body` uses datetime as a whole word (use re with word boundaries); the StrEnum line
    only when `body` holds "(StrEnum)". `forms` are the names of the constrained field forms the records use. With
    neither, there is exactly one empty line between the __future__ line and the pydantic line. Never two empty lines
    in a row.
    """
    lines = ["from __future__ import annotations", ""]
    optional = []
    if re.search(r"\bdatetime\b", body):
        optional.append("from datetime import datetime")
    if "(StrEnum)" in body:
        optional.append("from enum import StrEnum")
    if "Annotated" in forms:
        optional.append("from typing import Annotated")
    if optional:
        lines.extend(optional)
        lines.append("")
    pydantic_names = sorted({"BaseModel", "ConfigDict", *forms} - {"Annotated"})
    lines.append(f"from pydantic import {', '.join(pydantic_names)}")
    return "\n".join(lines) + "\n"


def listed_import_text(module: str, names: Sequence[str]) -> str:
    """One `from` import with the names in the given order, one per line with a trailing comma."""
    lines = "".join(f"    {name},\n" for name in names)
    return f"from {module} import (\n{lines})\n"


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
    return listed_import_text(module, unique) if unique else ""


def compute_handle_text(
    class_name: str,
    request: str,
    result: str,
    methods: Sequence[ModelFrameMethod],
    outputs: Sequence[ModelFrameField],
    picks: _Picks,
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
    with no parameters the one line `<name>_value = <name>()`. A pick reads the selected field of a previous result.
    Otherwise a parameter whose name is an earlier method's name takes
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
                pick = picks.get((method.name, param.name))
                if pick is not None:
                    source = f"{pick.from_step}_value.{pick.field}"
                elif param.name in seen:
                    source = f"{param.name}_value"
                else:
                    source = f"request.{param.name}"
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


def used_forms(
    records: Sequence[ModelFrameRecord], means: frozenset[str]
) -> frozenset[str]:
    """The names of the constrained forms the written records use."""
    types = [field.type for record in records for field in record.fields]
    used: set[str] = set()
    if "AwareDatetime" in means and any(
        text.split(" |")[0] == "AwareDatetime" for text in types
    ):
        used.add("AwareDatetime")
    if any(text.startswith("Annotated[") for text in types):
        used.update(("Annotated", "Field"))
    return frozenset(used)


def kind_coverage(
    members: Sequence[tuple[str, str]], steps: Mapping[str, str]
) -> tuple[str, str, str] | None:
    """
    Why a reducer does not cover every event kind, or None. In this order:
    a kind without a decision, then a decision for no kind.
    """
    for _name, text in members:
        if text not in steps:
            return ("", text, "a kind without a decision")
    texts = {text for _name, text in members}
    for key, method in steps.items():
        if key not in texts:
            return (method, key, "a decision for no kind")
    return None


def signature_matches(
    method: ModelFrameMethod, parameters: Sequence[tuple[str, str]], returns: str
) -> bool:
    """True when the method takes exactly these positional parameters without defaults and returns `returns`."""
    actual = [(p.name, p.type, p.default, p.keyword_only) for p in method.parameters]
    wanted = [(name, kind, None, False) for name, kind in parameters]
    return actual == wanted and method.returns == returns


def versioned_reducer_refusal(
    spec: ModelFrameVersionedReducer,
    methods: Sequence[ModelFrameMethod],
    records: Sequence[ModelFrameRecord],
    enums: Sequence[ModelFrameEnum],
) -> ModelFrameRefusal | None:
    """
    Why the protocol cannot be the reducer over row, row version and event, or None. Every rule is a method the
    request names; the program declares no condition of its own.
    """
    by_method = {method.name: method for method in methods}
    by_record = {record.name: record for record in records}
    enum_names = {enum.name: enum for enum in enums}

    def refuse(method: str, parameter: str, reason: str) -> ModelFrameRefusal:
        return ModelFrameRefusal(method=method, parameter=parameter, reason=reason)

    roles = {role: str(getattr(spec, role)) for role in _RULE_ROLES}
    for role, name in roles.items():
        if not name:
            return refuse("", role, "no decision for this rule")
    for role, name in roles.items():
        if name not in by_method:
            return refuse(name, role, "no such method")
    for name in spec.steps.values():
        if name not in by_method:
            return refuse(name, "steps", "no such method")

    result = by_record.get(spec.result_record)
    if result is None:
        return refuse("", "result_record", "no such record")
    held = {field.name: field.type for field in result.fields}
    row, intents, reason = (held.get(name, "") for name in ("row", "intents", "reason"))
    intent = intents.removeprefix("tuple[").removesuffix(", ...]")
    if (
        set(held) != {"row", "intents", "reason"}
        or row not in by_record
        or reason not in enum_names
        or intents != f"tuple[{intent}, ...]"
        or intent not in by_record
    ):
        return refuse(result.name, "", "a result holds row, intents and reason")

    taken = by_method[roles["event_fault"]].parameters
    event = by_record.get(taken[0].type) if len(taken) == 1 else None
    if event is None:
        return refuse(roles["event_fault"], "event_fault", _OTHER_SIGNATURE)
    kind = next((f.type for f in event.fields if f.name == "kind"), "")
    if kind not in enum_names:
        return refuse(event.name, "kind", "an event declares its kind")
    gap = kind_coverage(enum_names[kind].members, spec.steps)
    if gap is not None:
        return refuse(*gap)

    optional = f"{reason} | None"
    expected: dict[str, tuple[list[tuple[str, str]], str]] = {
        "row_fault": ([("row", row)], optional),
        "event_fault": ([("event", event.name)], optional),
        "first_refusal": (
            [("row_fault", optional), ("event_fault", optional)],
            optional,
        ),
        "result_row": ([("row", row), ("stepped", row), ("reason", reason)], row),
        "intents": (
            [
                ("row", row),
                ("row_version", "str"),
                ("event", event.name),
                ("after", row),
                ("reason", reason),
            ],
            intents,
        ),
    }
    for role, (parameters, returns) in expected.items():
        if not signature_matches(by_method[roles[role]], parameters, returns):
            return refuse(roles[role], role, _OTHER_SIGNATURE)

    step_names = [spec.steps[text] for _, text in enum_names[kind].members]
    step = by_record.get(by_method[step_names[0]].returns)
    if step is not None and {f.name: f.type for f in step.fields} != {
        "row": row,
        "reason": reason,
    }:
        return refuse(step.name, "", "a step holds row and reason")
    for name in step_names:
        if step is None or not signature_matches(
            by_method[name], [("row", row), ("event", event.name)], step.name
        ):
            return refuse(name, "steps", _OTHER_SIGNATURE)

    ruled = {*roles.values(), *spec.steps.values()}
    for method in methods:
        if method.name not in ruled:
            return refuse(method.name, "", "a method without a rule")
    return None


def versioned_handle_text(
    class_name: str,
    request: str,
    spec: ModelFrameVersionedReducer,
    methods: Sequence[ModelFrameMethod],
    records: Sequence[ModelFrameRecord],
    enums: Sequence[ModelFrameEnum],
) -> str:
    """
    The handler class of the reducer over row, row version and event, for a protocol that
    versioned_reducer_refusal accepted. `handle` calls the decisions, dispatches by the event's kind and assembles
    the result; it compares nothing but `is not None`.
    """
    result = next(r for r in records if r.name == spec.result_record)
    event_name = (
        next(m for m in methods if m.name == spec.event_fault).parameters[0].type
    )
    event = next(r for r in records if r.name == event_name)
    kind = next(f.type for f in event.fields if f.name == "kind")
    members = next(e for e in enums if e.name == kind).members
    step = next(m for m in methods if m.name == spec.steps[members[0][1]]).returns

    def call(indent: str, target: str, name: str, *pairs: tuple[str, str]) -> list[str]:
        return [
            f"{indent}{target} = {name}(",
            *(f"{indent}    {key}={value}," for key, value in pairs),
            f"{indent})",
        ]

    lines = [
        f"class {class_name}:",
        '    """Handler of the node; it keeps nothing between calls."""',
        "",
        "    def handle(",
        "        self,",
        f"        request: {request},",
        f"    ) -> {result.name}:",
        *call("        ", "row_fault_value", spec.row_fault, ("row", "request.row")),
        *call(
            "        ",
            "event_fault_value",
            spec.event_fault,
            ("event", "request.event"),
        ),
        *call(
            "        ",
            "refusal_value",
            spec.first_refusal,
            ("row_fault", "row_fault_value"),
            ("event_fault", "event_fault_value"),
        ),
        "        if refusal_value is not None:",
        *call(
            "            ",
            "step_value",
            step,
            ("row", "request.row"),
            ("reason", "refusal_value"),
        ),
        "        else:",
        "            match request.event.kind:",
    ]
    seen: set[str] = set()
    for member, text in members:
        if text in seen:
            continue
        seen.add(text)
        lines.append(f"                case {kind}.{member}:")
        lines.extend(
            call(
                "                    ",
                "step_value",
                spec.steps[text],
                ("row", "request.row"),
                ("event", "request.event"),
            )
        )
    lines.extend(
        call(
            "        ",
            "after_value",
            spec.result_row,
            ("row", "request.row"),
            ("stepped", "step_value.row"),
            ("reason", "step_value.reason"),
        )
    )
    lines.extend(
        call(
            "        ",
            "intents_value",
            spec.intents,
            ("row", "request.row"),
            ("row_version", "request.row_version"),
            ("event", "request.event"),
            ("after", "after_value"),
            ("reason", "step_value.reason"),
        )
    )
    lines.extend(
        [
            f"        return {result.name}(",
            "            row=after_value,",
            "            intents=intents_value,",
            "            reason=step_value.reason,",
            "        )",
        ]
    )
    return "\n".join(lines) + "\n"


def name_source(
    name: str,
    written: frozenset[str],
    decisions: frozenset[str],
    imports: Mapping[str, frozenset[tuple[int, str, str, str]]],
) -> tuple[str, str | None]:
    """
    Where a name read by a handler comes from, or why it cannot be placed.
    In this order: two meanings, no meaning, written, decisions, import.
    """
    name_imports = imports.get(name, frozenset())
    meanings = len(name_imports) + (1 if name in written or name in decisions else 0)
    if meanings > 1:
        return ("", "a name with two meanings")
    if meanings == 0:
        return ("", _UNPLACED)
    if name in written:
        return ("models", None)
    if name in decisions:
        return ("decision", None)
    level = next(iter(name_imports))[0]
    if level > 0:
        return ("", "a relative import")
    return ("import", None)


def body_form_refusal(
    source: str, name: str, parameters: Sequence[tuple[str, str, bool]], returns: str
) -> str | None:
    """
    Why a stored body is not exactly the decision function, or None.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return "a body that does not parse"
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        return "a body is one function named like its decision"
    node = tree.body[0]
    if node.name != name:
        return "a body is one function named like its decision"
    if node.decorator_list:
        return "a body with another signature"
    lines = re.split(_LINE_END, source)
    outside = lines[: node.lineno - 1] + lines[node.end_lineno :]
    if any(line.strip() for line in outside):
        return "a body is one function named like its decision"
    args = node.args
    if (
        args.posonlyargs
        or args.vararg
        or args.kwarg
        or args.defaults
        or node.type_params
    ):
        return "a body with another signature"
    if any(default is not None for default in args.kw_defaults):
        return "a body with another signature"
    actual = []
    for arg in args.args:
        actual.append(
            (
                arg.arg,
                ast.unparse(arg.annotation) if arg.annotation is not None else "",
                False,
            )
        )
    for arg in args.kwonlyargs:
        actual.append(
            (
                arg.arg,
                ast.unparse(arg.annotation) if arg.annotation is not None else "",
                True,
            )
        )
    if actual != list(parameters):
        return "a body with another signature"
    if (ast.unparse(node.returns) if node.returns is not None else "") != returns:
        return "a body with another signature"
    if any(isinstance(child, (ast.Import, ast.ImportFrom)) for child in ast.walk(node)):
        return "a body that imports"
    return None


def body_text(source: str) -> str:
    """The function of an accepted body, from its `def` line to its last line, unchanged, ending in a newline."""
    function = ast.parse(source).body[0]
    lines = re.split(_LINE_END, source)
    return (
        "".join(lines[function.lineno - 1 : function.end_lineno]).rstrip("\r\n") + "\n"
    )


def meant(node: ast.expr, forms: Mapping[str, str]) -> str:
    """The dotted name an expression stands for, through the imports of the protocol; "" for any other expression."""
    if isinstance(node, ast.Attribute):
        return f"{meant(node.value, forms)}.{node.attr}"
    return forms.get(node.id, node.id) if isinstance(node, ast.Name) else ""


def quoted_names(
    node: ast.AST, forms: Mapping[str, str], quoted: bool = False
) -> set[str]:
    """
    The names written inside a text that stands where a type is written, at every depth, in the type expression
    `node`. The values of a Literal and the notes of an Annotated are not types.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            parsed = ast.parse(node.value, mode="eval")
        except (SyntaxError, ValueError):
            return set()
        return quoted_names(parsed.body, forms, True)
    if isinstance(node, ast.Name):
        return {node.id} if quoted else set()
    children = list(ast.iter_child_nodes(node))
    if isinstance(node, ast.Subscript):
        form = meant(node.value, forms).rpartition(".")[2]
        if form == "Literal":
            children = [node.value]
        elif form == "Annotated" and isinstance(node.slice, ast.Tuple):
            children = [node.value, *node.slice.elts[:1]]
    return set().union(*(quoted_names(child, forms, quoted) for child in children))


def names_read(
    source: str, imports: Mapping[str, frozenset[tuple[int, str, str, str]]]
) -> list[str] | None:
    """
    The names a piece of written Python reads and does not bind itself, also those quoted in an annotation or in the
    type of a typing.cast, ordered by the first place they stand in the source. None when the compiler's symbol
    tables refuse the source.
    """
    found = bound_and_read(source)
    if found is None:
        return None
    forms = {
        bound: ".".join(filter(None, (module, name)))
        for bound, entries in imports.items()
        for _, module, name, _ in entries
    }
    places: dict[str, tuple[int, int]] = {}
    quoted: set[str] = set()
    local: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ClassDef):
            local.add(node.name)
        if isinstance(node, ast.Name):
            place = (node.lineno, node.col_offset)
            places[node.id] = min(place, places.get(node.id, place))
        written: ast.expr | None = None
        if isinstance(node, ast.AnnAssign | ast.arg):
            written = node.annotation
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            written = node.returns
        elif isinstance(node, ast.Call) and meant(node.func, forms) == "typing.cast":
            written = next(iter(node.args), None)
        if written is not None:
            for name in quoted_names(written, forms):
                quoted.add(name)
                place = (written.lineno, written.col_offset)
                places[name] = min(place, places.get(name, place))
    read = {
        name
        for name in found[1] | (quoted - local)
        if not (name.startswith("__") and name.endswith("__"))
    }
    return sorted(read, key=lambda name: (places.get(name, (0, 0)), name))


def unplaced_name(
    files: Sequence[tuple[str, str]],
    declared: frozenset[str],
    imports: Mapping[str, frozenset[tuple[int, str, str, str]]],
) -> str | None:
    """
    The first name a written file uses that it neither binds nor may take from the language, or None. A name the
    protocol declares is never taken from the language. The files are read as written, their annotations included.
    """
    for _, content in files:
        code = content.replace("from __future__ import annotations\n", "", 1)
        bound = (bound_and_read(code) or (set(), set()))[0]
        for name in names_read(code, imports) or []:
            if name not in bound and (name in declared or not hasattr(builtins, name)):
                return name
    return None


def import_key(name: str) -> tuple[int, list[tuple[int, str]], str]:
    """The place of one imported name among others, as ruff orders them: constants, then classes, then the rest."""
    if len(name) > 1 and name.isupper():
        rank = 0
    elif name[:1].isupper():
        rank = 1
    else:
        rank = 2
    return rank, natural_key(name), name


def natural_key(text: str) -> list[tuple[int, str]]:
    """Order text case-insensitively with each run of digits compared as a number."""
    return [
        (int(part), "") if part.isdigit() else (-1, part)
        for part in re.split(r"(\d+)", text.lower())
    ]


def import_block(
    imports: Mapping[str, tuple[int, str, str, str]],
    models_module: str,
    models: Sequence[str],
) -> str:
    """
    The import statements of the complete module after the `__future__` line, each `from` import one name per line
    so that the formatter keeps it at any length, in ruff's order: the standard
    library, then other packages, then the package the models lie under. `imports` maps each bound name to the one
    import of the source that binds it; `models` are the names taken from the written models module.
    """
    first_party = models_module.split(".")[0]

    def section(module: str) -> int:
        top = module.split(".")[0]
        if top == first_party:
            return 2
        return 0 if top in sys.stdlib_module_names else 1

    # The key: section, `import` before `from`, module order, module, order of the first name.
    statements: list[
        tuple[
            tuple[
                int,
                int,
                list[tuple[int, str]],
                str,
                tuple[int, list[tuple[int, str]], str],
            ],
            str,
        ]
    ] = []
    grouped: dict[str, list[str]] = {}
    for _, module, name, alias in imports.values():
        if not module:
            text = f"import {name} as {alias}" if alias else f"import {name}"
            key = (section(name), 0, natural_key(name), name, import_key(alias))
            statements.append((key, f"{text}\n"))
        elif alias:
            key = (section(module), 1, natural_key(module), module, import_key(name))
            statements.append((key, f"from {module} import {name} as {alias}\n"))
        else:
            grouped.setdefault(module, []).append(name)
    for module, names in grouped.items():
        ordered = sorted(names, key=import_key)
        text = listed_import_text(module, ordered)
        key = (section(module), 1, natural_key(module), module, import_key(ordered[0]))
        statements.append((key, text))
    if models:
        ordered = sorted(models, key=import_key)
        key = (2, 1, natural_key(models_module), models_module, import_key(ordered[0]))
        statements.append((key, listed_import_text(models_module, ordered)))
    statements.sort()
    blocks = (
        "".join(text for key, text in statements if key[0] == number)
        for number in range(3)
    )
    return "\n".join(block for block in blocks if block)


def complete_module(
    bodies: Sequence[ModelFrameBody],
    methods: Sequence[ModelFrameMethod],
    written: frozenset[str],
    imports: Mapping[str, frozenset[tuple[int, str, str, str]]],
    models_module: str,
    handler_name: str,
    handler_class: str,
    stem: str,
) -> tuple[str, ModelFrameRefusal | None]:
    """
    The handler module with every stored body in place of its decision, or the first fault of the bodies. `written`
    are the classes of the written models module.
    """

    def refuse(
        method: str, reason: str, parameter: str = ""
    ) -> tuple[str, ModelFrameRefusal]:
        return "", ModelFrameRefusal(method=method, parameter=parameter, reason=reason)

    decisions = frozenset(method.name for method in methods)
    given: dict[str, str] = {}
    for body in bodies:
        if body.name in given:
            return refuse(body.name, "two bodies for one decision")
        if body.name not in decisions:
            return refuse(body.name, "a body for no decision")
        given[body.name] = body.source
    for method in methods:
        if method.name not in given:
            return refuse(method.name, "a decision without a body")
        fault = body_form_refusal(
            given[method.name],
            method.name,
            [(p.name, p.type, p.keyword_only) for p in method.parameters],
            method.returns,
        )
        if fault is not None:
            return refuse(method.name, fault)

    table = dict(imports)
    signature_types = [
        text for m in methods for text in (m.returns, *(p.type for p in m.parameters))
    ]
    if any(re.search(r"\bdatetime\b", text) for text in signature_types):
        # The frame brings `datetime` for a signature that names it.
        supplied = frozenset({(0, "datetime", "datetime", "")})
        table["datetime"] = table.get("datetime", frozenset()) | supplied

    taken: dict[str, tuple[int, str, str, str]] = {}
    models: set[str] = {
        node.id
        for node in ast.walk(ast.parse(handler_class))
        if isinstance(node, ast.Name) and node.id in written
    }
    for method in methods:
        names = names_read(given[method.name], table)
        if names is None:
            return refuse(method.name, "a body that does not parse")
        for name in names:
            found = table.get(name, frozenset())
            from_builtins = all(entry[1] == "builtins" for entry in found)
            if hasattr(builtins, name) and from_builtins and name not in written:
                continue
            source, reason = name_source(name, written, decisions, table)
            if reason is None and source == "import" and name == handler_name:
                reason = "a name with two meanings"
            if reason is not None:
                return refuse(method.name, reason, name)
            if source == "models":
                models.add(name)
            elif source == "import":
                taken[name] = next(iter(found))

    block = import_block(taken, models_module, sorted(models))
    code = "\n\n".join(
        (handler_class, *(body_text(given[method.name]) for method in methods))
    )
    return (
        f"{_SPDX}"
        f'"""Handler of node_{stem}."""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        f"{block}"
        "\n\n"
        f"{code}"
    ), None


def _refused(*refusals: ModelFrameRefusal) -> ModelNodeFrameComputeResult:
    """A refused protocol: the refusals and no output at all."""
    return ModelNodeFrameComputeResult(refusals=refusals)


class HandlerNodeFrameCompute:
    """COMPUTE: write a node's handler frame from its one protocol; no file, clock or bus."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["compute"] = "compute"

    def handle(
        self, request: ModelNodeFrameComputeRequest | ModelNodeFrameCommandRequest
    ) -> ModelNodeFrameComputeResult:
        payload = (
            request.root
            if isinstance(request, ModelNodeFrameCommandRequest)
            else request
        )
        # Both layout operations call back through FRAME_COMPUTE for the plain frame.
        if isinstance(payload, ModelNodeFrameLayoutRequest):
            from omnimarket.nodes.node_node_frame_compute.container.container_frame_layout import (
                FRAME_LAYOUT,
            )

            return FRAME_LAYOUT.handle(payload)
        if isinstance(payload, ModelNodeFrameProfileRequest):
            from omnimarket.nodes.node_node_frame_compute.container.container_frame_profile import (
                PROFILE,
            )

            return PROFILE.handle(payload)

        request = payload
        versioned = request.versioned_reducer
        if versioned is not None and request.node_kind is not EnumCodeNodeKind.REDUCER:
            return _refused(
                ModelFrameRefusal(
                    parameter="versioned_reducer",
                    reason="a versioned reducer is of the kind reducer",
                )
            )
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
        imports = import_table(tree)
        declared = frozenset(n.name for n in tree.body if isinstance(n, ast.ClassDef))
        means = form_names(imports, declared)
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
                record, refusal = read_record(node, frozenset(known), foreign, means)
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

        if request.picks and request.node_kind is EnumCodeNodeKind.REDUCER:
            pick = request.picks[0]
            return _refused(
                ModelFrameRefusal(
                    method=pick.decision,
                    parameter=pick.parameter,
                    reason="picks require a compute node",
                )
            )
        picks, refusal = _resolve_picks(request.picks, methods, records)
        if refusal is not None:
            return _refused(refusal)

        outputs: tuple[ModelFrameField, ...] = ()
        inputs: Sequence[ModelFrameField]
        if versioned is not None:
            refusal = versioned_reducer_refusal(versioned, methods, records, enums)
            if refusal is not None:
                return _refused(refusal)
            event_name = (
                next(m for m in methods if m.name == versioned.event_fault)
                .parameters[0]
                .type
            )
            result_record = next(
                r for r in records if r.name == versioned.result_record
            )
            row_type = next(f.type for f in result_record.fields if f.name == "row")
            inputs = (
                ModelFrameField(name="row", type=row_type),
                ModelFrameField(name="row_version", type="str"),
                ModelFrameField(name="event", type=event_name),
            )
            result_name = result_record.name
        elif request.node_kind is EnumCodeNodeKind.REDUCER:
            refusal = reducer_refusal(methods, records)
            if refusal is not None:
                return _refused(refusal)
            inputs = methods[0].parameters
            result_name = methods[0].returns
        else:
            inputs, refusal = request_fields(methods, picks)
            if refusal is not None:
                return _refused(refusal)
            outputs = result_fields(methods, picks)
            result_name = result_model

        package = f"node_{stem}"
        models_module = f"{request.package_root}.{package}.models.model_{stem}"
        handler_module = f"{request.package_root}.{package}.handlers.handler_{stem}"
        classes = [enum_text(enum) for enum in enums]
        classes += [
            class_text(
                record.name, record.fields, "A record of the protocol.", record.strict
            )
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
        header = models_header(body, used_forms(records, means))
        models_source = f'{_SPDX}"""Models of {package}."""\n\n{header}\n\n{body}'
        if versioned is not None:
            handler_class = versioned_handle_text(
                handler_name, request_model, versioned, methods, records, enums
            )
        elif request.node_kind is EnumCodeNodeKind.REDUCER:
            handler_class = reducer_handle_text(handler_name, request_model, methods[0])
        else:
            handler_class = compute_handle_text(
                handler_name, request_model, result_model, methods, outputs, picks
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
        complete: tuple[tuple[str, str], ...] = ()
        if request.bodies:
            written = {*known, request_model}
            if request.node_kind is EnumCodeNodeKind.COMPUTE:
                written.add(result_model)
            module, refusal = complete_module(
                request.bodies,
                methods,
                frozenset(written),
                imports,
                models_module,
                handler_name,
                handler_class,
                stem,
            )
            if refusal is not None:
                return _refused(refusal)
            complete = tuple(
                (path, module if path == handler_path else content)
                for path, content in files
            )
        missing = unplaced_name(
            (*files, *complete),
            frozenset({*known, request_model, result_model}),
            imports,
        )
        if missing is not None:
            return _refused(ModelFrameRefusal(parameter=missing, reason=_UNPLACED))
        return ModelNodeFrameComputeResult(
            complete_files=tuple(
                ModelGeneratedFile(relative_path=path, content=content)
                for path, content in complete
            ),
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
