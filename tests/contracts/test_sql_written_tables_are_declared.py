# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Every table that Python SQL writes has a declaration or a listed reason.

A table nobody declares gets no owner and no grant. A declaration is a
``db_tables`` entry of a node contract (``db_io`` or ``identity_io``) or a row
of scripts/application-relation-ownership.yaml. A table declared by neither is
listed under ``written_elsewhere`` in that file: a local SQLite store, bound to
the files that write it, or a table whose owner is in another repository.

The scan reads string literals and f-strings whose braces name a string
constant. It does not see a table name built any other way, or a write made
through an adapter method instead of SQL.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "scripts/application-relation-ownership.yaml"
SOURCES = ("src/omnimarket", "scripts")
# A file with none of these words neither writes a table nor names one.
_WORTH_PARSING = re.compile(r"insert|update|delete|table", re.IGNORECASE)
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_WRITE = (
    r"\b(?:INSERT\s+(?:OR\s+[A-Z]+\s+)?INTO"
    r"|DELETE\s+FROM(?:\s+ONLY)?"
    r"|UPDATE(?:\s+ONLY)?(?=\s+[\w.\"]+(?:\s+(?:AS\s+)?(?!SET\b)\w+)?\s+SET\b))"
    r"\s+(?:\"?[a-z_]\w*\"?\.)?\"?(?P<name>[a-z_]\w*)\b"
)
# Upper-case keywords anywhere; any case only in text that opens as a statement,
# so that prose such as "delete from the queue" is not read as SQL.
_UPPER_WRITE = re.compile(_WRITE)
_ANY_CASE_WRITE = re.compile(_WRITE, re.IGNORECASE)
_STATEMENT = re.compile(
    r"\s*(?:insert\s+(?:or\s+\w+\s+)?into|delete\s+from|update\s+[\w.\"]+\s+set|with\s+\w+\s+as)\b",
    re.IGNORECASE,
)


def _load(path: Path) -> dict[str, Any]:
    return yaml.load(path.read_text(encoding="utf-8"), _LOADER) or {}


def _constants(tree: ast.Module) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            found.update(
                {t.id: value.value for t in targets if isinstance(t, ast.Name)}
            )
    return found


def _strings(tree: ast.Module, constants: dict[str, str]) -> Iterator[str]:
    """String literals that are not docstrings, with f-string constants filled in."""
    skipped: set[int] = set()
    nodes = list(ast.walk(tree))
    for node in nodes:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skipped.add(id(node.value))
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    skipped.add(id(value))
                    parts.append(str(value.value))
                elif isinstance(value, ast.FormattedValue):
                    inner = value.value
                    name = inner.id if isinstance(inner, ast.Name) else ""
                    parts.append(constants.get(name, "{}"))
            yield "".join(parts)
    for node in nodes:
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skipped
        ):
            yield node.value


@cache
def written_tables(root: Path) -> dict[str, set[str]]:
    """Table name to the Python files whose SQL inserts, updates or deletes in it."""
    trees: dict[str, ast.Module] = {}
    for source in SOURCES:
        for path in sorted((root / source).rglob("*.py")):
            relative = path.relative_to(root)
            if "tests" in relative.parts:
                continue
            code = path.read_text(encoding="utf-8")
            if _WORTH_PARSING.search(code):
                trees[relative.as_posix()] = ast.parse(code)
    per_file = {path: _constants(tree) for path, tree in trees.items()}
    values: dict[str, set[str]] = defaultdict(set)
    for constants in per_file.values():
        for name, value in constants.items():
            values[name].add(value)
    # An imported constant resolves when the whole tree gives its name one value.
    shared = {name: min(found) for name, found in values.items() if len(found) == 1}
    written: dict[str, set[str]] = defaultdict(set)
    for path, tree in trees.items():
        imported = {
            alias.asname or alias.name: shared[alias.name]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.name in shared
        }
        for text in _strings(tree, {**imported, **per_file[path]}):
            pattern = _ANY_CASE_WRITE if _STATEMENT.match(text) else _UPPER_WRITE
            for match in pattern.finditer(text):
                written[match["name"].lower()].add(path)
    return dict(written)


def _declared(root: Path, manifest: dict[str, Any]) -> set[str]:
    rows: list[dict[str, Any]] = [
        *manifest["db_io"]["db_tables"],
        *manifest["database_objects"],
        *manifest["relation_evidence"],
    ]
    for contract in (root / "src/omnimarket/nodes").glob("*/contract.yaml"):
        if "db_tables" not in contract.read_text(encoding="utf-8"):
            continue
        loaded = _load(contract)
        for block in ("db_io", "identity_io"):
            rows.extend((loaded.get(block) or {}).get("db_tables") or [])
    return {row["name"] for row in rows}


