# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check names every test it owes for a change (OMN-28559).

Each case is one change over a real git repository with a pushed branch.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect import (
    runtime_rsd_handover_check as runtime,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    ADJACENCY,
    FAILS,
    FIXTURE,
    PASSES,
    PYTEST,
    REPO_ROOT,
    _check,
    _checks,
    _contract,
    _git,
    _policy,
    _repo,
    _Store,
    _write,
)

pytestmark = pytest.mark.unit

READY = EnumHandoverVerdict.READY
NOT_READY = EnumHandoverVerdict.NOT_READY
CANNOT = EnumHandoverVerdict.CANNOT_CHECK

MAP = "scripts/ci/test_selection_adjacency.yaml"
DURATIONS = "config/test_file_durations.json"
NODE = "src/omnimarket/nodes/node_x"
HANDLER = f"{NODE}/handlers/h.py"
MODEL = f"{NODE}/models/m.py"
FOLDER = "tests/nodes/node_x"
UNIT = "tests/unit/nodes/node_x"
DOGFOOD = "tests/test_market_node_runtime_dogfood.py"
COORDINATE = "tests/test_omn18905_writers_carry_source_coordinates.py"
LOWEST = "tests/ci/test_onex_loads_on_lowest_allowed_omn25070.py"
EVIDENCE = "tests/ci/test_selection_stage_evidence.py"
VALUE_IS_NEW = 'def test_it():\n    assert open("value.txt").read() == "2\\n"\n'
NAMES_VALUE = 'NAMES = "value.txt"\n\n\ndef test_it():\n    assert True\n'


def _repo_map() -> dict[str, str]:
    """The repository's own map with a passing file for every path it names."""
    text = (REPO_ROOT / MAP).read_text(encoding="utf-8")
    return {
        MAP: text,
        "tests/test_no_cross_node_reach_in.py": PASSES,
        "tests/ci/test_repo_evidence_caller_workflow.py": PASSES,
        DOGFOOD: PASSES,
        EVIDENCE: PASSES,
        LOWEST: PASSES,
        COORDINATE: PASSES,
        DURATIONS: json.dumps({DOGFOOD: 597.06, EVIDENCE: 169.22, COORDINATE: 24.42}),
    }


def _build(
    tmp_path: Path,
    *,
    base_files: dict[str, str] | None = None,
    change_files: dict[str, str] | None = None,
    selected_test: str = PASSES,
) -> Path:
    return _repo(
        tmp_path,
        contract=_contract(),
        base_files=base_files,
        # The fixture's evidence test must fail at the merge base, as a change's proof does.
        change_files={"tests/test_value.py": VALUE_IS_NEW, **(change_files or {})},
        selected_test=selected_test,
    )


def _ran_files(
    root: Path, **update: object
) -> tuple[ModelRsdHandoverCheckResult, list[list[str]]]:
    """One check, and the test files each pytest part was given, in order."""
    given: list[list[str]] = []
    real = handler_module.ChangeRuns.tests

    def spy(
        self: object, parts: object, files: Sequence[str], required: Sequence[str] = ()
    ) -> object:
        given.append(list(files))
        return real(self, parts, files, required)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handler_module.ChangeRuns, "tests", spy)
        result = _check(root, **update)
    return result, given


def _owed(result: ModelRsdHandoverCheckResult) -> list[tuple[str, float | None]]:
    assert result.owed is not None, result
    return [(item.path, item.seconds) for item in result.owed]


def _owed_notes(result: ModelRsdHandoverCheckResult) -> list[str]:
    return [note for note in result.notes if note.startswith("owed: ")]


def _files(given: list[list[str]]) -> list[str]:
    return [file for files in given for file in files]


