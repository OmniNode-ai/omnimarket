# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The whole hand-over check around a test command that sets one variable (OMN-28768)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
)
from tests.nodes.node_rsd_handover_check_effect.closed_form_support import VARIABLE
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _SOURCE_AT_BASE,
    _SOURCE_AT_HEAD,
    FAILS,
    PYTEST,
    _check,
    _checks,
    _contract,
    _policy,
    _repo,
)

pytestmark = pytest.mark.unit

_ITEM = "dod-fixture-value"
_ORIGINAL = f"{PYTEST} tests/test_value.py -q"
_PROBE = "tests/probe/test_probe.py"
_ONLY_VARIABLE = "tests/probe/test_only_variable.py"
# A stand-in for uv: ``uv run [flags] pytest|python ...`` in this interpreter, with the
# environment it was started in, so no project is resolved and nothing is synced.
_UV = """#!/bin/sh
if [ "$1" = sync ]; then exit 0; fi
shift
while [ "${1#-}" != "$1" ]; do shift; done
program="$1"
shift
if [ "$program" = pytest ]; then exec @PYTHON@ -m pytest "$@"; fi
exec @PYTHON@ "$@"
"""


@pytest.fixture(autouse=True)
def _nothing_inherited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(VARIABLE, raising=False)
    uv = tmp_path / "fake-bin" / "uv"
    uv.parent.mkdir()
    uv.write_text(_UV.replace("@PYTHON@", sys.executable), encoding="utf-8")
    uv.chmod(0o755)
    monkeypatch.setenv("PATH", f"{uv.parent}{os.pathsep}{os.environ['PATH']}")


def _with_command(command: str) -> str:
    contract = _contract()
    changed = contract.replace(_ORIGINAL, command)
    assert changed != contract
    return changed


def _probe_test(log: Path) -> str:
    """Passes at the head only; writes which run it is and the variable it sees."""
    return f"""import os
import sys

from behaviour import VALUE


def test_probe():
    names = [a.rpartition("/")[2] for a in sys.argv if a.startswith("--junitxml=")]
    run = names[0].partition("-")[0] if names else "evidence"
    with open({str(log)!r}, "a") as out:
        out.write(run + " " + os.environ.get({VARIABLE!r}, "unset") + "\\n")
    assert VALUE == 2
"""


def _probe_runs(tmp_path: Path, command: str) -> tuple[Any, dict[str, set[str]]]:
    """The check of one evidence command over the probe: its result and what each run saw."""
    log = tmp_path / "seen.txt"
    root = _repo(
        tmp_path,
        contract=_with_command(command),
        base_files={**_SOURCE_AT_BASE, _PROBE: _probe_test(log)},
        change_files=_SOURCE_AT_HEAD,
    )
    result = _check(root)
    seen: dict[str, set[str]] = {}
    for line in log.read_text(encoding="utf-8").splitlines() if log.is_file() else []:
        run, value = line.split(" ")
        seen.setdefault(run, set()).add(value)
    return result, seen


@pytest.mark.parametrize("start", ["pytest", "--frozen python -m pytest"])
def test_env_start_is_the_same_run_end_to_end(tmp_path: Path, start: str) -> None:
    command = f"env {VARIABLE}=1 uv run {start} {_PROBE} -q"

    result, seen = _probe_runs(tmp_path, command)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert any("base control controlled" in note for note in result.notes), result
    assert seen.get("evidence") == {"1"}, seen
    assert seen.get("control") == {"1"}, seen


def test_env_start_is_the_same_run_unprefixed_head_gets_the_variable(
    tmp_path: Path,
) -> None:
    _, seen = _probe_runs(tmp_path, f"{PYTEST} {_PROBE} -q")

    assert seen.get("evidence") == {"1"}, f"the run at the head saw: {seen}"


def test_env_start_is_the_same_run_unprefixed_control_gets_the_variable(
    tmp_path: Path,
) -> None:
    _, seen = _probe_runs(tmp_path, f"{PYTEST} {_PROBE} -q")

    assert seen.get("control") == {"1"}, f"the run at the merge base saw: {seen}"


