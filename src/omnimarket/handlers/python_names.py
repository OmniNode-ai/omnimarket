# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which names a piece of Python binds and reads, from the compiler's symbol tables. Pure, stdlib only.

Shared by the delegation quality gate's ``names_resolve`` check (OMN-19529) and the join of a split code job
(OMN-28483).
"""

from __future__ import annotations

import ast
import builtins
import symtable

#: Names every module has without defining them.
_MODULE_NAMES = frozenset(
    {
        "__annotations__",
        "__builtins__",
        "__cached__",
        "__class__",
        "__doc__",
        "__file__",
        "__loader__",
        "__module__",
        "__name__",
        "__package__",
        "__path__",
        "__qualname__",
        "__spec__",
    }
)


def bound_and_read(code: str) -> tuple[set[str], set[str]] | None:
    """The module-scope names the code binds, and those it reads. None if unparseable.

    A module-scope symbol that is assigned, imported or defined is bound.
    Inside a function or class, a symbol the compiler resolved to the global
    scope is read from the module, as is any symbol read at module scope.
    """
    try:
        top = symtable.symtable(code, "<source>", "exec")
    except SyntaxError:
        return None
    bound = {
        symbol.get_name()
        for symbol in top.get_symbols()
        if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()
    }
    referenced: set[str] = set()

    def _walk(table: symtable.SymbolTable) -> None:
        for symbol in table.get_symbols():
            if symbol.is_declared_global() and symbol.is_assigned():
                # ``global x`` then ``x = ...`` inside a function binds x.
                bound.add(symbol.get_name())
            if not symbol.is_referenced():
                continue
            if table.get_type() == "module" or symbol.is_global():
                referenced.add(symbol.get_name())
        for child in table.get_children():
            _walk(child)

    _walk(top)
    return bound, referenced


def unbound_names(source: str) -> set[str]:
    """Names a module reads that nothing in it defines or imports.

    Empty when the module does not parse, or holds a star import that may bind any name.
    """
    names = bound_and_read(source)
    if names is None or any(
        isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names)
        for node in ast.walk(ast.parse(source))
    ):
        return set()
    bound, read = names
    return read - bound - _MODULE_NAMES - set(dir(builtins))


__all__ = ["bound_and_read", "unbound_names"]
