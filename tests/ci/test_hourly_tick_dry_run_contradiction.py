# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly tick never drops a dry-run flag beside a request that is not dry (OMN-28598).

Recorders count attempts at dispatch, bus publish, work record, file change, child process,
model start and network connect. A live run proves they see each kind before a zero counts.
"""

from __future__ import annotations

import importlib
import json
import os
import runpy
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.runtime.runtime_local import RuntimeLocal
from pydantic import ValidationError

from omnimarket.nodes.node_hourly_tick_effect.handlers import (
    handler_hourly_tick,
    ledger_tick_store,
)
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelNewComments,
)

pytestmark = pytest.mark.filterwarnings("ignore::RuntimeWarning")

MODULE = "omnimarket.nodes.node_hourly_tick_effect.runtime_hourly_tick_cli"
ROOT = Path(__file__).resolve().parents[2]
importlib.import_module(MODULE)
ENTRIES = ("console", "module")
WAYS = ("--request-json", "--input")
SPELLINGS = ("dry_run", "dryRun")
OPERATIONS = ("prepare", "record")
STATE = {
    "now": "2026-12-14T21:40:00Z",
    "prev": "2026-12-14T20:40:00Z",
    "sweep_since": "2026-12-14T20:40:00Z",
    "rows": 1,
    "terminal": 0,
    "lanes": "none",
    "ledger_total": 1,
    "tail": ["x"],
}

_ATTEMPTS: Counter[str] = Counter()
_ARMED: list[bool] = [False]
_HOOKED: list[bool] = [False]


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if not _ARMED[0]:
        return
    if event == "open":
        mode, flags = args[1], args[2]
        writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT
        if (isinstance(mode, str) and set(mode) & set("wax+")) or flags & writes:
            _ATTEMPTS["file"] += 1
    elif event in {"os.mkdir", "os.rename", "os.remove", "os.rmdir"}:
        _ATTEMPTS["file"] += 1
    elif event in {"subprocess.Popen", "os.posix_spawn", "os.fork"}:
        _ATTEMPTS["child"] += 1
    elif event in {"socket.connect", "socket.getaddrinfo"}:
        _ATTEMPTS["network"] += 1


@pytest.fixture
def attempts(monkeypatch: pytest.MonkeyPatch) -> Iterator[Counter[str]]:
    """Recorders, in place before the command builds anything."""
    if not _HOOKED[0]:
        sys.addaudithook(_audit)
        _HOOKED[0] = True

    def counting(kind: str, owner: object, name: str) -> None:
        real = getattr(owner, name)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            _ATTEMPTS[kind] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    def rows(_reader: str, _hours: int) -> tuple[str, ...]:
        _ATTEMPTS["record"] += 1
        return ("2026-12-14T20:40:57Z | CLAIM | lane=x | y",)

    def append(*_args: Any, **_kwargs: Any) -> tuple[bool, str]:
        _ATTEMPTS["record"] += 1
        return True, "row"

    def comments(_since: str, _root: Path) -> ModelNewComments:
        subprocess.run([sys.executable, "-c", ""], check=True)
        return ModelNewComments(total=1, unattributed=1, complete=True)

    # A module imported for the first time writes its cache file, which is not an attempt.
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setattr(handler_hourly_tick, "read_ledger_rows_via_node", rows)
    monkeypatch.setattr(handler_hourly_tick, "read_new_comments", comments)
    monkeypatch.setattr(ledger_tick_store, "append_row_via_bus", append)
    monkeypatch.setattr(os, "execvp", lambda *_a: _ATTEMPTS.update({"model": 1}))
    counting("dispatch", RuntimeLocal, "run")
    counting("bus", EventBusInmemory, "publish")
    _ATTEMPTS.clear()
    _ARMED[0] = True
    yield _ATTEMPTS
    _ARMED[0] = False


def run_entry(entry: str, argv: list[str], monkeypatch: pytest.MonkeyPatch) -> object:
    """Start the command as each declared entry point starts it."""
    monkeypatch.setattr(sys, "argv", ["onex-hourly-tick", *argv])
    if entry == "module":
        try:
            runpy.run_module(MODULE, run_name="__main__")
        except SystemExit as exc:
            if exc.code == 0:
                return 0
            raise
        return 0
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    module, function = scripts["onex-hourly-tick"].split(":")
    return getattr(importlib.import_module(module), function)()


def request_body(operation: str, fields: dict[str, object]) -> str:
    body: dict[str, object] = {"operation": operation, **fields}
    if operation == "record":
        body |= {"state": STATE, "sweep": {}}
    return json.dumps(body)


def way_argv(way: str, raw: str, tmp_path: Path) -> list[str]:
    if way == "--request-json":
        return [way, raw]
    path = tmp_path / "request.json"
    path.write_text(raw)
    return [way, str(path)]


def refused(
    entry: str,
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> str:
    monkeypatch.delenv("OMNI_HOME", raising=False)
    with pytest.raises(SystemExit) as stopped:
        run_entry(entry, argv, monkeypatch)
    assert stopped.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("entry", ENTRIES)
def test_dry_run_contradiction_is_refused_for_a_false_field(
    entry: str,
    way: str,
    spelling: str,
    operation: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    request: pytest.FixtureRequest,
) -> None:
    argv = way_argv(way, request_body(operation, {spelling: False}), tmp_path)
    attempts = request.getfixturevalue("attempts")
    error = refused(entry, ["--dry-run", *argv], monkeypatch, capsys)
    assert "--dry-run is true" in error
    assert f'"{spelling}": false' in error
    assert +attempts == Counter()


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("entry", ENTRIES)
def test_dry_run_contradiction_is_refused_for_a_field_left_out(
    entry: str,
    way: str,
    operation: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    request: pytest.FixtureRequest,
) -> None:
    argv = way_argv(way, request_body(operation, {}), tmp_path)
    attempts = request.getfixturevalue("attempts")
    error = refused(entry, ["--dry-run", *argv], monkeypatch, capsys)
    assert "--dry-run is true" in error
    assert "leaves out" in error
    assert "means false" in error
    assert +attempts == Counter()


def test_dry_run_contradiction_is_refused_before_dispatch_with_a_home_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    request: pytest.FixtureRequest,
) -> None:
    """A home is there to be used, so a refusal that comes late shows as an attempt."""
    attempts = request.getfixturevalue("attempts")
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    argv = ["--dry-run", "--request-json", request_body("prepare", {})]
    with pytest.raises(SystemExit) as stopped:
        run_entry("console", argv, monkeypatch)
    assert stopped.value.code == 2
    assert "--dry-run is true" in capsys.readouterr().err
    assert +attempts == Counter()


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize(
    ("flag", "fields"),
    [
        (["--dry-run"], {"dry_run": True}),
        (["--dry-run"], {"dryRun": True}),
        ([], {"dry_run": True}),
        ([], {"dryRun": False}),
    ],
)
def test_agreeing_flag_and_request_are_not_a_contradiction(
    way: str,
    flag: list[str],
    fields: dict[str, object],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    argv = way_argv(way, request_body("prepare", fields), tmp_path)
    monkeypatch.delenv("OMNI_HOME", raising=False)
    # Past the comparison, the next thing the command needs is the home folder.
    with pytest.raises(ValueError, match="set OMNI_HOME"):
        run_entry("console", [*flag, *argv], monkeypatch)


@pytest.mark.parametrize("first", [True, False])
def test_the_model_refuses_both_spellings_with_different_values(
    first: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = json.dumps({"dry_run": first, "dryRun": not first})
    monkeypatch.delenv("OMNI_HOME", raising=False)
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        run_entry("console", ["--dry-run", "--request-json", raw], monkeypatch)


@pytest.mark.parametrize("entry", ENTRIES)
def test_the_recorders_see_a_live_run(
    entry: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    attempts = request.getfixturevalue("attempts")
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    argv = ["--fire-id", "fire-1", "--then", "model"]
    assert run_entry(entry, argv, monkeypatch) == 0
    for kind in ("dispatch", "bus", "record", "file", "child", "model"):
        assert attempts[kind] > 0, kind