def test_env_start_is_the_same_run_other_callers_get_no_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    real = BoundedCommands.run

    def spy(
        self: BoundedCommands,
        argv: Sequence[str],
        label: str,
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[int, str]:
        calls.append((label, dict(env or {})))
        return real(self, argv, label, cwd=cwd, env=env)

    monkeypatch.setattr(BoundedCommands, "run", spy)
    log = tmp_path / "seen.txt"
    root = _repo(
        tmp_path,
        contract=_with_command(f"{PYTEST} {_PROBE} -q"),
        selected_test=FAILS,
        # A lock file so that the environment is synced, a package so that the
        # base control's import is probed.
        base_files={
            **_SOURCE_AT_BASE,
            _PROBE: _probe_test(log),
            "uv.lock": "",
            "src/probepkg/__init__.py": "",
        },
        change_files=_SOURCE_AT_HEAD,
    )
    checks = _checks(
        hooks=("no-such-hook",),
        commands={"red-everywhere": ["{python}", "-c", "raise SystemExit(1)"]},
    )

    _check(root, policy=_policy(checks))

    others = [
        (label, env)
        for label, env in calls
        if not label.startswith("evidence ") and label != "base control"
    ]
    labels = [label for label, _ in others]
    # The sync, the repository command twice (head and its rerun on the base), a hook,
    # the repository's tests and the import probe were all really started. Git is run
    # by the handler's own method, which takes no environment at all.
    assert labels.count("red-everywhere") == 2, labels
    for wanted in (
        "environment sync",
        "hook no-such-hook",
        "tests",
        "base control import probe",
    ):
        assert wanted in labels, labels
    assert [label for label, env in others if VARIABLE in env] == []
    assert VARIABLE not in os.environ, "the check set the variable for its own process"


def test_env_start_is_the_same_run_old_pass_record_is_not_taken_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test that only the variable turns green on the base earns no stored credit."""
    command = f"{PYTEST} {_ONLY_VARIABLE} -q"
    only_variable = f"""import os

from behaviour import VALUE


def test_only_variable():
    assert VALUE == 2 or os.environ.get({VARIABLE!r}) == "1"
"""
    root = _repo(
        tmp_path,
        contract=_with_command(command),
        base_files={**_SOURCE_AT_BASE, _ONLY_VARIABLE: only_variable},
        change_files=_SOURCE_AT_HEAD,
    )
    keys: list[tuple[str, str]] = []
    real = handler_module._PassedParts.__init__

    def spy(self: Any, runner: Any, base: str, settings: str, notes: list[str]) -> None:
        keys.append((base, settings))
        real(self, runner, base, settings, notes)

    monkeypatch.setattr(handler_module._PassedParts, "__init__", spy)
    _check(root)
    base, settings = keys[-1]
    tree = _rev_parse(root, "HEAD^{tree}")
    record = root / ".git" / "rsd-handover-passed.json"
    entry = handler_module._PassedParts._entry(
        f"evidence {_ITEM} {command}", (_ITEM, command)
    )

    def stored(version: str) -> None:
        key = f"{version} {tree} {base} {settings}"
        record.write_text(json.dumps({"key": key, "passed": [entry]}), "utf-8")

    stored("selection-5")
    after_old = _check(root)

    assert after_old.verdict is EnumHandoverVerdict.NOT_READY, (
        f"the pass record from before the change was taken over: {after_old}"
    )
    assert "passes on the merge base" in after_old.tail
    # Positive control: the very same record under today's version is taken over,
    # so the refusal above is the version's and not a record that never matched.
    stored(handler_module._SELECTION_VERSION)
    current = _check(root)
    assert any("passed before on this tree: 1" in n for n in current.notes), current


def _rev_parse(root: Path, name: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", name],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


@pytest.mark.parametrize(
    "start",
    [
        f"env OTHER=1 {PYTEST}",
        f"env {VARIABLE}=0 {PYTEST}",
        f"env {VARIABLE}=1 OTHER=1 {PYTEST}",
        f"env -u PYTHONPATH {PYTEST}",
        f"env {VARIABLE}=1 uv run --isolated pytest",
        "uv run -x/python -m pytest",
        "uv run --foo=/python -m pytest",
        f"env {VARIABLE}=1 uv run -x/python -m pytest",
        f"env {VARIABLE}=1 uv run --foo=/python -m pytest",
    ],
    ids=[
        "another-variable",
        "value-zero",
        "second-variable",
        "unset",
        "isolated",
        "dash-word-for-python",
        "flag-value-for-python",
        "prefixed-dash-word",
        "prefixed-flag-value",
    ],
)
def test_other_start_stays_unread_so_the_verdict_is_cannot_check(
    tmp_path: Path, start: str
) -> None:
    root = _repo(
        tmp_path,
        contract=_with_command(f"{start} tests/test_value.py -q"),
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )

    result = _check(root)

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert f"no control on the base for {_ITEM}: not one pytest run" in result.why


def test_other_start_stays_unread_and_a_red_head_stays_red(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_with_command(f"env OTHER=1 {PYTEST} tests/test_red.py -q"),
        base_files={**_SOURCE_AT_BASE, "tests/test_red.py": FAILS},
        change_files=_SOURCE_AT_HEAD,
    )

    result = _check(root)

    assert result.line == f"RSD-HANDOVER NOT-READY item={_ITEM} owed=0", result


def test_other_start_stays_unread_and_a_declared_impossible_control_stays(
    tmp_path: Path,
) -> None:
    contract = _with_command(f"env OTHER=1 {PYTEST} tests/test_value.py -q").replace(
        '    description: "the value test passes"\n',
        "    description: |\n      the value test passes\n"
        "      must-fail-control: impossible (pure-refactor): the behaviour is unchanged\n",
    )
    root = _repo(
        tmp_path,
        contract=contract,
        base_files=_SOURCE_AT_BASE,
        change_files=_SOURCE_AT_HEAD,
    )

    result = _check(root)

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert any("control impossible (pure-refactor)" in n for n in result.notes)
