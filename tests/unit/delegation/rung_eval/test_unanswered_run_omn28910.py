# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A night on which every call failed ends the CLI non-zero (OMN-28910)."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

from omnimarket.delegation.rung_eval.cases import load_cases
from omnimarket.delegation.rung_eval.models import (
    EnumRungEvalStatus,
    ModelRungEvalRow,
)
from omnimarket.delegation.rung_eval.rows_store import write_night
from omnimarket.delegation.rung_eval.rungs import load_rungs
from omnimarket.delegation.rung_eval.runner import PinnedDelegateTransport

pytestmark = pytest.mark.unit

NIGHT = date(2026, 10, 26)
ERROR = EnumRungEvalStatus.ERROR
FAILED = EnumRungEvalStatus.FAILED
PASSED = EnumRungEvalStatus.PASSED
UNRESOLVED = EnumRungEvalStatus.UNRESOLVED


class _RefusedDelegate:
    """The ``onex delegate`` call, refused by a loopback port nothing listens on."""

    def __init__(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.calls = 0

    def __call__(
        self, argv: Sequence[str], stdin: str, env: Mapping[str, str]
    ) -> tuple[int, str, str]:
        self.calls += 1
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            opener.open(f"http://127.0.0.1:{self.port}/", timeout=5)
        except OSError as exc:
            return 1, "", str(exc)
        raise AssertionError("the closed port accepted a connection")


def _refused_transport(delegate: _RefusedDelegate) -> PinnedDelegateTransport:
    rungs = load_rungs()
    names = [n for r in rungs for n in (r.backend_id_env, r.tenant_env) if n]
    return PinnedDelegateTransport(
        run=delegate,
        environ=dict.fromkeys(names, "fixture"),
        rung_backends={r.rung_id: f"backend-{r.rung_id}" for r in rungs},
    )


def _cli() -> ModuleType:
    path = Path(__file__).resolve().parents[4] / "scripts/ci"
    spec = importlib.util.spec_from_file_location(
        "rung_eval_cli_omn28910", path / "run_delegation_rung_eval.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check_missing(
    cli: ModuleType, monkeypatch: pytest.MonkeyPatch, directory: Path
) -> int:
    argv = ["x", "check-missing", "--dir", str(directory)]
    argv += ["--through", NIGHT.isoformat(), "--window-days", "1"]
    monkeypatch.setattr(sys, "argv", argv)
    return int(cli.main())


def test_run_with_every_call_refused_exits_non_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli = _cli()
    delegate = _RefusedDelegate()
    transport = _refused_transport(delegate)
    monkeypatch.setattr(cli, "PinnedDelegateTransport", lambda **_: transport)
    argv = ["x", "run", "--night", NIGHT.isoformat(), "--out-dir", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", argv)

    run_code = cli.main()

    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert delegate.calls == len(load_rungs()) * len(load_cases())
    assert {row["status"] for row in rows} == {"error"}
    assert all("refused" in row["detail"] for row in rows)
    assert run_code == 1

    # The installed unit ignores the run step's status, so the check fails too.
    assert _check_missing(cli, monkeypatch, tmp_path) == 1
    captured = capsys.readouterr()
    assert captured.out == "", "stdout lines are counted as missing cells"
    assert f"UNANSWERED {NIGHT.isoformat()}" in captured.err


@pytest.mark.parametrize(
    ("statuses", "exit_code"),
    [
        ((ERROR,), 1),
        ((ERROR, UNRESOLVED), 1),
        ((ERROR, PASSED), 0),
        ((ERROR, FAILED), 0),
    ],
)
def test_check_missing_fails_only_when_no_call_answered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    statuses: tuple[EnumRungEvalStatus, ...],
    exit_code: int,
) -> None:
    cells = [(rung, case) for rung in load_rungs() for case in load_cases()]
    rows = [
        ModelRungEvalRow(
            night=NIGHT,
            rung_id=rung.rung_id,
            task_class=case.task_class,
            case_id=case.case_id,
            # The last cell takes the last status, every other cell the first.
            status=statuses[-1] if index == len(cells) - 1 else statuses[0],
            score=0.0,
            passed=False,
            detail="fixture",
        )
        for index, (rung, case) in enumerate(cells)
    ]
    write_night(tmp_path, NIGHT, rows)
    # An unresolved cell is a gap of its own, which fails for that reason.
    expected = 1 if UNRESOLVED in statuses else exit_code

    assert _check_missing(_cli(), monkeypatch, tmp_path) == expected
