# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620: every pytest check in the ticket contract names tests that exist.

A check whose file, test name or -k word matches no test makes pytest select
nothing, and dod_verify fails the item on a tree where the behaviour is fine.
That happened to the AC8 item when OMN-27473 renamed
test_ac159_the_wait_never_passes_120_seconds_when_docker_hangs. These tests
read each test_passes check in contracts/OMN-26620.yaml and fail, naming the
item, when a file is missing, a ``file::test`` names no test in that file, or a
-k word matches no test in the files the check names.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_CONTRACT = _ROOT / "contracts" / "OMN-26620.yaml"
_K_OPERATORS = {"and", "or", "not", "(", ")"}


def _test_names(path: Path) -> set[str]:
    return set(
        re.findall(r"^\s*(?:async\s+)?def\s+(test_\w+)\(", path.read_text(), re.M)
    )


def _unresolved(item_id: str, command: str) -> list[str]:
    """What in one pytest command selects no test, as readable lines."""
    words = shlex.split(command)
    if "pytest" not in words:
        return []
    args = words[words.index("pytest") + 1 :]
    problems: list[str] = []
    files: list[Path] = []
    k_expr = ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-k":
            k_expr = args[i + 1]
            i += 2
            continue
        if not arg.startswith("-") and ".py" in arg:
            file_part, _, test_part = arg.partition("::")
            path = _ROOT / file_part
            if not path.is_file():
                problems.append(f"{item_id}: {file_part} does not exist")
            else:
                files.append(path)
                name = test_part.split("[", 1)[0].split("::")[-1]
                if name and name not in _test_names(path):
                    problems.append(f"{item_id}: no test {name} in {file_part}")
        i += 1
    if k_expr and files:
        names = set().union(*(_test_names(path) for path in files))
        tokens = re.findall(r"\(|\)|[^\s()]+", k_expr)
        for index, token in enumerate(tokens):
            negated = index > 0 and tokens[index - 1] == "not"
            if token in _K_OPERATORS or negated:
                continue
            if not any(token in name for name in names):
                problems.append(f"{item_id}: -k {token} matches no test")
    return problems


def _contract_checks() -> list[tuple[str, str]]:
    contract = yaml.safe_load(_CONTRACT.read_text())
    return [
        (str(item["id"]), str(check["check_value"]))
        for item in contract["dod_evidence"]
        for check in item["checks"]
        if check["check_type"] == "test_passes" and check.get("cwd", ".") == "."
    ]


def test_the_contract_has_pytest_checks_to_read() -> None:
    assert len(_contract_checks()) >= 20


def test_every_bound_test_exists() -> None:
    problems = [
        line
        for item, command in _contract_checks()
        for line in _unresolved(item, command)
    ]
    assert problems == [], "\n".join(problems)


def test_a_renamed_test_is_reported() -> None:
    """The AC8 selector before this fix, against today's tree."""
    file = "tests/unit/nodes/node_onex_setup_effect/test_stack_commands_omn26620_a24.py"
    by_name = f"uv run pytest {file}::test_ac159_the_wait_never_passes_120_seconds_when_docker_hangs -q"
    by_word = f"uv run pytest {file} -k 'test_ac159_120_seconds and not slow' -q"
    assert _unresolved("planted", by_name) == [
        f"planted: no test test_ac159_the_wait_never_passes_120_seconds_when_docker_hangs in {file}"
    ]
    assert _unresolved("planted", by_word) == [
        "planted: -k test_ac159_120_seconds matches no test"
    ]


def test_a_missing_file_is_reported() -> None:
    assert _unresolved("planted", "uv run pytest tests/unit/no_such_file.py -q") == [
        "planted: tests/unit/no_such_file.py does not exist"
    ]
