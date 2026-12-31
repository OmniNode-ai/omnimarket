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
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import _check
from tests.nodes.node_rsd_handover_check_effect.test_handover_owed import (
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
