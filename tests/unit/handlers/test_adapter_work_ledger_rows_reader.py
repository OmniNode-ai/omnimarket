# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger rows reader adapter runs the reader module under the ledger interpreter and opens no file (OMN-20547)."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    READER_MODULE,
    SubprocessLedgerRowsReader,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

ENV = {
    "ONEX_LEDGER_BUS_APPEND_COMMAND": "/venv/bin/python -m omnimarket.work_ledger_bus.cli append --bus-lane dev",
}


class Runner:
    def __init__(self, code: int, out: str = "", err: str = "") -> None:
        self.argv: list[str] = []
        self.done = subprocess.CompletedProcess([], code, stdout=out, stderr=err)

    def __call__(self, argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        self.argv = argv
        return self.done


def test_the_reader_module_runs_under_the_first_word_of_the_append_command() -> None:
    run = Runner(0, "a | HOLD | x\n\nb | RELEASE | y\n")
    rows = SubprocessLedgerRowsReader(ENV, run=run).rows(
        reader="idle-fill-holds", window_hours=720, kinds=("HOLD", "RELEASE")
    )
    assert rows == ("a | HOLD | x", "b | RELEASE | y")
    assert run.argv == [
        "/venv/bin/python",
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
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = Runner(1, "a | HOLD | x\n", "READER reader=r status=stale\n")
    rows = SubprocessLedgerRowsReader(ENV, run=run).rows(reader="r", window_hours=1)
    assert rows == ("a | HOLD | x",)
    assert "status=stale" in capsys.readouterr().err


def test_an_exit_one_that_is_not_the_stale_reader_line_raises() -> None:
    # An interpreter that cannot import the module exits 1 too: that is no answer, never "no rows".
    run = Runner(1, "", "ModuleNotFoundError: No module named 'omnimarket'\n")
    with pytest.raises(LedgerReadError, match="exited 1: ModuleNotFoundError"):
        SubprocessLedgerRowsReader(ENV, run=run).rows(reader="r", window_hours=1)


@pytest.mark.parametrize("code", [3, 69, 2])
def test_not_moved_unreadable_and_other_exits_raise_never_an_empty_read(
    code: int,
) -> None:
    run = Runner(code, "", "READER reader=r status=not-moved\n")
    with pytest.raises(LedgerReadError, match=f"exited {code}"):
        SubprocessLedgerRowsReader(ENV, run=run).rows(reader="r", window_hours=1)


@pytest.mark.parametrize("command", ["", "   ", "'unbalanced"])
def test_an_unset_or_unsplittable_interpreter_raises(command: str) -> None:
    env = {"ONEX_LEDGER_BUS_APPEND_COMMAND": command}
    with pytest.raises(LedgerReadError, match="ONEX_LEDGER_BUS_APPEND_COMMAND"):
        SubprocessLedgerRowsReader(env, run=Runner(0)).rows(reader="r", window_hours=1)


def test_a_timeout_and_a_missing_binary_raise() -> None:
    def timed_out(argv: list[str], **_kw: Any) -> None:
        raise subprocess.TimeoutExpired(argv, 1)

    def missing(argv: list[str], **_kw: Any) -> None:
        raise FileNotFoundError(argv[0])

    with pytest.raises(LedgerReadError, match="timed out"):
        SubprocessLedgerRowsReader(ENV, timeout_seconds=1, run=timed_out).rows(
            reader="r", window_hours=1
        )
    with pytest.raises(LedgerReadError, match="could not run"):
        SubprocessLedgerRowsReader(ENV, run=missing).rows(reader="r", window_hours=1)


def _venv_python(home: Any) -> str:
    python = home / ".onex-dispatch-venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    return str(python)


def test_the_registry_root_dispatch_venv_is_the_interpreter_when_nothing_else_is_set(
    tmp_path: Any,
) -> None:
    python = _venv_python(tmp_path)
    run = Runner(0, "a | HOLD | x\n")
    rows = SubprocessLedgerRowsReader({"OMNI_HOME": str(tmp_path)}, run=run).rows(
        reader="pr-duplicate-guard-claims", window_hours=1
    )
    assert rows == ("a | HOLD | x",)
    assert run.argv[0] == python


def test_the_reader_python_override_beats_the_append_command_and_the_venv(
    tmp_path: Any,
) -> None:
    _venv_python(tmp_path)
    run = Runner(0)
    env = {
        "OMNI_HOME": str(tmp_path),
        "ONEX_LEDGER_READER_PYTHON": "/reader/python",
        **ENV,
    }
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == "/reader/python"


def test_the_append_command_beats_the_registry_root_venv(tmp_path: Any) -> None:
    _venv_python(tmp_path)
    run = Runner(0)
    env = {"OMNI_HOME": str(tmp_path), **ENV}
    SubprocessLedgerRowsReader(env, run=run).rows(reader="r", window_hours=1)
    assert run.argv[0] == "/venv/bin/python"


def test_no_source_set_raises_naming_all_three(tmp_path: Any) -> None:
    # OMNI_HOME names a tree whose venv python is absent: not executable, so not a source.
    env = {"OMNI_HOME": str(tmp_path)}
    with pytest.raises(LedgerReadError) as err:
        SubprocessLedgerRowsReader(env, run=Runner(0)).rows(reader="r", window_hours=1)
    for name in (
        "ONEX_LEDGER_READER_PYTHON",
        "ONEX_LEDGER_BUS_APPEND_COMMAND",
        ".onex-dispatch-venv/bin/python",
    ):
        assert name in str(err.value)


def test_open_claims_asks_the_query_node_for_its_open_claims_answer() -> None:
    out = (
        "open-claims since=2026-12-08T21:00:00Z claims=9 open=1 ledger-newest=2026-12-15T21:33:47Z now=2026-12-15T21:34:00Z\n"
        "OPEN-CLAIM lane=a claim=2026-12-15T20:00:00Z db:x ticket=OMN-1 pr=none plan=none newest-row=2026-12-15T21:00:00Z kind=CLAIM age=1h rows=1 host=none run=none leases=none liveness=unknown\n"
    )
    run = Runner(0, out)
    lines = SubprocessLedgerRowsReader(ENV, run=run).open_claims(
        reader="lab-fill-ports", window_hours=168
    )
    assert lines == tuple(out.splitlines())
    assert run.argv == [
        "/venv/bin/python",
        "-m",
        READER_MODULE,
        "--reader",
        "lab-fill-ports",
        "--query",
        "open-claims",
        "--window-hours",
        "168",
    ]


@pytest.mark.parametrize("code", [3, 69])
def test_an_open_claims_read_that_did_not_answer_raises_never_an_empty_set(
    code: int,
) -> None:
    run = Runner(code, "", "READER reader=r status=unreadable\n")
    with pytest.raises(LedgerReadError, match=f"exited {code}"):
        SubprocessLedgerRowsReader(ENV, run=run).open_claims(reader="r", window_hours=1)
