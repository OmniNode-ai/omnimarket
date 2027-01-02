# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check names tests only the repository's own selector picks."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    ModelRsdHandoverCheckResult,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _check,
    _checks,
    _policy,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_owed import (
    DURATIONS,
    PASSES,
    _build,
    _owed,
    _owed_notes,
)

pytestmark = pytest.mark.unit

SELECTOR = """import json
import sys
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    changed = Path(args[args.index("--changed-files-from") + 1]).read_text()
    print(json.dumps({"selected_paths": ["tests/selector_only/test_only.py"], "is_full_suite": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""


class _Runner:
    """A stand-in for BoundedCommands: a root and a run that answers as told."""

    def __init__(
        self, root: Path, answer: Callable[[Sequence[str]], tuple[int, str]]
    ) -> None:
        self.root = root
        self._answer = answer
        self.seen: list[Sequence[str]] = []

    def run(self, argv: Sequence[str], label: str) -> tuple[int, str]:
        self.seen.append(argv)
        return self._answer(argv)


def _json_answer(document: object) -> Callable[[Sequence[str]], tuple[int, str]]:
    def answer(argv: Sequence[str]) -> tuple[int, str]:
        return 0, json.dumps(document)

    return answer


def _touch(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PASSES, encoding="utf-8")


def test_selector_owed_unrun_selected_excludes_ran_and_named() -> None:
    assert handler_module.unrun_selected(
        ["tests/test_ran.py", "tests/test_named.py", "tests/test_free.py"],
        ["tests/test_ran.py"],
        ["tests/test_named.py"],
    ) == ("tests/test_free.py",)


def test_selector_owed_unrun_selected_deduplicates_and_sorts() -> None:
    assert handler_module.unrun_selected(
        ["tests/z.py", "tests/a.py", "tests/z.py", "tests/m.py"], [], []
    ) == ("tests/a.py", "tests/m.py", "tests/z.py")


def test_selector_owed_no_selector_file_gives_empty_and_no_uncompleted(
    tmp_path: Path,
) -> None:
    uncompleted: list[str] = []
    runner = _Runner(
        tmp_path,
        _json_answer({"selected_paths": ["tests/x.py"], "is_full_suite": False}),
    )
    assert (
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
        == set()
    )
    assert uncompleted == []
    assert runner.seen == []


def test_selector_owed_folder_and_file_are_expanded(tmp_path: Path) -> None:
    _touch(tmp_path, "tests/a/test_a.py")
    _touch(tmp_path, "tests/a/helper.py")
    _touch(tmp_path, "tests/test_file.py")
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []
    runner = _Runner(
        tmp_path,
        _json_answer(
            {
                "selected_paths": ["tests/a", "tests/test_file.py"],
                "is_full_suite": False,
            }
        ),
    )
    assert handler_module.selected_by_the_repository(
        runner, ["value.txt"], uncompleted
    ) == {
        "tests/a/test_a.py",
        "tests/test_file.py",
    }
    assert uncompleted == []


def test_selector_owed_full_suite_gives_tests(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []
    runner = _Runner(
        tmp_path, _json_answer({"selected_paths": [], "is_full_suite": True})
    )
    assert handler_module.selected_by_the_repository(
        runner, ["value.txt"], uncompleted
    ) == {"tests"}
    assert uncompleted == []


def test_selector_owed_warning_before_json_does_not_disturb(tmp_path: Path) -> None:
    _touch(tmp_path, "tests/test_file.py")
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []

    def answer(argv: Sequence[str]) -> tuple[int, str]:
        return 0, "warning: something happened\n" + json.dumps(
            {"selected_paths": ["tests/test_file.py"], "is_full_suite": False}
        )

    runner = _Runner(tmp_path, answer)
    assert handler_module.selected_by_the_repository(
        runner, ["value.txt"], uncompleted
    ) == {"tests/test_file.py"}
    assert uncompleted == []


def test_selector_owed_exit_code_one_gives_one_uncompleted(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []
    runner = _Runner(tmp_path, lambda _argv: (1, "boom"))
    assert (
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
        == set()
    )
    assert len(uncompleted) == 1
    assert uncompleted[0].startswith("the repository's test selector")


def test_selector_owed_exit_code_one_is_named_by_the_exit(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []
    runner = _Runner(tmp_path, lambda _argv: (1, "boom"))
    assert (
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
        == set()
    )
    assert uncompleted == ["the repository's test selector exited 1: boom"]


def test_selector_owed_no_json_line_gives_one_uncompleted(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []
    runner = _Runner(tmp_path, lambda _argv: (0, "no json here"))
    assert (
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
        == set()
    )
    assert len(uncompleted) == 1
    assert uncompleted[0].startswith("the repository's test selector")


def test_selector_owed_wrong_type_gives_one_uncompleted(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []
    runner = _Runner(
        tmp_path,
        _json_answer({"selected_paths": "tests/test_file.py", "is_full_suite": False}),
    )
    assert (
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
        == set()
    )
    assert len(uncompleted) == 1
    assert uncompleted[0].startswith("the repository's test selector")


def test_selector_owed_changed_paths_are_in_the_file_when_it_runs(
    tmp_path: Path,
) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    seen: list[str] = []

    def answer(argv: Sequence[str]) -> tuple[int, str]:
        changed_file = Path(argv[argv.index("--changed-files-from") + 1])
        seen.append(changed_file.read_text(encoding="utf-8"))
        return 0, json.dumps({"selected_paths": [], "is_full_suite": False})

    uncompleted: list[str] = []
    runner = _Runner(tmp_path, answer)
    assert (
        handler_module.selected_by_the_repository(
            runner, ["value.txt", "src/x.py"], uncompleted
        )
        == set()
    )
    assert seen == ["value.txt\nsrc/x.py\n"]
    assert uncompleted == []


def _selector_for(*paths: str) -> str:
    return (
        "import json\n\n\n"
        f"SELECTED = {list(paths)!r}\n\n\n"
        "def main() -> int:\n"
        '    print(json.dumps({"selected_paths": SELECTED, "is_full_suite": False}))\n'
        "    return 0\n\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    )


def _selector_base(*paths: str) -> dict[str, str]:
    return {
        "scripts/__init__.py": "",
        "scripts/ci/__init__.py": "",
        "scripts/ci/detect_test_paths.py": _selector_for(*paths),
        "tests/selector_only/test_only.py": PASSES,
    }


def test_selector_owed_declared_whole_file_under_tests_is_not_owed(
    tmp_path: Path,
) -> None:
    root = _build(
        tmp_path,
        base_files={
            **_selector_base(
                "tests/declared/test_declared.py", "tests/selector_only/test_only.py"
            ),
            "tests/declared/test_declared.py": PASSES,
        },
    )
    result = _check(
        root, policy=_policy(_checks(tests=["tests/declared/test_declared.py"]))
    )
    assert _owed(result) == [("tests/selector_only/test_only.py", None)], result


def test_selector_owed_declared_whole_file_under_tests_on_change_is_not_owed(
    tmp_path: Path,
) -> None:
    root = _build(
        tmp_path,
        base_files={
            **_selector_base(
                "tests/triggered/test_triggered.py", "tests/selector_only/test_only.py"
            ),
            "tests/triggered/test_triggered.py": PASSES,
        },
    )
    policy = _policy(
        _checks(
            tests_on_change=[
                {
                    "changed_globs": ["value.txt"],
                    "tests": ["tests/triggered/test_triggered.py"],
                }
            ]
        )
    )
    result = _check(root, policy=policy)
    assert _owed(result) == [("tests/selector_only/test_only.py", None)], result


def test_selector_owed_file_inside_declared_folder_is_not_owed(
    tmp_path: Path,
) -> None:
    root = _build(
        tmp_path,
        base_files={
            **_selector_base(
                "tests/declared_folder/test_inside.py",
                "tests/selector_only/test_only.py",
            ),
            "tests/declared_folder/test_inside.py": PASSES,
        },
    )
    result = _check(root, policy=_policy(_checks(tests=["tests/declared_folder"])))
    assert _owed(result) == [("tests/selector_only/test_only.py", None)], result


def test_selector_owed_changed_test_file_is_not_owed(tmp_path: Path) -> None:
    root = _build(
        tmp_path,
        base_files=_selector_base(
            "tests/changed/test_changed.py", "tests/selector_only/test_only.py"
        ),
        change_files={"tests/changed/test_changed.py": PASSES},
    )
    result = _check(root)
    assert _owed(result) == [("tests/selector_only/test_only.py", None)], result


def test_selector_owed_file_naming_changed_module_is_not_owed(
    tmp_path: Path,
) -> None:
    root = _build(
        tmp_path,
        base_files={
            **_selector_base(
                "tests/deep/test_naming.py", "tests/selector_only/test_only.py"
            ),
            "tests/deep/test_naming.py": 'NAMES = "value.txt"\n\n\ndef test_it():\n    assert True\n',
        },
    )
    result = _check(root)
    assert _owed(result) == [("tests/selector_only/test_only.py", None)], result


def test_selector_owed_always_run_file_is_not_owed(tmp_path: Path) -> None:
    root = _build(
        tmp_path,
        base_files=_selector_base(
            "tests/gates/test_gate.py", "tests/selector_only/test_only.py"
        ),
    )
    result = _check(root)
    assert _owed(result) == [("tests/selector_only/test_only.py", None)], result


def test_selector_owed_single_declared_test_leaves_its_file_owed(
    tmp_path: Path,
) -> None:
    root = _build(
        tmp_path,
        base_files={
            **_selector_base("tests/x/test_x.py", "tests/selector_only/test_only.py"),
            "tests/x/test_x.py": "def test_one():\n    assert True\n\n\ndef test_two():\n    assert True\n",
        },
    )
    result = _check(
        root, policy=_policy(_checks(tests=["tests/x/test_x.py::test_one"]))
    )
    assert _owed(result) == [
        ("tests/selector_only/test_only.py", None),
        ("tests/x/test_x.py", None),
    ], result


def test_selector_owed_already_owed_file_appears_once(tmp_path: Path) -> None:
    root = _build(
        tmp_path,
        base_files={
            **_selector_base(
                "tests/deep/test_slow_named.py", "tests/selector_only/test_only.py"
            ),
            "tests/deep/test_slow_named.py": 'NAMES = "value.txt"\n\n\ndef test_it():\n    assert True\n',
        },
    )
    result = _check(root, policy=_policy(direct_test_seconds=5))
    owed = _owed(result)
    assert owed.count(("tests/deep/test_slow_named.py", None)) == 1, result
    assert owed.count(("tests/selector_only/test_only.py", None)) == 1, result
    notes = _owed_notes(result)
    assert sum(1 for note in notes if "tests/deep/test_slow_named.py" in note) == 1, (
        result
    )
    assert (
        sum(1 for note in notes if "tests/selector_only/test_only.py" in note) == 1
    ), result


def test_selector_owed_mapped_heavy_file_appears_once(tmp_path: Path) -> None:
    root = _build(
        tmp_path,
        base_files={
            **_selector_base(
                "tests/gates/test_slow.py", "tests/selector_only/test_only.py"
            ),
            "tests/gates/test_slow.py": PASSES,
            DURATIONS: json.dumps({"tests/gates/test_slow.py": 90.0}),
        },
    )
    result = _check(root, policy=_policy(heavy_test_seconds=30))
    owed = _owed(result)
    assert owed.count(("tests/gates/test_slow.py", 90.0)) == 1, result
    assert owed.count(("tests/selector_only/test_only.py", None)) == 1, result
    notes = _owed_notes(result)
    assert sum(1 for note in notes if "tests/gates/test_slow.py" in note) == 1, result


def test_selector_owed_cannot_check_error_gives_one_uncompleted(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []

    def answer(_argv: Sequence[str]) -> tuple[int, str]:
        raise handler_module.CannotCheckError("selector exploded")

    runner = _Runner(tmp_path, answer)
    assert (
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
        == set()
    )
    assert len(uncompleted) == 1
    assert "selector exploded" in uncompleted[0]


def test_selector_owed_broken_json_line_gives_one_uncompleted(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []
    runner = _Runner(tmp_path, lambda _argv: (0, '{"selected_paths": '))
    assert (
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
        == set()
    )
    assert len(uncompleted) == 1
    assert "no JSON" in uncompleted[0]


def test_selector_owed_time_limit_error_propagates(tmp_path: Path) -> None:
    (tmp_path / "scripts/ci").mkdir(parents=True)
    (tmp_path / "scripts/ci/detect_test_paths.py").write_text("", encoding="utf-8")
    uncompleted: list[str] = []

    def answer(_argv: Sequence[str]) -> tuple[int, str]:
        raise handler_module.TimeLimitError("too slow")

    runner = _Runner(tmp_path, answer)
    with pytest.raises(handler_module.TimeLimitError):
        handler_module.selected_by_the_repository(runner, ["value.txt"], uncompleted)
    assert uncompleted == []


def test_selector_owed_check_names_selector_only_test(tmp_path: Path) -> None:
    root = _build(
        tmp_path,
        base_files={
            "scripts/__init__.py": "",
            "scripts/ci/__init__.py": "",
            "scripts/ci/detect_test_paths.py": SELECTOR,
            "tests/selector_only/test_only.py": PASSES,
        },
    )
    result: ModelRsdHandoverCheckResult = _check(root)
    assert _owed(result) == [("tests/selector_only/test_only.py", None)], result
    assert _owed_notes(result) == [
        "owed: tests/selector_only/test_only.py (unrecorded) not run here"
    ], result
    assert result.line.endswith("owed=1"), result
