# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge changed python files against the rule: logic in node handlers, declarations in contracts (OMN-28642)."""

from __future__ import annotations

import ast
import copy
import logging
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

import yaml

from omnimarket.models.canonical_architecture.model_canonical_architecture_check import (
    ModelArchitectureCommit,
    ModelArchitectureFileChange,
    ModelArchitectureFinding,
    ModelCanonicalArchitectureCheckRequest,
    ModelCanonicalArchitectureCheckResult,
    ModelRepairShareWeek,
)

LOG = logging.getLogger(__name__)

Policy = Mapping[str, Sequence[str]]
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def file_home(path: str, policy: Policy) -> str:
    """Return the home category for a repository file path."""
    parts = PurePosixPath(path).parts
    if not parts:
        return "ignored"
    dirs = parts[:-1]
    name = parts[-1]
    if not name.endswith(".py"):
        return "ignored"
    if any(d in policy.get("ignored_dirs", ()) for d in dirs) or name.startswith(
        tuple(policy.get("ignored_prefixes", ()))
    ):
        return "ignored"
    if any(d in policy.get("data_dirs", ()) for d in dirs) or name.startswith(
        tuple(policy.get("data_prefixes", ()))
    ):
        return "data"
    if len(parts) >= 5 and parts[0] == "src" and parts[2] == "nodes":
        if name in policy.get("shell_files", ()):
            return "shell"
        if name == "handler.py" or name.startswith("handler_"):
            return "handler"
        return "helper"
    return "outside"


def has_no_behaviour(node: FunctionNode) -> bool:
    """Return whether the function has no behaviour of its own."""
    body = node.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        ):
            continue
        if isinstance(stmt, ast.Raise) and stmt.exc is not None:
            exc = stmt.exc.func if isinstance(stmt.exc, ast.Call) else stmt.exc
            if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
                continue
        return False
    return True


def is_forwarding_init(node: FunctionNode) -> bool:
    """Return True when node is a forwarding __init__ calling super().__init__."""
    if node.name != "__init__" or not node.body:
        return False
    body = node.body
    if (
        isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Expr):
        return False
    call = body[0].value
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr != "__init__" or not isinstance(call.func.value, ast.Call):
        return False
    super_call = call.func.value
    return isinstance(super_call.func, ast.Name) and super_call.func.id == "super"


def has_decorator(node: FunctionNode, names: Sequence[str]) -> bool:
    """Return True when a decorator on node has a name in names."""
    for decorator in node.decorator_list:
        target: ast.expr = (
            decorator.func if isinstance(decorator, ast.Call) else decorator
        )
        name: str | None = None
        if isinstance(target, ast.Name):
            name = target.id
        elif isinstance(target, ast.Attribute):
            name = target.attr
        if name is not None and name in names:
            return True
    return False


def is_declarative_branch(node: ast.stmt) -> bool:
    """Return whether a top-level statement only declares something."""
    if isinstance(node, ast.If):
        if node.orelse:
            return False
        test = node.test
        if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
            return True
        if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
            return True
        if (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
            and len(test.ops) == 1
            and len(test.comparators) == 1
            and len(node.body) == 1
            and isinstance(node.body[0], (ast.Expr, ast.Raise))
        ):
            return True
        return False
    if isinstance(node, ast.Try):
        if not node.body:
            return False
        if not all(
            isinstance(stmt, (ast.Import, ast.ImportFrom)) for stmt in node.body
        ):
            return False
        return all(
            isinstance(handler.type, ast.Name)
            and handler.type.id in {"ImportError", "ModuleNotFoundError"}
            for handler in node.handlers
        )
    return False


def holds_lambda(node: ast.stmt) -> bool:
    """Return True when an assignment stores a lambda in a display."""
    if isinstance(node, ast.Assign):
        value: ast.expr | None = node.value
    elif isinstance(node, ast.AnnAssign):
        value = node.value
    else:
        return False
    if value is None:
        return False
    stack: list[ast.expr] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, ast.Lambda):
            return True
        if isinstance(current, ast.Dict):
            stack.extend(item for item in current.values if item is not None)
            stack.extend(key for key in current.keys if key is not None)
        elif isinstance(current, (ast.List, ast.Tuple, ast.Set)):
            stack.extend(current.elts)
    return False


