# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Every application table a node contract declares has one owner in the ownership list.

omnibase_infra refuses a changed migration on a table that
scripts/application-relation-ownership.yaml does not name exactly once. The gap
used to show only there, after the migration was written. The contract holds
every value the entry needs, so the refusal here prints the lines to add.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "scripts/application-relation-ownership.yaml"
NODES = "src/omnimarket/nodes"
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _load(path: Path) -> dict[str, Any]:
    return yaml.load(path.read_text(encoding="utf-8"), _LOADER) or {}


def _contract_tables(root: Path) -> Iterator[tuple[Path, dict[str, Any]]]:
    for contract in sorted((root / NODES).glob("*/contract.yaml")):
        if "db_tables" not in contract.read_text(encoding="utf-8"):
            continue
        for table in (_load(contract).get("db_io") or {}).get("db_tables") or []:
            if table.get("database_ref") == "application":
                yield contract, table


def _entry(root: Path, contract: Path, table: dict[str, Any]) -> str:
    migration = contract.parent / "migrations" / str(table.get("migration"))
    return "\n".join(
        (
            f"    - name: {table['name']}",
            "      database_ref: application",
            f"      schema: {table.get('schema')}",
            f"      migration: {migration.relative_to(root)}",
            f"      access: {table.get('access')}",
            f"      role: {table.get('role')}",
        )
    )


def ownership_problems(root: Path, manifest: dict[str, Any] | None = None) -> list[str]:
    """One line per table without exactly one owner, a wrong schema or a missing file."""
    manifest = manifest or _load(root / MANIFEST)
    # A relation_evidence row owns a view; for a table it only adds evidence.
    views = [row for row in manifest["relation_evidence"] if row["kind"] != "table"]
    owners = [*manifest["db_io"]["db_tables"], *manifest["database_objects"], *views]
    named = Counter(row["name"] for row in owners)
    entries = {row["name"]: row for row in owners}
    problems: list[str] = []
    for contract, table in _contract_tables(root):
        name, node = table["name"], contract.parent.name
        if named[name] != 1:
            problems.append(
                f"{name}: declared by {node}, named {named[name]} times in {MANIFEST};"
                f" one entry under db_io.db_tables is needed:\n{_entry(root, contract, table)}"
            )
            continue
        entry = entries[name]
        if entry.get("schema") != table.get("schema"):
            problems.append(
                f"{name}: {node} declares schema {table.get('schema')},"
                f" {MANIFEST} says {entry.get('schema')}"
            )
        # A path outside src/ is a migration another repository holds.
        path = str(entry.get("migration", ""))
        if path.startswith("src/") and not (root / path).is_file():
            problems.append(f"{name}: {MANIFEST} names {path}, which is not a file")
    return problems


def test_every_contract_table_has_one_owner() -> None:
    problems = ownership_problems(ROOT)
    assert not problems, "\n".join(problems)


def test_a_planted_gap_in_the_real_list_is_the_only_finding() -> None:
    """One owned table of a real contract loses its entry: that table is named, and nothing else is."""
    manifest = _load(ROOT / MANIFEST)
    declared = {table["name"] for _, table in _contract_tables(ROOT)}
    rows = manifest["db_io"]["db_tables"]
    gone = next(row for row in rows if row["name"] in declared)
    manifest["db_io"]["db_tables"] = [row for row in rows if row is not gone]
    problems = ownership_problems(ROOT, manifest)
    assert problems
    assert {problem.split(":", 1)[0] for problem in problems} == {gone["name"]}


def _plant(root: Path, *, listed: list[dict[str, str]], migration: bool = True) -> None:
    node = root / NODES / "node_planted_effect"
    (node / "migrations").mkdir(parents=True)
    if migration:
        (node / "migrations/0001_planted.sql").write_text("SELECT 1;\n")
    table = {
        "name": "planted_rows",
        "database_ref": "application",
        "schema": "public",
        "migration": "0001_planted.sql",
        "access": "write",
        "role": "planted_table",
    }
    (node / "contract.yaml").write_text(
        yaml.safe_dump({"db_io": {"db_tables": [table]}})
    )
    (root / "scripts").mkdir()
    (root / MANIFEST).write_text(
        yaml.safe_dump(
            {
                "db_io": {"db_tables": listed},
                "database_objects": [],
                "relation_evidence": [],
            }
        )
    )


ENTRY = {
    "name": "planted_rows",
    "database_ref": "application",
    "schema": "public",
    "migration": f"{NODES}/node_planted_effect/migrations/0001_planted.sql",
    "access": "write",
    "role": "planted_table",
}


def test_a_planted_table_with_one_entry_is_accepted(tmp_path: Path) -> None:
    _plant(tmp_path, listed=[ENTRY])
    assert ownership_problems(tmp_path) == []


def test_the_refusal_of_a_planted_table_prints_the_entry_to_add(tmp_path: Path) -> None:
    _plant(tmp_path, listed=[])
    (problem,) = ownership_problems(tmp_path)
    assert "planted_rows" in problem
    assert "node_planted_effect" in problem
    printed = problem.split("is needed:\n", 1)[1]
    assert yaml.safe_load(printed) == [ENTRY]


@pytest.mark.parametrize(
    ("listed", "migration", "words"),
    [
        ([ENTRY, ENTRY], True, "named 2 times"),
        ([{**ENTRY, "schema": "omninode_internal"}], True, "declares schema public"),
        ([ENTRY], False, "not a file"),
    ],
    ids=["named_twice", "another_schema", "no_migration_file"],
)
def test_a_planted_wrong_entry_is_refused(
    tmp_path: Path, listed: list[dict[str, str]], migration: bool, words: str
) -> None:
    _plant(tmp_path, listed=listed, migration=migration)
    assert any(words in problem for problem in ownership_problems(tmp_path))
