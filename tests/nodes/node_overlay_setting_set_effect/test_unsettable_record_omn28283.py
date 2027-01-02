# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings records product code reads and no settable_settings row declares (OMN-28283).

Both readers that ask the settings store first are watched: load_store_setting and load_structured_overlay. So is a
direct `store.read_current(name)` whose name resolves to a string; store plumbing passes a variable and is left out.
omnimarket and the installed omnibase_infra are both parsed, so an omnibase_infra reader with no row is refused when
omnimarket takes that version, not by omnibase_infra's own checks.

Exemplar followed: test_p0_checks_setting_omn28115.py (the contract rows are read through the same support).
"""

from __future__ import annotations

import ast
import os
import subprocess
from collections import defaultdict
from functools import cache
from pathlib import Path

import omnibase_infra
import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

import omnimarket
from tests.unit.nodes.node_overlay_setting_set.support import contract

pytestmark = pytest.mark.unit

PACKAGE = Path(omnimarket.__file__).parent
INFRA = Path(omnibase_infra.__file__).parent
# The packages the comparison over the real tree parses.
SCANNED = (PACKAGE, INFRA)
ADJACENCY = PACKAGE.parents[1] / "scripts" / "ci" / "test_selection_adjacency.yaml"
YAML_PATH = Path(__file__).parent / "unsettable_records.yaml"

READERS = frozenset({"load_store_setting", "load_structured_overlay"})
STORE_READ = "read_current"

# The fixed words of a `decides` line that needs no sentence: no row has been written; the record is read to reach the
# settings store itself (a store=None read is no finding at all); only a deploy may change the record.
DECIDES_WORDS = frozenset({"no-row-yet", "before-the-store", "protected"})

# The entry counts may fall and may not rise. A new reader gets a settable_settings row, never an entry.
MAX_RECORDS = 283
MAX_UNRESOLVED = 45


def _assignments(tree):
    """Every `name = value` of a module or function, a chained one once per name, and each argument default."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                yield target, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            yield node.target, node.value
        elif isinstance(node, ast.arguments):
            positional = [*node.posonlyargs, *node.args]
            pairs = [
                *zip(reversed(positional), reversed(node.defaults), strict=False),
                *zip(node.kwonlyargs, node.kw_defaults, strict=True),
            ]
            for arg, value in pairs:
                if value is not None:
                    yield ast.Name(id=arg.arg), value


def _imports(tree):
    return {
        a.asname or a.name: (n.module, a.name)
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module
        for a in n.names
    }


def _constant(name, tree, package, seen=frozenset()):
    """The string a name holds: set here, set from another name, or imported from a module of the package."""
    if (id(tree), name) in seen:
        return None
    seen |= {(id(tree), name)}
    for target, value in _assignments(tree):
        if isinstance(target, ast.Name) and target.id == name:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            if isinstance(value, ast.Name):
                return _constant(value.id, tree, package, seen)
    module, original = _imports(tree).get(name, (None, None))
    if module:
        for root in (package.parent, INFRA.parent):
            base = root / module.replace(".", "/")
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


def _keyword(call, name):
    return next((k.value for k in call.keywords if k.arg == name), None)


def _files_only(call):
    value = _keyword(call, "store")
    return isinstance(value, ast.Constant) and value.value is None


def _calls_of_readers(tree):
    """(name expression or None, the call) for each read that asks the store, whatever the reader is called here."""
    imports = _imports(tree)
    partials = {"partial", *(k for k, v in imports.items() if v[1] == "partial")}
    # Another name of a reader -> (files only, the record name is already bound into it).
    aliases = {k: (False, False) for k, v in imports.items() if v[1] in READERS}

    def reader(expr):
        if isinstance(expr, ast.Call):
            called = getattr(expr.func, "id", getattr(expr.func, "attr", None))
            if called not in partials or not expr.args:
                return None
            inner = reader(expr.args[0])
            if inner is None:
                return None
            bound = len(expr.args) > 1 or _keyword(expr, "overlay_id") is not None
            return inner[0] or _files_only(expr), inner[1] or bound
        if not isinstance(expr, ast.Name | ast.Attribute):
            return None
        text = ast.unparse(expr)
        if text in aliases:
            return aliases[text]
        last = expr.id if isinstance(expr, ast.Name) else expr.attr
        return (False, False) if last in READERS else None

    assignments = list(_assignments(tree))
    grew = True
    while grew:
        grew = False
        for target, value in assignments:
            state = reader(value)
            key = ast.unparse(target)
            if state is not None and key not in aliases and key not in READERS:
                aliases[key] = state
                grew = True

    used = {id(value) for _, value in assignments}
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    for call in calls:
        used.add(id(call.func))
        state = reader(call.func)
        if state is not None and not state[1] and not (state[0] or _files_only(call)):
            arg = call.args[0] if call.args else _keyword(call, "overlay_id")
            yield arg, call
    for call in calls:
        state = reader(call)
        if state is None or state[0]:
            continue
        if state[1]:
            arg = call.args[1] if len(call.args) > 1 else _keyword(call, "overlay_id")
            if arg is not None:
                yield arg, call
        elif id(call) not in used:
            yield None, call