def code_lines(node: ast.stmt) -> int:
    """Count non-blank unparsed lines after stripping docstrings."""
    copy_node = copy.deepcopy(node)
    for child in ast.walk(copy_node):
        if (
            isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and child.body
            and isinstance(child.body[0], ast.Expr)
            and isinstance(child.body[0].value, ast.Constant)
            and isinstance(child.body[0].value.value, str)
        ):
            child.body = child.body[1:]
            if not child.body:
                child.body = [ast.Pass()]
    return sum(1 for line in ast.unparse(copy_node).splitlines() if line.strip())


def logic_statements(
    body: Sequence[ast.stmt], decorators: Sequence[str], prefix: str = ""
) -> list[tuple[str, ast.stmt]]:
    """Return logic-holding statements in source order with qualified names."""
    results: list[tuple[str, ast.stmt]] = []
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                not has_no_behaviour(node)
                and not is_forwarding_init(node)
                and not has_decorator(node, decorators)
            ):
                results.append((prefix + node.name, node))
        elif isinstance(node, ast.ClassDef):
            results.extend(
                logic_statements(node.body, decorators, prefix + node.name + ".")
            )
        elif isinstance(
            node,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.With,
                ast.AsyncWith,
                ast.Try,
                ast.TryStar,
                ast.Match,
            ),
        ):
            if not is_declarative_branch(node):
                results.append((prefix + type(node).__name__.lower(), node))
        elif holds_lambda(node):
            results.append((prefix + "lambda", node))
    return results


def logic_sizes(text: str, decorators: Sequence[str]) -> list[tuple[str, int, int]]:
    """Return (name, line, size) for each logic statement in text."""
    return [
        (name, stmt.lineno, code_lines(stmt))
        for name, stmt in logic_statements(ast.parse(text).body, decorators)
    ]


def handler_classes(text: str) -> list[str]:
    """Return top-level classes defining a handle method, in source order."""
    return [
        node.name
        for node in ast.parse(text).body
        if isinstance(node, ast.ClassDef)
        and any(
            isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            and child.name == "handle"
            for child in node.body
        )
    ]


def declared_names(contract_text: str | None) -> set[str]:
    """Return names declared in a YAML contract."""
    if contract_text is None:
        return set()
    try:
        parsed: object = yaml.safe_load(contract_text)
    except yaml.YAMLError:
        return set()
    names: set[str] = set()
    stack: list[object] = [parsed]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str) and not any(char.isspace() for char in value):
            segment = value.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            if segment:
                names.add(segment)
    return names


def broken_rule(path: str, text: str, contract_text: str | None, policy: Policy) -> str:
    """Return the architecture rule broken by logic in this file, or empty."""
    home = file_home(path, policy)
    if home == "ignored":
        return ""
    if home == "shell":
        return "node-shell-logic"
    if home == "data":
        return "logic-in-data-shape"
    if home == "helper":
        return "helper-module"
    if home == "outside":
        return "logic-outside-nodes"
    if home != "handler":
        return ""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return "helper-module"
    classes = [node.name for node in tree.body if isinstance(node, ast.ClassDef)]
    if not classes:
        return "helper-module"
    declared = declared_names(contract_text)
    if (
        any(name in declared for name in classes)
        or PurePosixPath(path).stem in declared
    ):
        return ""
    return "handler-not-in-contract" if handler_classes(text) else "helper-module"


def canonical_place(path: str) -> str:
    """Return the canonical handler path pattern for the given path."""
    parts = PurePosixPath(path).parts
    if len(parts) >= 5 and parts[0] == "src" and parts[2] == "nodes":
        return "/".join(parts[:4]) + "/handlers/handler_<name>.py"
    if len(parts) >= 3 and parts[0] == "src":
        return "src/" + parts[1] + "/nodes/node_<name>/handlers/handler_<name>.py"
    return "nodes/node_<name>/handlers/handler_<name>.py"


def refusal_text(
    path: str, line: int, rule: str, name: str, size: int, allowed: int
) -> str:
    """Build a one-sentence refusal telling the author what to do."""
    start = f"{path}:{line}: [{rule}] {name} "
    if allowed > 0:
        middle = f"grows this file's logic from {allowed} to {size} lines and it may only shrink"
    elif rule == "handler-not-in-contract":
        middle = "is in a handler that the node's contract.yaml does not name"
    else:
        middle = "is new logic outside a handler"
    if rule == "handler-not-in-contract":
        end = "; name the handler class in the node's contract.yaml"
    else:
        end = f"; write it in a handler class with a handle method that the contract names, in {canonical_place(path)}"
    return start + middle + end


