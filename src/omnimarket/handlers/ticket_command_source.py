# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Recognize the registered Click command's contract load, invocation and send.

This is a conservative source check for the shipping ticket adapter. It does not
import a checkout or claim a live broker accepted a message.
"""

from __future__ import annotations

import ast
from collections.abc import Sequence


def _definition(body: Sequence[ast.stmt], name: str) -> list[ast.stmt]:
    """Only immediate, unique definitions can supply a link in the call chain."""
    definitions = [
        part.body
        for part in body
        if isinstance(part, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and part.name == name
    ]
    return definitions[0] if len(definitions) == 1 else []


def _statements(body: Sequence[ast.stmt]) -> list[str]:
    """Canonicalize syntax, excluding comments, docstrings and nested helpers."""
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        body = body[1:]
    return [
        ast.unparse(stmt)
        for stmt in body
        if not isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def _registered(body: list[ast.stmt]) -> bool:
    imports = _statements(
        [s for s in body if isinstance(s, (ast.Import, ast.ImportFrom))]
    )
    if (
        "from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller"
        not in imports
    ):
        return False
    group = [
        stmt
        for stmt in body
        if isinstance(stmt, ast.FunctionDef) and stmt.name == "ticket_group"
    ]
    if len(group) != 1 or "click.group('ticket')" not in [
        ast.unparse(d) for d in group[0].decorator_list
    ]:
        return False
    return any(
        isinstance(stmt, ast.For)
        and isinstance(stmt.iter, ast.Tuple)
        and any(
            isinstance(op, ast.Constant) and op.value == "read" for op in stmt.iter.elts
        )
        and ast.unparse(stmt.target) == "_operation"
        and _statements(stmt.body) == ["ticket_group.add_command(_command(_operation))"]
        for stmt in body
    )


def _loads(body: list[ast.stmt], module: str) -> bool:
    return _statements(_definition(body, "load_ticket_topics")) == [
        f"contract = yaml.safe_load(resources.files({module!r}).joinpath('contract.yaml').read_text())",
        "dispatch = contract['runtime_dispatch']",
        "return ModelScmTopics(command=dispatch['command_topic'], **dispatch['terminal_events'])",
    ]


def _invokes(body: list[ast.stmt]) -> bool:
    factory = _definition(body, "_command")
    statements = _statements(factory)
    if "decorated = _with_bus_options(command)" not in statements:
        return False
    if not statements[-1].startswith("return click.command(") or not statements[
        -1
    ].endswith(")(decorated)"):
        return False
    command = _definition(factory, "command")
    if not any(
        isinstance(s, ast.Try)
        and _statements(s.body) == ["terminal = asyncio.run(call())"]
        for s in command
    ):
        return False
    match _definition(command, "call"):
        case [
            ast.AsyncWith(
                items=[item],
                body=[ast.Return(value=ast.Await(value=ast.Call() as send))],
            )
        ]:
            return (
                ast.unparse(item.context_expr) == "_open_bus(bus_opts)"
                and isinstance(item.optional_vars, ast.Name)
                and item.optional_vars.id == "opened"
                and ast.unparse(send.func) == "ScmBusCaller(opened).call_topics"
                and [ast.unparse(k.value) for k in send.keywords if k.arg == "topics"]
                == ["load_ticket_topics()"]
            )
        case _:
            return False


def _sends(body: list[ast.stmt]) -> bool:
    for part in body:
        if isinstance(part, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            return False
        match part:
            case ast.Expr(
                value=ast.Await(value=ast.Call(func=target, args=[topic, *_]))
            ):
                if ast.unparse(target) == "self._bus.publish":
                    return ast.unparse(topic) == "topics.command"
    return False


def _publishes(transport: str) -> bool:
    caller = _definition(ast.parse(transport).body, "ScmBusCaller")
    if "self._bus = require_ungrouped(bus)" not in _statements(
        _definition(caller, "__init__")
    ):
        return False
    method = _definition(caller, "call_topics")
    if any(
        isinstance(n, ast.Name) and n.id == "topics" and isinstance(n.ctx, ast.Store)
        for stmt in method
        for n in ast.walk(stmt)
    ):
        return False
    for stmt in method:
        if isinstance(stmt, (ast.Return, ast.Raise)):
            return False
        if isinstance(stmt, ast.Try) and _sends(stmt.body):
            return True
    return False


def ticket_cli_sends(module: str, cli: str, transport: str) -> bool:
    body = ast.parse(cli).body
    return (
        _registered(body)
        and _loads(body, module)
        and _invokes(body)
        and _publishes(transport)
    )