@cache
def _classes(package):
    return tuple(
        node
        for file in sorted(package.rglob("*.py"))
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if isinstance(node, ast.ClassDef)
    )


def _class_strings(owner, attr, package):
    """The strings `attr` holds in the body of `owner` and of every class of the package deriving from it."""
    family, grew = {owner}, True
    while grew:
        more = {
            c.name
            for c in _classes(package)
            if c.name not in family
            and any(
                ast.unparse(b).split("[")[0].split(".")[-1] in family for b in c.bases
            )
        }
        family |= more
        grew = bool(more)
    return sorted(
        {
            value.value
            for c in _classes(package)
            if c.name in family
            for target, value in _assignments(ast.Module(body=c.body, type_ignores=[]))
            if isinstance(target, ast.Name)
            and target.id == attr
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        }
    )


def _record_name(expr, tree, file, package):
    if isinstance(expr, ast.Call) and ast.unparse(expr.func) == "str":
        expr = expr.args[0]
    if isinstance(expr, ast.Constant):
        return expr.value
    if isinstance(expr, ast.Name):
        return _constant(expr.id, tree, package)
    return _contract_value(expr, file, package)


def _store_reads(tree, file, package):
    """The record names a direct `x.read_current(name)` asks for, where the name resolves to a string."""
    owners = {
        id(node): c.name
        for c in ast.walk(tree)
        if isinstance(c, ast.ClassDef)
        for node in ast.walk(c)
    }
    for call in ast.walk(tree):
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == STORE_READ
        ):
            continue
        arg = call.args[0] if call.args else _keyword(call, "overlay_id")
        if (
            isinstance(arg, ast.Attribute)
            and isinstance(arg.value, ast.Name)
            and arg.value.id in {"cls", "self"}
            and id(call) in owners
        ):
            yield from _class_strings(owners[id(call)], arg.attr, package)
        elif arg is not None and (name := _record_name(arg, tree, file, package)):
            yield name


def read_records(package, *others):
    """Records by name and the unresolved reads; a file of `others` is named with its package in front."""
    # The class list is kept per folder path; a path can hold other files on a later read.
    _classes.cache_clear()
    found, unresolved = defaultdict(list), []
    for root in (package, *others):
        for file in sorted(root.rglob("*.py")):
            rel = file.relative_to(root)
            if "tests" in rel.parts:
                continue
            text = file.read_text(encoding="utf-8")
            if not any(r in text for r in (*READERS, STORE_READ)):
                continue
            where = str(rel) if root == package else f"{root.name}/{rel}"
            tree = ast.parse(text)
            for name in _store_reads(tree, file, root):
                found[name].append(where)
            for arg, call in _calls_of_readers(tree):
                name = None if arg is None else _record_name(arg, tree, file, root)
                if name:
                    found[name].append(where)
                else:
                    unresolved.append(
                        (where, ast.unparse(arg if arg is not None else call))
                    )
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