def allowed_size(change: ModelArchitectureFileChange, policy: Policy) -> dict[str, int]:
    """Return base-text logic sizes by name when the old file broke a rule."""
    if change.base_text is None:
        return {}
    old = change.old_path or change.path
    try:
        if broken_rule(old, change.base_text, change.contract_text, policy) == "":
            return {}
        sizes: dict[str, int] = {}
        for name, _line, size in logic_sizes(
            change.base_text, policy["field_rule_decorators"]
        ):
            sizes[name] = sizes.get(name, 0) + size
        return sizes
    except SyntaxError:
        return {}


def judge_change(
    change: ModelArchitectureFileChange, policy: Policy
) -> ModelArchitectureFinding | None:
    """Judge one changed file, returning a finding when it is rejected."""
    if change.head_text is None:
        return None
    try:
        rule = broken_rule(change.path, change.head_text, change.contract_text, policy)
        sizes = logic_sizes(change.head_text, policy["field_rule_decorators"])
    except SyntaxError as error:
        line = error.lineno or 1
        return ModelArchitectureFinding.model_validate(
            {
                "path": change.path,
                "line": line,
                "rule": "unreadable-python",
                "name": "module",
                "logic_lines": 0,
                "allowed_lines": 0,
                "message": f"{change.path}:{line}: [unreadable-python] python cannot parse this file, so where its logic lives cannot be judged",
            }
        )
    if rule == "" or not sizes:
        return None
    allowed = allowed_size(change, policy)
    total = sum(size for _, _, size in sizes)
    allowance = sum(allowed.values())
    if total <= allowance:
        return None
    culprit = next(
        (
            (name, line, size)
            for name, line, size in sizes
            if size > allowed.get(name, 0)
        ),
        sizes[0],
    )
    name, line, _ = culprit
    return ModelArchitectureFinding.model_validate(
        {
            "path": change.path,
            "line": line,
            "rule": rule,
            "name": name,
            "logic_lines": total,
            "allowed_lines": allowance,
            "message": refusal_text(change.path, line, rule, name, total, allowance),
        }
    )


def stays_canonical(paths: Sequence[str], policy: Policy) -> bool | None:
    """Return whether changed product files stay canonical, or None if no node is touched."""
    ignored_dirs = policy.get("ignored_dirs", ())
    ignored_prefixes = policy.get("ignored_prefixes", ())
    product: list[str] = []
    for path in paths:
        parts = PurePosixPath(path).parts
        if not parts or parts[0] != "src":
            continue
        if any(part in ignored_dirs for part in parts):
            continue
        if parts[-1].startswith(tuple(ignored_prefixes)):
            continue
        product.append(path)

    def in_node(path: str) -> bool:
        parts = PurePosixPath(path).parts
        return len(parts) >= 5 and parts[2] == "nodes"

    if not any(in_node(path) for path in product):
        return None
    return all(
        (in_node(path) and not path.endswith(".py"))
        or file_home(path, policy) in ("handler", "data")
        for path in product
    )


def repair_shares(
    commits: Sequence[ModelArchitectureCommit], policy: Policy
) -> list[ModelRepairShareWeek]:
    """Count remaining commits and canonical repairs per week."""
    counts: dict[str, list[int]] = {}
    for commit in commits:
        verdict = stays_canonical(commit.paths, policy)
        if verdict is None:
            continue
        entry = counts.setdefault(commit.week, [0, 0])
        entry[0] += 1
        if verdict:
            entry[1] += 1
    return [
        ModelRepairShareWeek(week=week, node_repairs=total, canonical_repairs=canonical)
        for week, (total, canonical) in sorted(counts.items())
    ]


class HandlerCanonicalArchitectureCheckCompute:
    """Compute canonical architecture check results for a request."""

    def handle(
        self, request: ModelCanonicalArchitectureCheckRequest
    ) -> ModelCanonicalArchitectureCheckResult:
        policy = request.policy
        findings = sorted(
            (
                finding
                for change in request.changes
                if (finding := judge_change(change, policy)) is not None
            ),
            key=lambda finding: (finding.path, finding.line),
        )
        for finding in findings:
            LOG.error("%s", finding.message)
        return ModelCanonicalArchitectureCheckResult(
            status="failed" if findings else "passed",
            files_judged=len(request.changes),
            findings=findings,
            shares=repair_shares(request.commits, policy),
        )


__all__ = ["HandlerCanonicalArchitectureCheckCompute"]