def _lines_to_add(name: str, files: set[str]) -> str:
    listed = "".join(f"\n      - {path}" for path in sorted(files))
    return (
        "declare it under db_io.db_tables of the owning contract or of"
        f" {MANIFEST}, or, when the store is local SQLite, add under written_elsewhere:\n"
        f"  - name: {name}\n    reason: local_sqlite\n    files:{listed}"
    )


def undeclared_writes(root: Path, manifest: dict[str, Any] | None = None) -> list[str]:
    """One line per written table with no owner and per list row that is wrong."""
    manifest = manifest or _load(root / MANIFEST)
    written = written_tables(root)
    declared = _declared(root, manifest)
    listed: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for row in manifest.get("written_elsewhere") or []:
        name, reason = row["name"], row.get("reason")
        if name in listed:
            problems.append(f"{name}: listed twice under written_elsewhere")
        listed[name] = row
        if name not in written:
            problems.append(f"{name}: listed, but no Python SQL writes it; drop it")
        elif name in declared:
            problems.append(f"{name}: declared and listed; drop the list row")
        if reason == "local_sqlite":
            for path in sorted(written.get(name, set()) - set(row.get("files", []))):
                problems.append(
                    f"{name}: written by {path}, which its local_sqlite row does not name"
                )
        elif reason != "other_repository" or not row.get("owner"):
            problems.append(
                f"{name}: reason must be local_sqlite, or other_repository with an owner"
            )
    for name in sorted(set(written) - declared - set(listed)):
        problems.append(
            f"{name}: written by {', '.join(sorted(written[name]))} and declared"
            f" nowhere; {_lines_to_add(name, written[name])}"
        )
    return problems


def test_every_written_table_is_declared_or_listed() -> None:
    problems = undeclared_writes(ROOT)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    "name",
    [
        "code_entities",  # f-string over a module constant
        "local_inference_credentials",  # constant imported from another module
        "event_ledger",  # lower-case statement
        "required_contexts",  # schema-qualified
    ],
)
def test_the_scan_reads_each_way_a_table_is_named(name: str) -> None:
    assert name in written_tables(ROOT)


def _plant(root: Path, source: str, **manifest: list[dict[str, Any]]) -> list[str]:
    node = root / "src/omnimarket/nodes/node_planted_effect"
    node.mkdir(parents=True)
    (node / "handler.py").write_text(source, encoding="utf-8")
    return undeclared_writes(
        root,
        {
            "db_io": {"db_tables": []},
            "database_objects": [],
            "relation_evidence": [],
            **manifest,
        },
    )


HANDLER = "src/omnimarket/nodes/node_planted_effect/handler.py"
INSERT = 'SQL = "INSERT INTO planted_rows (a) VALUES (1)"\n'


@pytest.mark.parametrize(
    "source",
    [
        INSERT,
        'SQL = "UPDATE public.planted_rows AS p SET a = 1"\n',
        'T = "planted_rows"\nSQL = f"delete from {T} where a = 1"\n',
    ],
    ids=["insert", "update", "delete"],
)
def test_a_planted_undeclared_write_is_refused(tmp_path: Path, source: str) -> None:
    (problem,) = _plant(tmp_path, source)
    assert problem.startswith(f"planted_rows: written by {HANDLER}")


def test_prose_is_not_read_as_a_write(tmp_path: Path) -> None:
    assert _plant(tmp_path, 'MESSAGE = "could not delete from the queue"\n') == []


@pytest.mark.parametrize(
    "manifest",
    [
        {"db_io": {"db_tables": [{"name": "planted_rows"}]}},
        {
            "written_elsewhere": [
                {"name": "planted_rows", "reason": "local_sqlite", "files": [HANDLER]}
            ]
        },
        {
            "written_elsewhere": [
                {"name": "planted_rows", "reason": "other_repository", "owner": "x"}
            ]
        },
    ],
    ids=["declared", "local_sqlite", "other_repository"],
)
def test_a_planted_write_with_an_owner_or_reason_is_accepted(
    tmp_path: Path, manifest: dict[str, Any]
) -> None:
    assert _plant(tmp_path, INSERT, **manifest) == []


@pytest.mark.parametrize(
    ("row", "words"),
    [
        ({"reason": "local_sqlite", "files": []}, "does not name"),
        ({"reason": "other_repository"}, "with an owner"),
        ({"reason": "later"}, "reason must be"),
    ],
    ids=["another_file", "no_owner", "unknown_reason"],
)
def test_a_planted_wrong_list_row_is_refused(
    tmp_path: Path, row: dict[str, Any], words: str
) -> None:
    problems = _plant(
        tmp_path, INSERT, written_elsewhere=[{"name": "planted_rows", **row}]
    )
    assert any(words in problem for problem in problems)


def test_a_planted_row_for_an_unwritten_table_is_refused(tmp_path: Path) -> None:
    problems = _plant(
        tmp_path,
        "SQL = None\n",
        written_elsewhere=[
            {"name": "planted_rows", "reason": "other_repository", "owner": "x"}
        ],
    )
    assert problems == ["planted_rows: listed, but no Python SQL writes it; drop it"]