def problems(found, unresolved, rows, listed_records, listed_unresolved) -> list[str]:
    msgs = []
    listed_rec_names = {r["record"] for r in listed_records}
    listed_unres_pairs = {(u["read_by"], u["argument"]) for u in listed_unresolved}

    for record, files in found.items():
        if record not in rows and record not in listed_rec_names:
            msgs.append(
                f"Record '{record}' read in {', '.join(sorted(set(files)))} is not in settable_settings rows and not listed in unsettable_records.yaml"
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
            actual_paths = set(files)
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

    for rel, arg_expr in unresolved:
        if (rel, arg_expr) not in listed_unres_pairs:
            msgs.append(
                f"Unresolved call '{arg_expr}' in {rel} is not listed in unsettable_records.yaml"
            )

    for entry in listed_unresolved:
        pair = (entry["read_by"], entry["argument"])
        if pair not in set(unresolved):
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
    found, unresolved = read_records(*SCANNED)
    msgs = problems(found, unresolved, rows, listed_records, listed_unresolved)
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
    msgs = problems(found, unresolved, set(), [], [])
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
    msgs = problems(found, unresolved, set(), [], [])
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
    msgs = problems(found, unresolved, set(), [], [])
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

    msgs = problems(found, unresolved, rows, listed_records, [])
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
    return problems(found, unresolved, set(), [], [])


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


_DIRECT_READS = {
    "literal": 'async def f(store):\n    await store.read_current("planted_record")\n',
    "constant": 'NODE = "planted_record"\nasync def f(store):\n    await store.read_current(NODE)\n',
    "imported_constant": "from second.names import NODE\nasync def f(store):\n    await store.read_current(NODE)\n",
    "keyword": 'async def f(store):\n    await store.read_current(overlay_id="planted_record")\n',
    "class_attribute_of_subclass": (
        "class Base:\n    overlay_id: str\n    @classmethod\n    async def read(cls, store):\n"
        "        await store.read_current(cls.overlay_id)\n"
        'class Sub(Base):\n    overlay_id: ClassVar[str] = "planted_record"\n'
    ),
    "class_attribute_through_self": (
        'class A:\n    overlay_id = "planted_record"\n'
        "    async def f(self, store):\n        await store.read_current(self.overlay_id)\n"
    ),
    "class_attribute_of_generic_subclass": (
        "class Base:\n    async def f(self, store):\n        await store.read_current(self.overlay_id)\n"
        'class Sub(Base[str]):\n    overlay_id = "planted_record"\n'
    ),
    "class_attribute_of_dotted_subclass": (
        "class Base:\n    async def f(self, store):\n        await store.read_current(self.overlay_id)\n"
        'class Sub(module.Base):\n    overlay_id = "planted_record"\n'
    ),
    "class_attribute_beside_an_unrelated_class": (
        'class A:\n    overlay_id = "planted_record"\n'
        "    async def f(self, store):\n        await store.read_current(self.overlay_id)\n"
        'class Unrelated:\n    overlay_id = "not_read"\n'
    ),
    "class_attribute_unset_in_base": (
        "class Base:\n    overlay_id = None\n    async def f(self, store):\n"
        "        await store.read_current(self.overlay_id)\n"
        'class Sub(Base):\n    overlay_id = "planted_record"\n'
    ),
}


def _plant_second(tmp_path: Path, source: str) -> list[str]:
    first, second = tmp_path / "omnimarket", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (second / "names.py").write_text('NODE = "planted_record"\n', encoding="utf-8")
    (second / "planted.py").write_text(source, encoding="utf-8")
    found, unresolved = read_records(first, second)
    return problems(found, unresolved, set(), [], [])


@pytest.mark.parametrize("way", sorted(_DIRECT_READS))
def test_unsettable_record_planted_direct_read_in_a_second_package(
    tmp_path: Path, way: str
) -> None:
    msgs = _plant_second(tmp_path, _DIRECT_READS[way])
    _assert_one_finding(msgs)
    assert "second/planted.py" in msgs[0]


def test_unsettable_record_second_read_of_a_folder_sees_its_new_classes(
    tmp_path: Path,
) -> None:
    source = _DIRECT_READS["class_attribute_through_self"]
    planted = tmp_path / "planted.py"
    for record in ("first_record", "second_record"):
        planted.write_text(source.replace("planted_record", record), encoding="utf-8")
        found, _ = read_records(tmp_path)
        assert sorted(found) == [record]


@pytest.mark.parametrize(
    "source",
    [
        "async def f(store, overlay_id):\n    await store.read_current(overlay_id)\n",
        "async def f(store, request):\n    await store.read_current(request.overlay_id)\n",
        "class A:\n    async def f(self):\n        await self.store.read_current(self.overlay_id)\n",
        "async def f(self, store):\n    await store.read_current(self.overlay_id)\n",
    ],
    ids=["parameter", "attribute", "set_on_the_instance", "self_outside_a_class"],
)
def test_unsettable_record_planted_plumbing_read_is_no_finding(
    tmp_path: Path, source: str
) -> None:
    assert _plant_second(tmp_path, source) == []


def test_unsettable_record_reads_the_installed_omnibase_infra() -> None:
    found, _ = read_records(*SCANNED)
    assert (
        "omnibase_infra/handlers/handler_consume_bound.py"
        in found["runtime_consume_concurrency"]
    )


def test_unsettable_record_planted_constant_imported_from_omnibase_infra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A root of its own, as the installed package has: not a sibling of the planted package.
    infra = tmp_path / "installed" / "omnibase_infra"
    infra.mkdir(parents=True)
    (infra / "names.py").write_text('NODE = "planted_record"\n', encoding="utf-8")
    monkeypatch.setitem(globals(), "INFRA", infra)
    source = (
        "from omnibase_infra.names import NODE\n"
        "async def f(store):\n    await store.read_current(NODE)\n"
    )
    _assert_one_finding(_plant(tmp_path, source))


def test_unsettable_record_file_is_run_on_every_change() -> None:
    selection = yaml.safe_load(ADJACENCY.read_text(encoding="utf-8"))
    this_file = Path(__file__).relative_to(PACKAGE.parents[1]).as_posix()
    assert this_file in selection["always_selected_paths"]
