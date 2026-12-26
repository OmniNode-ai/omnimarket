# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings records product code reads and no settable_settings row declares (OMN-28283).

Both readers that ask the settings store first are watched: load_store_setting and load_structured_overlay.

Exemplar followed: test_p0_checks_setting_omn28115.py (the contract rows are read through the same support).
"""

from __future__ import annotations

import ast
import os
import subprocess
from collections import defaultdict
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

import omnimarket
from omnimarket.nodes.node_undeclared_read_check_compute.handlers.store_reader_calls import (
    READERS,
    assignments_of,
    calls_of_readers,
    imports_of,
)
from tests.unit.nodes.node_overlay_setting_set.support import contract

pytestmark = pytest.mark.unit

PACKAGE = Path(omnimarket.__file__).parent
YAML_PATH = Path(__file__).parent / "unsettable_records.yaml"

# The fixed words of a `decides` line that needs no sentence: no row has been written; the record is read to reach the
# settings store itself (a store=None read is no finding at all); only a deploy may change the record.
DECIDES_WORDS = frozenset({"no-row-yet", "before-the-store", "protected"})

# The entry counts may fall and may not rise. A new reader gets a settable_settings row, never an entry.
MAX_RECORDS = 283
MAX_UNRESOLVED = 45


def _constant(name, tree, package, seen=frozenset()):
    """The string a name holds: set here, set from another name, or imported from a module of the package."""
    if (id(tree), name) in seen:
        return None
    seen |= {(id(tree), name)}
    for target, value in assignments_of(tree):
        if isinstance(target, ast.Name) and target.id == name:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            if isinstance(value, ast.Name):
                return _constant(value.id, tree, package, seen)
    module, original = imports_of(tree).get(name, (None, None))
    if module:
        base = package.parent / module.replace(".", "/")
        for path in (base.with_suffix(".py"), base / "__init__.py"):
            if path.is_file():
                other = ast.parse(path.read_text(encoding="utf-8"))
                return _constant(original, other, package, seen)
    return None


def _contract_value(expr, file, package):
    """`contract["overlay"]["overlay_id"]` or `rt.overlay.overlay_id`, read from the node's own contract.

    Resolved only when every place in that contract ending in the same keys holds one and the same string.
    """
    keys = []
    while isinstance(expr, ast.Subscript | ast.Attribute):
        if isinstance(expr, ast.Attribute):
            keys.insert(0, expr.attr)
        elif isinstance(expr.slice, ast.Constant):
            keys.insert(0, expr.slice.value)
        else:
            return None
        expr = expr.value
    parts = file.relative_to(package).parts
    if not keys or not isinstance(expr, ast.Name) or parts[0] != "nodes":
        return None
    path = package / "nodes" / parts[1] / "contract.yaml"
    if not path.is_file():
        return None
    values = set()

    def walk(node, trail):
        if isinstance(node, dict):
            for key, child in node.items():
                walk(child, [*trail, key])
        elif isinstance(node, list):
            for child in node:
                walk(child, trail)
        elif trail[-len(keys) :] == keys and isinstance(node, str):
            values.add(node)

    walk(yaml.safe_load(path.read_text(encoding="utf-8")), [])
    return values.pop() if len(values) == 1 else None


def read_records(package):
    found, unresolved = defaultdict(list), []
    for file in sorted(package.rglob("*.py")):
        if "tests" in file.relative_to(package).parts:
            continue
        text = file.read_text(encoding="utf-8")
        if not any(r in text for r in READERS):
            continue
        tree = ast.parse(text)
        for arg, _model, call in calls_of_readers(tree):
            value = arg
            if isinstance(value, ast.Call) and ast.unparse(value.func) == "str":
                value = value.args[0]
            if isinstance(value, ast.Constant):
                name = value.value
            elif isinstance(value, ast.Name):
                name = _constant(value.id, tree, package)
            else:
                name = _contract_value(value, file, package)
            if name:
                found[name].append(file)
            else:
                unresolved.append((file, ast.unparse(arg if arg is not None else call)))
    return found, unresolved


def growth_problems(data, base, max_records, max_unresolved) -> list[str]:
    """What makes the list longer or different than a shrinking list may be; `base` is the file at the merge base."""
    msgs = []
    answer = "a new reader gets a settable_settings row, not an entry in unsettable_records.yaml"
    for kind, limit in (("records", max_records), ("unresolved", max_unresolved)):
        if len(data[kind]) > limit:
            msgs.append(
                f"{len(data[kind])} {kind} are listed and at most {limit} may be: {answer}"
            )
    # A base list that watched fewer readers cannot name what this one holds; the counts alone judge it.
    if base is not None and base.get("readers") == data.get("readers"):
        old = {r["record"] for r in base["records"]}
        msgs += [
            f"Record '{r['record']}' is new in the list: {answer}"
            for r in data["records"]
            if r["record"] not in old
        ]
        old_pairs = {(u["read_by"], u["argument"]) for u in base["unresolved"]}
        msgs += [
            f"Unresolved call '{u['argument']}' in {u['read_by']} is new in the list: {answer}"
            for u in data["unresolved"]
            if (u["read_by"], u["argument"]) not in old_pairs
        ]
    for entry in [*data["records"], *data["unresolved"]]:
        decides = entry.get("decides") or ""
        if " " not in decides and decides not in DECIDES_WORDS:
            name = entry.get("record") or entry.get("argument")
            msgs.append(
                f"'{name}' has decides '{decides}': write a sentence or one of {sorted(DECIDES_WORDS)}"
            )
    return msgs


def _list_at_merge_base():
    """The list as the merge base holds it, or None where git cannot say (a shallow or exported tree)."""

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(YAML_PATH.parent), *args],
            capture_output=True,
            text=True,
            check=True,
            env=scrub_git_location_env(os.environ),
        ).stdout.strip()

    try:
        base = git("merge-base", "HEAD", "origin/dev")
        return yaml.safe_load(git("show", f"{base}:./{YAML_PATH.name}"))
    except (OSError, subprocess.CalledProcessError):
        return None


def problems(
    found, unresolved, rows, listed_records, listed_unresolved, package
) -> list[str]:
    msgs = []
    listed_rec_names = {r["record"] for r in listed_records}
    listed_unres_pairs = {(u["read_by"], u["argument"]) for u in listed_unresolved}

    for record, files in found.items():
        if record not in rows and record not in listed_rec_names:
            rel = [str(f.relative_to(package)) for f in files]
            msgs.append(
                f"Record '{record}' read in {', '.join(rel)} is not in settable_settings rows and not listed in unsettable_records.yaml"
            )

    for entry in listed_records:
        record = entry["record"]
        if record in rows:
            msgs.append(
                f"Listed record '{record}' (read in {entry['read_by']}) now has a settable_settings row and should be removed from unsettable_records.yaml"
            )

    for record, files in found.items():
        if record in listed_rec_names:
            entry = next(e for e in listed_records if e["record"] == record)
            listed_path = entry["read_by"]
            actual_paths = {str(f.relative_to(package)) for f in files}
            if listed_path not in actual_paths:
                msgs.append(
                    f"Listed record '{record}' has read_by '{listed_path}' but is read in {', '.join(sorted(actual_paths))}"
                )

    for entry in listed_records:
        record = entry["record"]
        if record not in found:
            msgs.append(
                f"Listed record '{record}' is no longer read (listed as read in {entry['read_by']}) and should be removed from unsettable_records.yaml"
            )

    for file, arg_expr in unresolved:
        rel = str(file.relative_to(package))
        if (rel, arg_expr) not in listed_unres_pairs:
            msgs.append(
                f"Unresolved call '{arg_expr}' in {rel} is not listed in unsettable_records.yaml"
            )

    for entry in listed_unresolved:
        pair = (entry["read_by"], entry["argument"])
        if pair not in {(str(f.relative_to(package)), a) for f, a in unresolved}:
            msgs.append(
                f"Listed unresolved entry '{entry['argument']}' in {entry['read_by']} is no longer present in product code"
            )

    return msgs


def _load_yaml():
    with open(YAML_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _get_rows():
    return {row["overlay_id"] for row in contract()["settable_settings"]}


def test_unsettable_record_problems_over_real_package_is_empty():
    data = _load_yaml()
    listed_records = data.get("records", [])
    listed_unresolved = data.get("unresolved", [])
    rows = _get_rows()
    found, unresolved = read_records(PACKAGE)
    msgs = problems(found, unresolved, rows, listed_records, listed_unresolved, PACKAGE)
    assert msgs == [], "\n".join(msgs)


def test_unsettable_record_list_only_shrinks():
    data = _load_yaml()
    assert data["readers"] == sorted(READERS)
    msgs = growth_problems(data, _list_at_merge_base(), MAX_RECORDS, MAX_UNRESOLVED)
    assert msgs == [], "\n".join(msgs)

    names = [r["record"] for r in data["records"]]
    pairs = [(u["read_by"], u["argument"]) for u in data["unresolved"]]
    assert len(set(names)) == len(names), "Duplicate record names in YAML"
    assert len(set(pairs)) == len(pairs), "Duplicate unresolved pairs in YAML"


def test_unsettable_record_planted_literal(tmp_path: Path) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "planted.py").write_text(
        'from x import load_store_setting\nload_store_setting("planted_record", object)\n',
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)
    msgs = problems(found, unresolved, set(), [], [], pkg)
    assert len(msgs) == 1
    assert "planted_record" in msgs[0]
    assert "planted.py" in msgs[0]


def test_unsettable_record_planted_imported_constant(tmp_path: Path) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "names.py").write_text('NAME = "planted_record"\n', encoding="utf-8")
    (pkg / "planted.py").write_text(
        "from x import load_store_setting\nfrom omnimarket.names import NAME\nload_store_setting(NAME, object)\n",
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)
    msgs = problems(found, unresolved, set(), [], [], pkg)
    assert len(msgs) == 1
    assert "planted_record" in msgs[0]
    assert "planted.py" in msgs[0]


def test_unsettable_record_planted_unresolved_call(tmp_path: Path) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "planted.py").write_text(
        "from x import load_store_setting\nload_store_setting(cfg.overlay_id, object)\n",
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)
    msgs = problems(found, unresolved, set(), [], [], pkg)
    assert len(msgs) == 1
    assert "cfg.overlay_id" in msgs[0]
    assert "planted.py" in msgs[0]


def test_unsettable_record_handmade_listed_with_row_and_no_longer_read(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "omnimarket"
    pkg.mkdir(parents=True)
    (pkg / "reads_a.py").write_text(
        'from x import load_store_setting\nload_store_setting("record_a", object)\n',
        encoding="utf-8",
    )
    found, unresolved = read_records(pkg)

    listed_records = [
        {"record": "record_a", "read_by": "reads_a.py", "decides": "something"},
        {"record": "record_gone", "read_by": "reads_a.py", "decides": "something"},
    ]
    rows = {"record_a"}

    msgs = problems(found, unresolved, rows, listed_records, [], pkg)
    assert any("record_a" in m and "row" in m for m in msgs), (
        f"Expected row message for record_a, got: {msgs}"
    )
    assert any("record_gone" in m and "no longer" in m for m in msgs), (
        f"Expected gone message for record_gone, got: {msgs}"
    )


def _plant(tmp_path: Path, source: str, extra: dict[str, str] | None = None):
    pkg = tmp_path / "omnimarket"
    for rel, text in {"planted.py": source, **(extra or {})}.items():
        (pkg / rel).parent.mkdir(parents=True, exist_ok=True)
        (pkg / rel).write_text(text, encoding="utf-8")
    found, unresolved = read_records(pkg)
    return problems(found, unresolved, set(), [], [], pkg)


def _assert_one_finding(msgs: list[str]) -> None:
    assert len(msgs) == 1, msgs
    assert "planted_record" in msgs[0]
    assert "planted.py" in msgs[0]


@pytest.mark.parametrize(
    "source",
    [
        'from x import load_structured_overlay\nload_structured_overlay("planted_record", object)\n',
        'from x import load_structured_overlay\nload_structured_overlay(overlay_id="planted_record", model=object)\n',
    ],
    ids=["positional", "keyword"],
)
def test_unsettable_record_planted_structured_reader(
    tmp_path: Path, source: str
) -> None:
    _assert_one_finding(_plant(tmp_path, source))


def test_unsettable_record_planted_files_only_is_no_finding(tmp_path: Path) -> None:
    source = (
        "from functools import partial\n"
        "from x import load_structured_overlay\n"
        'load_structured_overlay("direct", object, store=None)\n'
        'partial(load_structured_overlay, "bound", object, store=None)()\n'
        "read = partial(load_structured_overlay, store=None)\n"
        'read("through_partial", object)\n'
    )
    assert _plant(tmp_path, source) == []


_OTHER_WAYS = {
    "imported_as": 'from x import {reader} as other\nother("planted_record", object)\n',
    "through_module": 'import x.y as module\nmodule.{reader}("planted_record", object)\n',
    "through_dotted_module": 'import x.y\nx.y.{reader}("planted_record", object)\n',
    "partial_with_name": 'from functools import partial\nfrom x import {reader}\npartial({reader}, "planted_record", object)()\n',
    "partial_without_name": 'import functools\nfrom x import {reader}\nread = functools.partial({reader})\nread("planted_record", object)\n',
    "partial_called_at_once": 'from functools import partial as bind\nfrom x import {reader}\nbind({reader})("planted_record", object)\n',
    "second_name": 'from x import {reader}\nother = {reader}\nagain = other\nagain("planted_record", object)\n',
    "default_argument": 'from x import {reader}\ndef f(read={reader}):\n    read("planted_record", object)\n',
}


@pytest.mark.parametrize("reader", ["load_store_setting", "load_structured_overlay"])
@pytest.mark.parametrize("way", sorted(_OTHER_WAYS))
def test_unsettable_record_planted_other_way_of_calling(
    tmp_path: Path, reader: str, way: str
) -> None:
    _assert_one_finding(_plant(tmp_path, _OTHER_WAYS[way].format(reader=reader)))


def test_unsettable_record_planted_partial_handed_on_is_reported(
    tmp_path: Path,
) -> None:
    msgs = _plant(
        tmp_path,
        "from functools import partial\nfrom x import load_structured_overlay\n"
        "Planted(read=partial(load_structured_overlay, environ=env))\n",
    )
    assert len(msgs) == 1, msgs
    assert "partial(load_structured_overlay" in msgs[0]


def test_unsettable_record_planted_imported_constant_structured_reader(
    tmp_path: Path,
) -> None:
    source = (
        "from x import load_structured_overlay\nfrom omnimarket.names import ALIAS\n"
        "OVERLAY_ID = NODE = ALIAS\nload_structured_overlay(OVERLAY_ID, object)\n"
    )
    extra = {"names.py": 'NAME = "planted_record"\nALIAS = NAME\n'}
    _assert_one_finding(_plant(tmp_path, source, extra))


@pytest.mark.parametrize(
    "argument",
    [
        'contract["overlay"]["overlay_id"]',
        "rt.overlay.overlay_id",
        'str(contract["overlay"]["overlay_id"])',
    ],
)
def test_unsettable_record_planted_name_from_node_contract(
    tmp_path: Path, argument: str
) -> None:
    contract_text = "runtime:\n  overlay:\n    overlay_id: planted_record\n"
    source = f"from x import load_structured_overlay\nload_structured_overlay({argument}, object)\n"
    msgs = _plant(
        tmp_path,
        "",
        {
            "nodes/node_a/planted.py": source,
            "nodes/node_a/contract.yaml": contract_text,
        },
    )
    _assert_one_finding(msgs)


def test_unsettable_record_planted_two_names_in_contract_stay_unresolved(
    tmp_path: Path,
) -> None:
    contract_text = "a:\n  overlay_id: one\nb:\n  overlay_id: two\n"
    source = "from x import load_structured_overlay\nload_structured_overlay(spec.overlay_id, object)\n"
    msgs = _plant(
        tmp_path,
        "",
        {
            "nodes/node_a/planted.py": source,
            "nodes/node_a/contract.yaml": contract_text,
        },
    )
    assert len(msgs) == 1, msgs
    assert "Unresolved call 'spec.overlay_id'" in msgs[0]


def test_unsettable_record_planted_tests_folder_is_not_read(tmp_path: Path) -> None:
    source = 'from x import load_structured_overlay\nload_structured_overlay("planted_record", object)\n'
    assert _plant(tmp_path, "", {"nodes/node_a/tests/planted.py": source}) == []


def _listing(*names: str) -> dict:
    return {
        "readers": sorted(READERS),
        "records": [
            {"record": n, "read_by": "planted.py", "decides": "no-row-yet"}
            for n in names
        ],
        "unresolved": [],
    }


def test_unsettable_record_growth_new_entry_in_place_of_old_is_refused() -> None:
    msgs = growth_problems(_listing("a", "c"), _listing("a", "b"), 2, 0)
    assert len(msgs) == 1, msgs
    assert "'c'" in msgs[0]
    assert "row" in msgs[0]


def test_unsettable_record_growth_count_may_fall_and_not_rise() -> None:
    assert growth_problems(_listing("a"), _listing("a", "b"), 2, 0) == []
    for base in (None, _listing("a", "b", "c")):
        msgs = growth_problems(_listing("a", "b", "c"), base, 2, 0)
        assert len(msgs) == 1, msgs
        assert "row" in msgs[0]


def test_unsettable_record_growth_base_of_fewer_readers_compares_counts_only() -> None:
    base = _listing("a")
    del base["readers"]
    assert growth_problems(_listing("a", "b"), base, 2, 0) == []


def test_unsettable_record_growth_word_outside_the_closed_set_is_refused() -> None:
    data = _listing("a")
    data["records"][0]["decides"] = "later"
    msgs = growth_problems(data, None, 1, 0)
    assert len(msgs) == 1, msgs
    assert "later" in msgs[0]