def test_handover_owed_contract_change_names_the_slow_inventory_test(
    tmp_path: Path,
) -> None:
    root = _build(
        tmp_path,
        base_files=_repo_map(),
        change_files={f"{NODE}/contract.yaml": "name: node_x\n"},
    )
    result, given = _ran_files(root)

    assert result.verdict is READY, result
    assert result.line == "RSD-HANDOVER READY owed=1", result
    assert _owed(result) == [(DOGFOOD, 597.06)]
    assert _owed_notes(result) == [f"owed: {DOGFOOD} (597.06 s) not run here"]
    assert COORDINATE in _files(given)
    assert DOGFOOD not in _files(given)


def test_handover_owed_handler_change_runs_the_coordinate_test(tmp_path: Path) -> None:
    root = _build(
        tmp_path, base_files=_repo_map(), change_files={HANDLER: "VALUE = 1\n"}
    )
    result, given = _ran_files(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert _owed(result) == []
    assert _owed_notes(result) == []
    assert COORDINATE in _files(given)
    assert LOWEST in _files(given), "the entry for every Python file still picks"


def test_handover_owed_policy_change_names_its_test(tmp_path: Path) -> None:
    policy = "src/omnimarket/nodes/node_test_selection_selector_compute/policy.yaml"
    root = _build(tmp_path, base_files=_repo_map(), change_files={policy: "a: 1\n"})
    result = _check(root)

    assert _owed(result) == [(EVIDENCE, 169.22)]
    assert result.line == "RSD-HANDOVER READY owed=1", result


@pytest.mark.parametrize(
    "folders", [(FOLDER, UNIT), (FOLDER,), (UNIT,), ()], ids=["both", "n", "u", "none"]
)
def test_handover_owed_edited_node_runs_its_quick_tests(
    tmp_path: Path, folders: tuple[str, ...]
) -> None:
    base = {
        f"{folder}/test_{index}_{len(folders)}.py": PASSES
        for index, folder in enumerate(folders)
    }
    root = _build(tmp_path, base_files=base, change_files={MODEL: "VALUE = 1\n"})
    result, given = _ran_files(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert set(base) <= set(_files(given))


def test_handover_owed_slow_node_test_of_either_folder_is_named(
    tmp_path: Path,
) -> None:
    slow, unit = f"{FOLDER}/test_slow.py", f"{UNIT}/test_slow_unit.py"
    base = {
        slow: PASSES,
        unit: PASSES,
        DURATIONS: json.dumps({slow: 631.2, unit: 61.0}),
    }
    root = _build(tmp_path, base_files=base, change_files={MODEL: "VALUE = 1\n"})
    result, given = _ran_files(root)

    assert _owed(result) == [(slow, 631.2), (unit, 61.0)]
    assert result.line == "RSD-HANDOVER READY owed=2", result
    assert not {slow, unit} & set(_files(given))


def test_handover_owed_quick_unit_test_red_by_a_new_argument_is_not_ready(
    tmp_path: Path,
) -> None:
    call = (
        "import runpy\nfrom pathlib import Path\n\n\ndef test_call():\n"
        '    path = Path("src") / "omnimarket" / "nodes" / "node_x" / "handlers" / "h.py"\n'
        '    assert runpy.run_path(str(path))["f"]() == 1\n'
    )
    test = f"{UNIT}/test_call.py"
    root = _build(
        tmp_path,
        base_files={HANDLER: "def f():\n    return 1\n", test: call},
        change_files={HANDLER: "def f(required):\n    return 1\n"},
    )
    result = _check(root)

    assert result.line == f"RSD-HANDOVER NOT-READY item={test}::test_call owed=0", (
        result
    )


def test_handover_owed_declared_folder_file_is_not_named_twice(tmp_path: Path) -> None:
    slow = f"{FOLDER}/test_slow.py"
    base = {slow: PASSES, DURATIONS: json.dumps({slow: 631.2})}
    root = _build(tmp_path, base_files=base, change_files={MODEL: "VALUE = 1\n"})
    result, given = _ran_files(root, policy=_policy(_checks(tests=[FOLDER])))

    assert _owed(result) == []
    assert _files(given).count(slow) == 1


def test_handover_owed_node_test_that_also_names_the_change_is_named_once(
    tmp_path: Path,
) -> None:
    test = f"{FOLDER}/test_naming.py"
    root = _build(
        tmp_path,
        base_files={test: NAMES_VALUE, DURATIONS: json.dumps({test: 50.0})},
        change_files={MODEL: "VALUE = 1\n"},
    )
    result, given = _ran_files(root, policy=_policy(direct_test_seconds=10))

    assert _owed(result) == [(test, 50.0)]
    assert test not in _files(given)


def test_handover_owed_node_file_is_given_to_pytest_once(tmp_path: Path) -> None:
    test = f"{FOLDER}/test_naming.py"
    root = _build(
        tmp_path,
        base_files={test: NAMES_VALUE},
        change_files={MODEL: "VALUE = 1\n"},
    )
    result, given = _ran_files(root)

    assert _owed(result) == []
    assert _files(given).count(test) == 1


def test_handover_owed_untimed_file_outside_the_budget_is_unrecorded(
    tmp_path: Path,
) -> None:
    test = f"{FOLDER}/test_untimed.py"
    root = _build(
        tmp_path, base_files={test: PASSES}, change_files={MODEL: "VALUE = 1\n"}
    )
    result = _check(root, policy=_policy(direct_test_seconds=5))

    assert _owed(result) == [(test, None)]
    assert _owed_notes(result) == [f"owed: {test} (unrecorded) not run here"]


def test_handover_owed_today_choice_keeps_its_place_and_its_red(
    tmp_path: Path,
) -> None:
    slow = "tests/deep/test_slow_named.py"
    cheap = [f"{FOLDER}/test_cheap_a.py", f"{FOLDER}/test_cheap_b.py"]
    base = {
        slow: NAMES_VALUE,
        **dict.fromkeys(cheap, PASSES),
        DURATIONS: json.dumps({slow: 50.0, **dict.fromkeys(cheap, 1.0)}),
    }
    red_base = 'NAMES = "value.txt"\n\n\ndef test_it():\n    assert open("value.txt").read() == "1\\n"\n'
    root = _build(
        tmp_path,
        base_files={**base, slow: red_base},
        change_files={MODEL: "VALUE = 1\n"},
    )
    result, _ = _ran_files(root, policy=_policy(direct_test_seconds=60))

    assert result.line == f"RSD-HANDOVER NOT-READY item={slow}::test_it owed=1", result
    assert _owed(result) == [(cheap[1], 1.0)]


def test_handover_owed_rejected_seconds_are_not_charged_and_order_is_kept(
    tmp_path: Path,
) -> None:
    today = [f"tests/zz/test_named_{n}.py" for n in "abcd"]
    rejected = "tests/zz/test_named_e.py"
    node = f"{FOLDER}/test_aaa_node.py"
    # Quickest first is b, c, d, a; the run order stays alphabetical. 100 s with imports.
    times = {
        **dict(zip(today, (23.0, 21.0, 22.0, 22.0), strict=True)),
        rejected: 27.0,
        node: 7.0,
    }
    base = {
        **dict.fromkeys([*today, rejected], NAMES_VALUE),
        node: PASSES,
        DURATIONS: json.dumps(times),
    }
    root = _build(tmp_path, base_files=base, change_files={MODEL: "VALUE = 1\n"})
    result, given = _ran_files(root, policy=_policy(direct_test_seconds=120))

    # One sorted list, whichever choice each file came from: no folder's files stand apart.
    assert [files for files in given if node in files] == [sorted([*today, node])]
    assert _owed(result) == [], "a file the naming budget rejected is not owed"
    assert rejected not in _files(given)


def test_handover_owed_owed_lines_stand_beside_not_ready_and_cannot_check(
    tmp_path: Path,
) -> None:
    slow = f"{FOLDER}/test_slow.py"
    base = {slow: PASSES, DURATIONS: json.dumps({slow: 631.2})}
    root = _build(
        tmp_path,
        base_files=base,
        change_files={MODEL: "VALUE = 1\n"},
        selected_test=FAILS,
    )
    red = _check(root)
    assert red.verdict is NOT_READY, red
    assert red.line.endswith(" owed=1"), red
    assert _owed_notes(red) == [f"owed: {slow} (631.2 s) not run here"]

    other = tmp_path / "second"
    other.mkdir()
    root = _build(other, base_files=base, change_files={MODEL: "VALUE = 1\n"})
    unknown = _check(root, policy=_policy(_checks(tests=["tests/absent.py"])))
    assert unknown.verdict is CANNOT, unknown
    assert unknown.line.startswith("RSD-HANDOVER CANNOT-CHECK why="), unknown
    assert unknown.line.endswith(" owed=1"), unknown
    assert _owed(unknown) == [(slow, 631.2)]


def test_handover_owed_two_starts_print_the_same_list(tmp_path: Path) -> None:
    slow = f"{FOLDER}/test_slow.py"
    base = {slow: PASSES, DURATIONS: json.dumps({slow: 631.2})}
    root = _build(tmp_path, base_files=base, change_files={MODEL: "VALUE = 1\n"})
    first, second = _check(root), _check(root)

    assert any(note.startswith("passed before") for note in second.notes), second
    assert _owed(first) == _owed(second) == [(slow, 631.2)]
    assert _owed_notes(first) == _owed_notes(second)
    assert first.line == second.line == "RSD-HANDOVER READY owed=1"


def test_handover_owed_a_pass_of_the_earlier_selection_is_not_taken_over(
    tmp_path: Path,
) -> None:
    root = _build(tmp_path, change_files={MODEL: "VALUE = 1\n"})
    _check(root)
    record = root / ".git" / "rsd-handover-passed.json"
    document = json.loads(record.read_text(encoding="utf-8"))
    version, rest = document["key"].split(" ", 1)
    document["key"] = f"selection-3 {rest}"
    record.write_text(json.dumps(document), encoding="utf-8")
    again = _check(root)

    assert version != "selection-3"
    assert not any(note.startswith("passed before") for note in again.notes), again


@pytest.mark.parametrize("fault", ["static", "sync"])
def test_handover_owed_not_selected_when_the_choice_was_never_made(
    tmp_path: Path, fault: str
) -> None:
    if fault == "static":
        # AC2 is delivered and no evidence item binds it.
        contract = FIXTURE.read_text(encoding="utf-8").replace("@PYTEST@", PYTEST)
        root = _repo(tmp_path, contract=contract)
    else:
        root = _build(tmp_path, change_files={"uv.lock": "version = 1\n"})
    result = _check(root)

    assert result.verdict is (NOT_READY if fault == "static" else CANNOT), result
    assert result.owed is None
    assert fault == "static" or "environment sync" in result.why, result
    assert result.line.endswith(" owed=not-selected"), result
    assert not _owed_notes(result)


def test_handover_owed_not_selected_on_the_command_line_that_reached_no_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    resolve = runtime.resolve_policy
    monkeypatch.setattr(
        runtime,
        "resolve_policy",
        lambda policy, _given: resolve(policy, _Store(broken=True)),
    )

    runtime.main(
        ["--ticket", "OMN-1", "--worktree", str(tmp_path), "--base", "origin/dev"]
    )

    assert capsys.readouterr().out.rstrip().endswith(" owed=not-selected")


def _map_check(
    tmp_path: Path, text: str, *, files: dict[str, str] | None = None
) -> tuple[ModelRsdHandoverCheckResult, list[str]]:
    base = {MAP: text, **(files or {})}
    root = _build(tmp_path, base_files=base)
    result, given = _ran_files(root)
    return result, _files(given)


def test_handover_owed_a_deleted_mapped_file_is_named_beside_a_valid_one(
    tmp_path: Path,
) -> None:
    root = _build(
        tmp_path,
        base_files={MAP: ADJACENCY, "tests/test_triggered.py": PASSES},
    )
    _git(root, "rm", "-q", "tests/test_triggered.py")
    _git(root, "commit", "-qm", "delete")
    _git(root, "push", "-q", "origin", "change")
    result, given = _ran_files(root)

    assert result.verdict is CANNOT, result
    assert "tests/test_triggered.py is not in the tree" in result.why, result
    assert "tests/gates/test_gate.py" in _files(given)


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("", MAP),
        ("{}\n", MAP),
        ("- a\n", MAP),
        ("always_selected_paths: [\n", MAP),
        ("always_selected_paths: tests/gates/\n", "always_selected_paths"),
        ("always_selected_paths: 3\n", "always_selected_paths"),
        ("path_triggered_selected_paths: tests\n", "path_triggered_selected_paths"),
    ],
    ids=["empty", "empty-mapping", "a-list", "not-yaml", "string", "number", "trigger"],
)
def test_handover_owed_a_map_that_cannot_be_used_is_named(
    tmp_path: Path, text: str, named: str
) -> None:
    result, _ = _map_check(tmp_path, text)

    assert result.verdict is CANNOT, result
    assert named in result.why, result


