# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Statements on tables without row security name the customer (OMN-15797 AC1).

A table with a customer column and no row security has nothing but the statement
itself to keep one customer off another's row. A SELECT, UPDATE or DELETE on it
must constrain the column in its WHERE, and an ``ON CONFLICT`` target on it must
include it. A table has the column when a migration gives it one, or when any
INSERT read here lists it.

``policy.yaml`` registers what does not yet do so, each with its owner. A
statement not registered is refused, a registered one that is gone is refused,
and a test pins the size of the register.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path

import yaml

from ..models.model_rls_read_tenant_seam_check import (
    ModelRlsReadTenantSeamCheckRequest,
    ModelRlsReadTenantSeamCheckResult,
    ModelStatementPolicy,
)

_POLICY = Path(__file__).resolve().parents[1] / "policy.yaml"

_ENABLE_RLS = re.compile(
    r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([A-Za-z0-9_.\"]+)\s+"
    r"ENABLE\s+ROW\s+LEVEL\s+SECURITY",
    re.IGNORECASE,
)


def rls_relations(root: Path) -> frozenset[str]:
    """Every relation this repo's own migrations put under RLS."""
    found: set[str] = set()
    for sql_path in root.rglob("migrations/*.sql"):
        for match in _ENABLE_RLS.finditer(sql_path.read_text(errors="ignore")):
            found.add(match.group(1).strip('"').split(".")[-1])
    return frozenset(found)


def load_policy() -> ModelStatementPolicy:
    return ModelStatementPolicy.model_validate(yaml.safe_load(_POLICY.read_text()))


_CREATE_TABLE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w.\"]+)\s*\((.*?)\)\s*;",
    re.IGNORECASE | re.DOTALL,
)
_ALTER_TABLE = re.compile(
    r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?([\w.\"]+)", re.IGNORECASE
)
_ADD_TENANT = re.compile(
    r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?tenant_id\b", re.IGNORECASE
)
_STATEMENT = re.compile(r"^\s*(SELECT|UPDATE|DELETE|INSERT|WITH)\b")
_TABLE_REF = re.compile(
    r"\b(?:FROM|UPDATE|JOIN|INTO)\s+(?:public\.)?(\{self\._table\}|[a-z_]\w*)"
)
_NAMES_CUSTOMER = re.compile(r"\btenant_id\s*(?:=|IN\b)", re.IGNORECASE)
_CONFLICT = re.compile(r"\bON\s+CONFLICT\b\s*(\(([^)]*)\))?", re.IGNORECASE)
_INSERT_COLUMNS = re.compile(
    r"\bINTO\s+(?:public\.)?(\{self\._table\}|\w+)\s*\(([^)]*\btenant_id\b[^)]*)\)",
    re.IGNORECASE,
)

#: (repository, file, function or constant, verb, table)
StatementKey = tuple[str, str, str, str, str]


def _sql_texts(tree: ast.Module) -> Iterator[tuple[str, str]]:
    """Yield (enclosing function or constant name, SQL text) for each literal."""

    def walk(node: ast.AST, scope: str) -> Iterator[tuple[str, str]]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            scope = node.name
        elif isinstance(node, ast.Assign | ast.AnnAssign) and scope == "<module>":
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            scope = ast.unparse(target)
        if isinstance(node, ast.JoinedStr):
            yield (
                scope,
                "".join(
                    str(v.value)
                    if isinstance(v, ast.Constant)
                    else "{" + ast.unparse(v.value) + "}"
                    for v in node.values
                    if isinstance(v, ast.Constant | ast.FormattedValue)
                ),
            )
            return
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield scope, node.value
        for child in ast.iter_child_nodes(node):
            yield from walk(child, scope)

    yield from walk(tree, "<module>")


def _sources(root: Path) -> Iterator[tuple[str, str, str]]:
    """Yield (relative path, scope, statement) for the product code of a tree."""
    for py_path in sorted(root.rglob("*.py")):
        rel = py_path.relative_to(root)
        if {"tests", "fixtures", ".venv", "node_modules"} & set(rel.parts):
            continue
        if rel.name.startswith("test_") or rel.name == Path(__file__).name:
            continue
        source = py_path.read_text(errors="ignore")
        if not re.search(r"SELECT|UPDATE|DELETE|INSERT", source):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for scope, text in _sql_texts(tree):
            if _STATEMENT.match(text):
                yield rel.as_posix(), scope, re.sub(r"--[^\n]*", "", text)


def customer_tables(roots: Mapping[str, Path]) -> frozenset[str]:
    """Tables with a customer column and no row security, across ``roots``."""
    customer: set[str] = set()
    secured: set[str] = set()
    for root in roots.values():
        for sql_path in root.rglob("*.sql"):
            if "migrations" not in sql_path.parts or "rollback" in sql_path.parts:
                continue
            sql = re.sub(r"--[^\n]*", "", sql_path.read_text(errors="ignore"))
            for match in _CREATE_TABLE.finditer(sql):
                if re.search(r"(^|,)\s*tenant_id\b", match.group(2), re.IGNORECASE):
                    customer.add(match.group(1).strip('"').split(".")[-1])
            for statement in sql.split(";"):
                altered = _ALTER_TABLE.search(statement)
                if altered and _ADD_TENANT.search(statement):
                    customer.add(altered.group(1).strip('"').split(".")[-1])
            secured.update(
                m.group(1).strip('"').split(".")[-1] for m in _ENABLE_RLS.finditer(sql)
            )
        for _rel, _scope, text in _sources(root):
            customer.update(m.group(1) for m in _INSERT_COLUMNS.finditer(text))
    return frozenset(customer - secured)


def _names_no_customer(text: str) -> bool:
    verb = text.split()[0].upper()
    if verb == "INSERT":
        conflict = _CONFLICT.search(text)
        return conflict is not None and "tenant_id" not in (conflict.group(2) or "")
    where = re.split(r"\bWHERE\b", text, maxsplit=1, flags=re.IGNORECASE)
    return len(where) == 1 or not _NAMES_CUSTOMER.search(where[1])


def unnamed_statements(roots: Mapping[str, Path]) -> Counter[StatementKey]:
    """Every statement on a customer table that names no customer."""
    tables = customer_tables(roots)
    placeholder = "{self._table}"
    found: Counter[StatementKey] = Counter()
    for repo, root in roots.items():
        sources = list(_sources(root))
        # "{self._table}" is a customer table only where the module writes tenant_id to it.
        carries = {
            rel
            for rel, _scope, text in sources
            for m in _INSERT_COLUMNS.finditer(text)
            if m.group(1) == placeholder
        }
        for rel, scope, text in sources:
            hit = next(
                (
                    m.group(1)
                    for m in _TABLE_REF.finditer(text)
                    if m.group(1) in tables
                    and (m.group(1) != placeholder or rel in carries)
                ),
                None,
            )
            if hit and _names_no_customer(text):
                found[(repo, rel, scope, text.split()[0].upper(), hit)] += 1
    return found


def repository_roots(
    request: ModelRlsReadTenantSeamCheckRequest, policy: ModelStatementPolicy
) -> dict[str, Path]:
    """This repository, the installed packages, then the checkouts the request names."""
    this = Path(request.repo_root)
    roots = {"omnimarket": this / policy.repository_sources["omnimarket"]}
    for name, package in policy.installed_packages.items():
        spec = importlib.util.find_spec(package)
        if spec is not None and spec.origin is not None:
            roots[name] = Path(spec.origin).parent
    for name, location in request.repositories.items():
        roots[name] = Path(location) / policy.repository_sources.get(name, ".")
    missing = sorted(name for name, path in roots.items() if not path.is_dir())
    if missing:
        raise ValueError(f"not a directory: {', '.join(missing)}")
    return roots


def statement_problems(
    found: Counter[StatementKey],
    read: set[str],
    tables: frozenset[str],
    policy: ModelStatementPolicy,
) -> tuple[list[str], list[str]]:
    """(new statements, register entries whose statement is gone).

    An entry is judged gone only when its repository was read and the read knows
    its table has a customer column; a table whose migration lives in a
    repository that was not read is not evidence of a repair.
    """
    registered = Counter({row.key: row.count for row in policy.open_statements})
    new = [" | ".join(key) for key in sorted(found - registered)]
    stale = [
        " | ".join(key)
        for key in sorted(registered - found)
        if key[0] in read and key[4] in tables
    ]
    return new, stale


class HandlerRlsReadTenantSeamCheck:
    """Read the trees and judge every statement on a customer table."""

    def handle(
        self, request: ModelRlsReadTenantSeamCheckRequest
    ) -> ModelRlsReadTenantSeamCheckResult:
        policy = load_policy()
        roots = repository_roots(request, policy)
        tables = customer_tables(roots)
        found = unnamed_statements(roots)
        new, stale = statement_problems(found, set(roots), tables, policy)
        return ModelRlsReadTenantSeamCheckResult(
            exit_code=1 if new or stale else 0,
            open_lines=tuple(
                f"OPEN {row.owner} | {' | '.join(row.key)}"
                for row in policy.open_statements
                if row.key in found
            ),
            new=tuple(new),
            stale=tuple(stale),
            not_read=tuple(sorted(set(policy.repository_sources) - set(roots))),
        )
