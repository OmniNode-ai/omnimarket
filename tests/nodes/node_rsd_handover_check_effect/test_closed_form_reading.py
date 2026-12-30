# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the hand-over check makes of a test command that sets one variable (OMN-28768)."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    PytestRun,
    pytest_run,
)
from tests.nodes.node_rsd_handover_check_effect.closed_form_support import (
    CLOSED_FORM,
    PREFIX,
    contract_test_commands,
    ordinary,
)

pytestmark = pytest.mark.unit

_PATH = "tests/unit/test_a.py"


def test_env_start_is_the_same_run_for_every_contract_command() -> None:
    commands = [c for c in contract_test_commands() if CLOSED_FORM.fullmatch(c)]
    assert len(commands) >= 1, "no contract command of the closed form was found"
    print(f"closed-form contract commands: {len(commands)}")

    wrong = []
    for command in commands:
        found = CLOSED_FORM.fullmatch(command)
        assert found is not None
        expected = PytestRun(None, found["words"].split(" ")[1:])
        given = ordinary(command)
        if given != command.removeprefix(PREFIX) or pytest_run(given) != expected:
            wrong.append(command)
    assert not wrong, (
        f"{len(wrong)} of {len(commands)} closed-form commands are not the command "
        f"without their beginning, first: {wrong[:3]}"
    )


@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        (f"uv run pytest {_PATH}", [_PATH]),
        (f"uv run --frozen pytest {_PATH} -q", [_PATH, "-q"]),
        (f"uv run python -m pytest {_PATH}", [_PATH]),
        (f"uv run --frozen python -m pytest {_PATH} -q", [_PATH, "-q"]),
        ("uv run pytest -q", ["-q"]),
        (
            f"uv run pytest {_PATH}::TestA::test_b -p no:cacheprovider",
            [f"{_PATH}::TestA::test_b", "-p", "no:cacheprovider"],
        ),
        (
            "uv run pytest tests/a_1,b=2@c+d-e.py --tb=short",
            ["tests/a_1,b=2@c+d-e.py", "--tb=short"],
        ),
    ],
)
def test_env_start_is_the_same_run_for_each_shape(
    command: str, arguments: list[str]
) -> None:
    assert ordinary(PREFIX + command) == command
    assert pytest_run(ordinary(PREFIX + command)) == PytestRun(None, arguments)


_RUN = f"uv run pytest {_PATH}"
_REFUSED = {
    "another-variable": f"env OTHER=1 {_RUN}",
    "another-uv-variable": f"env UV_FROZEN=1 {_RUN}",
    "second-variable-after": f"env PYTHONDONTWRITEBYTECODE=1 OTHER=1 {_RUN}",
    "second-variable-before": f"env OTHER=1 PYTHONDONTWRITEBYTECODE=1 {_RUN}",
    "second-variable-names-python": f"env PYTHONDONTWRITEBYTECODE=1 OTHER=/bin/python {_RUN}",
    "value-zero": f"env PYTHONDONTWRITEBYTECODE=0 {_RUN}",
    "value-two": f"env PYTHONDONTWRITEBYTECODE=2 {_RUN}",
    "value-longer": f"env PYTHONDONTWRITEBYTECODE=10 {_RUN}",
    "value-empty": f"env PYTHONDONTWRITEBYTECODE= {_RUN}",
    "unset-switch": f"env -u PYTHONPATH {_RUN}",
    "unset-the-variable": f"env -u PYTHONDONTWRITEBYTECODE {_RUN}",
    "unset-before": f"env -u PYTHONPATH PYTHONDONTWRITEBYTECODE=1 {_RUN}",
    "unset-after": f"env PYTHONDONTWRITEBYTECODE=1 -u PYTHONPATH {_RUN}",
    "quoted-path": f'{PREFIX}uv run pytest "{_PATH}"',
    "quoted-expression": f"{PREFIX}{_RUN} -k 'test_b'",
    "quoted-assignment": f'env "PYTHONDONTWRITEBYTECODE=1" {_RUN}',
    "glob-after-ignore": f"{PREFIX}{_RUN} --ignore tests/test_bad*.py",
    "question-mark": f"{PREFIX}uv run pytest tests/test_?.py",
    "brackets": f"{PREFIX}uv run pytest tests/test_[ab].py",
    "tilde": f"{PREFIX}uv run pytest ~/test_a.py",
    "braces": f"{PREFIX}uv run pytest tests/test_{{a,b}}.py",
    "comment": f"{PREFIX}{_RUN} # later",
    "line-break": f"{PREFIX}{_RUN}\n-q",
    "final-line-break": f"{PREFIX}{_RUN}\n",
    "dollar": f"{PREFIX}{_RUN} $EXTRA",
    "semicolon": f"{PREFIX}{_RUN};true",
    "and": f"{PREFIX}{_RUN} && true",
    "pipe": f"{PREFIX}{_RUN} | cat",
    "redirect": f"{PREFIX}{_RUN} > out.txt",
    "backslash": f"{PREFIX}{_RUN} a\\b",
    "percent": f"{PREFIX}{_RUN} -k a%b",
    "isolated": f"{PREFIX}uv run --isolated pytest {_PATH}",
    "frozen-and-isolated": f"{PREFIX}uv run --frozen --isolated pytest {_PATH}",
    "no-project": f"{PREFIX}uv run --no-project pytest {_PATH}",
    "with-package": f"{PREFIX}uv run --with requests pytest {_PATH}",
    "with-package-joined": f"{PREFIX}uv run --with=requests pytest {_PATH}",
    "python-flag": f"{PREFIX}uv run --python 3.12 pytest {_PATH}",
    "all-extras": f"{PREFIX}uv run --all-extras pytest {_PATH}",
    "locked": f"{PREFIX}uv run --locked pytest {_PATH}",
    "offline": f"{PREFIX}uv run --offline pytest {_PATH}",
    "no-sync": f"{PREFIX}uv run --no-sync pytest {_PATH}",
    "frozen-twice": f"{PREFIX}uv run --frozen --frozen pytest {_PATH}",
    "no-word": f"{PREFIX}uv run pytest",
    "no-word-frozen": f"{PREFIX}uv run --frozen pytest",
    "no-word-module": f"{PREFIX}uv run python -m pytest",
    "no-space-after-env": f"envPYTHONDONTWRITEBYTECODE=1 {_RUN}",
    "no-space-after-value": f"env PYTHONDONTWRITEBYTECODE=1{_RUN}",
    "two-spaces-in-front": f"env  PYTHONDONTWRITEBYTECODE=1 {_RUN}",
    "two-spaces-behind": f"{PREFIX}uv run pytest  {_PATH}",
    "tab": f"{PREFIX}uv run pytest\t{_PATH}",
    "final-space": f"{PREFIX}{_RUN} ",
    "no-uv-run": f"{PREFIX}pytest {_PATH}",
    "module-without-uv": f"{PREFIX}python -m pytest {_PATH}",
    "python3": f"{PREFIX}uv run python3 -m pytest {_PATH}",
    "python-dash-b": f"{PREFIX}uv run python -B -m pytest {_PATH}",
    "other-module": f"{PREFIX}uv run python -m unittest {_PATH}",
    "other-program": f"{PREFIX}uv run mypy {_PATH}",
    "dash-word-for-python": f"{PREFIX}uv run -x/python -m pytest {_PATH}",
    "flag-value-for-python": f"{PREFIX}uv run --foo=/python -m pytest {_PATH}",
}