@pytest.mark.parametrize(
    "entry",
    [
        "{changed_globs: [value.txt], selected_paths: tests/test_triggered.py}",
        "{changed_globs: value.txt, selected_paths: [tests/test_triggered.py]}",
        "{selected_paths: [tests/test_triggered.py]}",
        "{changed_globs: [value.txt], selected_paths: [7]}",
        "7",
    ],
    ids=["paths-string", "globs-string", "no-globs", "path-number", "number"],
)
def test_handover_owed_a_broken_trigger_is_named_and_the_valid_one_picks(
    tmp_path: Path, entry: str
) -> None:
    text = (
        "path_triggered_selected_paths:\n"
        f"  - {entry}\n"
        "  - {changed_globs: [value.txt], selected_paths: [tests/gates/]}\n"
    )
    result, ran = _map_check(tmp_path, text)

    assert result.verdict is CANNOT, result
    assert "path_triggered_selected_paths" in result.why, result
    assert "tests/gates/test_gate.py" in ran


@pytest.mark.parametrize("path", ["../outside/test_x.py", "/etc"])
def test_handover_owed_a_mapped_path_outside_the_tree_is_named(
    tmp_path: Path, path: str
) -> None:
    _write(tmp_path, "outside/test_x.py", FAILS)
    text = f"always_selected_paths: ['{path}', tests/gates/]\n"
    result, ran = _map_check(tmp_path, text)

    assert result.verdict is CANNOT, result
    assert path in result.why, result
    assert "tests/gates/test_gate.py" in ran
    assert not any("outside" in file for file in ran)


