# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger rows reader adapter runs the reader module under the ledger interpreter and opens no file (OMN-20547)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    READER_MODULE,
    SubprocessLedgerRowsReader,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

APPEND_TAIL = "-m omnimarket.work_ledger_bus.cli append --bus-lane dev"


def _executable(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def append_python(tmp_path: Path) -> str:
    return _executable(tmp_path / "append-venv" / "bin" / "python")


@pytest.fixture
def append_env(append_python: str) -> dict[str, str]:
    return {"ONEX_LEDGER_BUS_APPEND_COMMAND": f"{append_python} {APPEND_TAIL}"}


class Runner:
    def __init__(self, code: int, out: str = "", err: str = "") -> None:
        self.argv: list[str] = []
        self.done = subprocess.CompletedProcess([], code, stdout=out, stderr=err)

    def __call__(self, argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        self.argv = argv
        return self.done


def _venv_python(home: Path) -> str:
    return _executable(home / ".onex-dispatch-venv" / "bin" / "python")


def test_the_reader_module_runs_under_the_first_word_of_the_append_command(
    append_env: dict[str, str], append_python: str
) -> None:
    run = Runner(0, "a | HOLD | x\n\nb | RELEASE | y\n")
    rows = SubprocessLedgerRowsReader(append_env, run=run).rows(
        reader="idle-fill-holds", window_hours=720, kinds=("HOLD", "RELEASE")
    )
    assert rows == ("a | HOLD | x", "b | RELEASE | y")
    assert run.argv == [
        append_python,
        "-m",
        READER_MODULE,
        "--reader",
        "idle-fill-holds",
        "--query",
        "rows",
        "--window-hours",
        "720",
        "--kind",
        "HOLD",
        "--kind",
        "RELEASE",
    ]


def test_a_stale_answer_is_returned_and_its_reader_line_is_kept(
    append_env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    run = Runner(1, "a | HOLD | x\n", "READER reader=r status=stale\n")
    rows = SubprocessLedgerRowsReader(append_env, run=run).rows(
        reader="r", window_hours=1
    )
    assert rows == ("a | HOLD | x",)
    assert "status=stale" in capsys.readouterr().err


def test_an_exit_one_that_is_not_the_stale_reader_line_raises(
    append_env: dict[str, str],
) -> None:
    # An interpreter that cannot import the module exits 1 too: that is no answer, never "no rows".
    run = Runner(1, "", "ModuleNotFoundError: No module named 'omnimarket'\n")
    with pytest.raises(LedgerReadError, match="exited 1: ModuleNotFoundError"):
        SubprocessLedgerRowsReader(append_env, run=run).rows(reader="r", window_hours=1)


@pytest.mark.parametrize("code", [3, 69, 2])
def test_not_moved_unreadable_and_other_exits_raise_never_an_empty_read(
    append_env: dict[str, str], code: int
) -> None:
    run = Runner(code, "", "READER reader=r status=not-moved\n")
    with pytest.raises(LedgerReadError, match=f"exited {code}"):
        SubprocessLedgerRowsReader(append_env, run=run).rows(reader="r", window_hours=1)


@pytest.mark.parametrize("command", ["", "   ", "'unbalanced"])
def test_an_unset_or_unsplittable_interpreter_raises(command: str) -> None:
    env = {"ONEX_LEDGER_BUS_APPEND_COMMAND": command}
    with pytest.raises(LedgerReadError, match="ONEX_LEDGER_BUS_APPEND_COMMAND"):
        SubprocessLedgerRowsReader(env, run=Runner(0)).rows(reader="r", window_hours=1)


def test_a_timeout_and_a_missing_binary_raise(append_env: dict[str, str]) -> None:
    def timed_out(argv: list[str], **_kw: Any) -> None:
        raise subprocess.TimeoutExpired(argv, 1)

    def missing(argv: list[str], **_kw: Any) -> None:
        raise FileNotFoundError(argv[0])

    with pytest.raises(LedgerReadError, match="timed out"):
        SubprocessLedgerRowsReader(append_env, timeout_seconds=1, run=timed_out).rows(
            reader="r", window_hours=1
        )
    with pytest.raises(LedgerReadError, match="could not run"):
        SubprocessLedgerRowsReader(append_env, run=missing).rows(
            reader="r", window_hours=1
        )


def test_the_registry_root_dispatch_venv_is_the_interpreter_when_nothing_else_is_set(
    tmp_path: Path,
) -> None:
    python = _venv_python(tmp_path)
    run = Runner(0, "a | HOLD | x\n")
    rows = SubprocessLedgerRowsReader({"OMNI_HOME": str(tmp_path)}, run=run).rows(
        reader="pr-duplicate-guard-claims", window_hours=1
    )
    assert rows == ("a | HOLD | x",)
    assert run.argv[0] == python


def test_an_append_command_naming_another_machines_interpreter_falls_to_the_registry_root_venv(
    tmp_path: Path,
) -> None:
    # The remote-lane closeout merges the lab host's append command into a shell on another machine:
    # its interpreter path does not exist here, so the registry root's venv answers.
    python = _venv_python(tmp_path)
    run = Runner(0)
    env = {
        "OMNI_HOME": str(tmp_path),
        "ONEX_LEDGER_BUS_APPEND_COMMAND": f"/nonexistent/host/bin/python {APPEND_TAIL}",
    }
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == python


def test_a_non_executable_append_interpreter_is_skipped(tmp_path: Path) -> None:
    python = _venv_python(tmp_path)
    plain = tmp_path / "plain-file"
    plain.write_text("not a program\n")
    plain.chmod(0o644)
    run = Runner(0)
    env = {
        "OMNI_HOME": str(tmp_path),
        "ONEX_LEDGER_BUS_APPEND_COMMAND": f"{plain} {APPEND_TAIL}",
    }
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == python


def test_the_reader_python_override_beats_the_append_command_and_the_venv(
    tmp_path: Path, append_env: dict[str, str]
) -> None:
    _venv_python(tmp_path)
    override = _executable(tmp_path / "reader" / "python")
    run = Runner(0)
    env = {
        "OMNI_HOME": str(tmp_path),
        "ONEX_LEDGER_READER_PYTHON": override,
        **append_env,
    }
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == override


def test_a_missing_override_is_skipped_for_the_next_usable_candidate(
    tmp_path: Path, append_env: dict[str, str], append_python: str
) -> None:
    run = Runner(0)
    env = {"ONEX_LEDGER_READER_PYTHON": "/nonexistent/reader/python", **append_env}
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == append_python


def test_the_append_command_beats_the_registry_root_venv(
    tmp_path: Path, append_env: dict[str, str], append_python: str
) -> None:
    _venv_python(tmp_path)
    run = Runner(0)
    env = {"OMNI_HOME": str(tmp_path), **append_env}
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == append_python


def test_no_usable_candidate_raises_naming_all_three_and_why_each_was_skipped(
    tmp_path: Path,
) -> None:
    venv = tmp_path / ".onex-dispatch-venv" / "bin" / "python"
    venv.parent.mkdir(parents=True)
    venv.write_text("#!/bin/sh\n")
    venv.chmod(0o644)
    env = {
        "OMNI_HOME": str(tmp_path),
        "ONEX_LEDGER_READER_PYTHON": "/nonexistent/reader/python",
        "ONEX_LEDGER_BUS_APPEND_COMMAND": f"/nonexistent/host/python {APPEND_TAIL}",
    }
    with pytest.raises(LedgerReadError) as err:
        SubprocessLedgerRowsReader(env, run=Runner(0)).rows(reader="r", window_hours=1)
    text = str(err.value)
    for name in (
        "ONEX_LEDGER_READER_PYTHON /nonexistent/reader/python is not a file",
        "ONEX_LEDGER_BUS_APPEND_COMMAND /nonexistent/host/python is not a file",
        f".onex-dispatch-venv/bin/python {venv} is not executable",
    ):
        assert name in text


@pytest.fixture
def read_python(tmp_path: Path) -> str:
    return _executable(tmp_path / "read-venv" / "bin" / "python")


def test_read_command_takes_precedence_over_append_command(
    append_env: dict[str, str], read_python: str
) -> None:
    env = {"ONEX_LEDGER_BUS_READ_COMMAND": f"{read_python} -m x read", **append_env}
    run = Runner(0)
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == read_python


def test_read_command_is_used_when_append_command_is_unset(read_python: str) -> None:
    env = {"ONEX_LEDGER_BUS_READ_COMMAND": f"{read_python} -m x read"}
    run = Runner(0)
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == read_python


@pytest.mark.parametrize("command", ["/nonexistent/read/python -m x", "'unbalanced"])
def test_an_unusable_read_command_falls_to_the_append_command(
    command: str, append_env: dict[str, str], append_python: str
) -> None:
    env = {"ONEX_LEDGER_BUS_READ_COMMAND": command, **append_env}
    run = Runner(0)
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == append_python


def test_the_reader_python_override_beats_the_read_command(
    tmp_path: Path, read_python: str
) -> None:
    override = _executable(tmp_path / "reader" / "python")
    env = {
        "ONEX_LEDGER_READER_PYTHON": override,
        "ONEX_LEDGER_BUS_READ_COMMAND": f"{read_python} -m x read",
    }
    run = Runner(0)
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == override


@pytest.mark.parametrize(
    "variable", ["ONEX_LEDGER_BUS_READ_COMMAND", "ONEX_LEDGER_BUS_APPEND_COMMAND"]
)
def test_unparsable_command_raises_naming_the_offending_variable(variable: str) -> None:
    with pytest.raises(LedgerReadError, match=f"{variable} does not split"):
        SubprocessLedgerRowsReader({variable: "'unbalanced"}, run=Runner(0)).rows(
            reader="r", window_hours=1
        )


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"ONEX_LEDGER_BUS_READ_COMMAND": "", "ONEX_LEDGER_BUS_APPEND_COMMAND": ""},
        {"ONEX_LEDGER_BUS_READ_COMMAND": "   ", "ONEX_LEDGER_BUS_APPEND_COMMAND": "  "},
    ],
)
def test_missing_or_blank_read_and_append_commands_raise_naming_both(
    env: dict[str, str],
) -> None:
    with pytest.raises(
        LedgerReadError,
        match=r"ONEX_LEDGER_BUS_READ_COMMAND.*ONEX_LEDGER_BUS_APPEND_COMMAND",
    ):
        SubprocessLedgerRowsReader(env, run=Runner(0)).rows(reader="r", window_hours=1)