@pytest.mark.parametrize("command", list(_REFUSED.values()), ids=list(_REFUSED))
def test_other_start_stays_unread(command: str) -> None:
    assert ordinary(command) == command, repr(command)
    assert pytest_run(ordinary(command)) is None, repr(command)


def test_todays_readings_unchanged_for_every_other_contract_command() -> None:
    others = [c for c in contract_test_commands() if not CLOSED_FORM.fullmatch(c)]
    assert len(others) >= 1
    print(f"other contract commands: {len(others)}")

    changed = [c for c in others if ordinary(c) != c]

    assert not changed, (
        f"{len(changed)} contract commands outside the closed form came back changed, "
        f"first: {changed[:3]}"
    )


# Commands today's reading takes or refuses whose every character has to come back.
_KEPT = {
    "folder-named-env": f"env/bin/python -m pytest {_PATH}",
    "folder-named-envs": f"envs/x/bin/python -m pytest {_PATH}",
    "program-named-environment": f"environment/python -m pytest {_PATH}",
    "dash-word-for-python": f"uv run -x/python -m pytest {_PATH}",
    "flag-value-for-python": f"uv run --foo=/python -m pytest {_PATH}",
    "two-spaces": f"uv run pytest  {_PATH}   -q",
    "quoted-words": f"uv run pytest \"{_PATH}\" -k 'a and  b'",
    "spaces-around": f"  uv run pytest {_PATH}  ",
    "own-launcher": f"uv run --no-project pytest {_PATH}",
    "beginning-later": f'uv run pytest -k "{PREFIX}" {_PATH}',
    "variable-without-env": f"PYTHONDONTWRITEBYTECODE=1 uv run pytest {_PATH}",
    "env-alone": "env",
    "nothing": "",
}


@pytest.mark.parametrize("command", list(_KEPT.values()), ids=list(_KEPT))
def test_todays_readings_unchanged_and_every_character_kept(command: str) -> None:
    assert ordinary(command) == command


# Today's answers for the launcher forms few or no contracts hold, so the digest
# above cannot show their loss: the words up to ``pytest`` of the command's own
# launcher, "" for the job interpreter, None for unread.
_TODAY: dict[str, str | None] = {
    "pytest": "",
    "python -m pytest": "",
    "python3 -B -m pytest": "",
    "uv run pytest": "",
    "uv run --frozen pytest": "",
    "uv run --offline pytest": "",
    "uv run --no-sync pytest": "",
    "uv run --locked pytest": "",
    "uv run --frozen python -m pytest": "",
    "uv run --no-project pytest": "uv run --no-project pytest",
    "uv run --isolated pytest": "uv run --isolated pytest",
    "uv run --all-extras pytest": "uv run --all-extras pytest",
    "uv run --with requests pytest": "uv run --with requests pytest",
    "uv run --with=requests pytest": "uv run --with=requests pytest",
    "uv run --with-requirements r.txt pytest": "uv run --with-requirements r.txt pytest",
    "uv run --python 3.12 pytest": "uv run --python 3.12 pytest",
    "uv run --extra dev pytest": "uv run --extra dev pytest",
    "uv run --group dev python -B -m pytest": "uv run --group dev python -B -m pytest",
    "uv run --quiet pytest": None,
    "uv run python -I -m pytest": None,
    "python pytest": None,
    "env/bin/python -m pytest": "",
    "envs/x/bin/python -m pytest": "",
    "uv run -x/python -m pytest": None,
    "uv run --foo=/python -m pytest": None,
}


@pytest.mark.parametrize(("start", "launcher"), list(_TODAY.items()))
def test_todays_readings_unchanged_for_each_launcher_form(
    start: str, launcher: str | None
) -> None:
    expected = (
        None
        if launcher is None
        else PytestRun(tuple(launcher.split()) or None, [_PATH, "-q"])
    )
    assert pytest_run(ordinary(f"{start} {_PATH} -q")) == expected