def test_handover_owed_an_empty_mapped_folder_is_named_beside_a_full_one(
    tmp_path: Path,
) -> None:
    text = "always_selected_paths: [tests/empty/, tests/gates/]\n"
    result, ran = _map_check(tmp_path, text, files={"tests/empty/note.txt": "x\n"})

    assert result.verdict is CANNOT, result
    assert "tests/empty/ holds no test file" in result.why, result
    assert "tests/gates/test_gate.py" in ran


def test_handover_owed_a_trigger_that_does_not_apply_names_nothing(
    tmp_path: Path,
) -> None:
    text = (
        "path_triggered_selected_paths:\n"
        "  - {changed_globs: [nothing/*], selected_paths: [tests/absent.py]}\n"
    )
    result, _ = _map_check(tmp_path, text)

    assert result.line == "RSD-HANDOVER READY owed=0", result


def test_handover_owed_a_map_without_these_entries_is_as_today(tmp_path: Path) -> None:
    result, _ = _map_check(tmp_path, "schema_version: 1\nadjacency: {}\n")

    assert result.line == "RSD-HANDOVER READY owed=0", result


def test_handover_owed_a_repository_without_a_map_is_as_today(tmp_path: Path) -> None:
    root = _build(tmp_path)
    _git(root, "rm", "-q", MAP)
    _git(root, "commit", "-qm", "no map")
    _git(root, "push", "-q", "origin", "change")
    result = _check(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
