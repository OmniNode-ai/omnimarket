# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host lane cap is held on the target host at start (OMN-22990).

One fill pass started five lanes on one host within 29 seconds: each launcher read the same three engines
against a cap of four, because its slot marks and lock are local to the launching host. The count now happens
where the engine starts, under a lock local to that host. The defaults and the named host row are exercised here too.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_lane_guard_unit_effect import runtime_lane_guard_host as host
from omnimarket.nodes.node_lane_guard_unit_effect.handlers import (
    handler_lane_guard_unit as handler_module,
)
from omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_lane_guard_unit import (
    HandlerLaneGuardUnit,
    main,
    read_host_lane_cap,
    running_lane_units,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models.model_lane_guard_unit import (
    EnumLaneGuardOperation,
    ModelLaneGuardUnitRequest,
)

PROGRAM = "python3 /x/runtime_lane_guard_host.py"


def _guard(pid: int, unit: str, kind: str = "lane") -> host.Proc:
    cmd = f"{PROGRAM} run --unit {unit} --lane l --runtime-s 60 --kind {kind}"
    return host.Proc(pid, 1, 1.0, 100, cmd)


def _running(count: int) -> list[host.Proc]:
    return [_guard(10 + i, f"onexlane-l-{i}") for i in range(count)]


class _Started:
    def __init__(self, rc: int = 0) -> None:
        self.pid, self.rc = 4242, rc

    def wait(self) -> int:
        return self.rc

    def send_signal(self, signum: int) -> None:
        raise AssertionError(signum)


def _handler(
    tmp_path: Path,
    table: list[host.Proc],
    cap: Callable[[str], int],
    spawned: list[list[str]] | None = None,
    rc: int = 0,
) -> HandlerLaneGuardUnit:
    def read_table() -> list[host.Proc]:
        seen = list(table)
        time.sleep(0.05)  # an unlocked count lets both starters read this same table
        return seen

    def spawn(argv: list[str], **_kwargs: Any) -> _Started:
        unit = argv[argv.index("--unit") + 1]
        table.append(_guard(1000 + len(table), unit))
        if spawned is not None:
            spawned.append(argv)
        return _Started(rc)

    return HandlerLaneGuardUnit(
        cap_reader=cap,
        read_table=read_table,
        spawn=spawn,
        lock_path=tmp_path / "admission.lock",
    )


def _start(run_id: str) -> ModelLaneGuardUnitRequest:
    return ModelLaneGuardUnitRequest(
        operation=EnumLaneGuardOperation.START,
        lane="new",
        run_id=run_id,
        command=("true",),
        host_name="h",
    )


@pytest.mark.unit
def test_two_starts_at_once_with_three_running_and_cap_four_admit_one(
    tmp_path: Path,
) -> None:
    table = _running(3)
    barrier = threading.Barrier(2)
    results = []

    def launch(run_id: str) -> None:
        handler = _handler(tmp_path, table, lambda _h: 4)
        barrier.wait()
        results.append(handler.handle(_start(run_id)))

    threads = [threading.Thread(target=launch, args=(r,)) for r in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(r.started_pid is not None for r in results) == [False, True]
    refused = next(r for r in results if r.started_pid is None)
    assert refused.refusal_code == "host_lane_cap"
    assert (len(refused.running_units), refused.lane_cap) == (4, 4)


@pytest.mark.unit
def test_replay_of_seventeen_running_against_a_cap_of_twelve(tmp_path: Path) -> None:
    over = _handler(tmp_path, _running(17), lambda _h: 12).handle(_start("a"))
    assert (over.refusal_code, over.started_pid) == ("host_lane_cap", None)
    under = _handler(tmp_path, _running(11), lambda _h: 12).handle(_start("a"))
    assert under.started_pid is not None


@pytest.mark.unit
def test_an_engine_that_outlived_its_guard_still_counts() -> None:
    engine = host.Proc(5, 1, 1.0, 10, "claude -p", tag="onexlane-done-1")
    assert running_lane_units([engine], 0) == {"onexlane-done-1"}


@pytest.mark.unit
def test_tests_units_waiting_starters_and_launch_scripts_do_not_count() -> None:
    flags = "run --unit onexlane-x-1 --lane x --runtime-s 60"
    table = [
        _guard(5, "onexlane-t-1", kind="tests"),
        host.Proc(6, 5, 1.0, 10, "pytest", tag="onexlane-t-1"),
        host.Proc(7, 1, 1.0, 10, f"python -m a.runtime_lane_guard_start {flags}"),
        host.Proc(8, 1, 1.0, 10, f"bash -c python3 -c G {flags}"),
    ]
    assert running_lane_units(table, 0) == frozenset()


@pytest.mark.unit
def test_the_guard_program_as_text_counts() -> None:
    cmd = (
        'python3 -c """doc\nmore""" run --unit onexlane-q-1 --lane q --runtime-s 9 '
        "--kind lane -- claude"
    )
    assert running_lane_units([host.Proc(5, 1, 1.0, 10, cmd)], 0) == {"onexlane-q-1"}


@pytest.mark.unit
def test_an_unread_cap_refuses(tmp_path: Path) -> None:
    def unread(_host: str) -> int:
        raise LookupError("store")

    result = _handler(tmp_path, [], unread).handle(_start("a"))
    assert result.refusal_code == "host_lane_cap_unread"
    assert result.started_pid is None


@pytest.mark.unit
def test_foreground_start_answers_no_host_at_cap_and_the_exit_code_below_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _running(4)
    spawned: list[list[str]] = []
    handler = _handler(tmp_path, table, lambda _h: 4, spawned, rc=7)
    words = ["--host-name", "h", "run", "--unit", "onexlane-new-1", "--lane", "new"]
    words += ["--runtime-s", "60", "--", "true"]

    assert main(words, handler) == 75
    assert spawned == []
    line = capsys.readouterr().err
    assert line.startswith("LANE-GUARD-REFUSED ")
    assert json.loads(line.split(" ", 1)[1])["code"] == "host_lane_cap"

    table.pop()
    assert main(words, handler) == 7
    assert spawned[0][2:] == words[2:]


@pytest.mark.unit
def test_the_cap_is_the_pool_reading_of_the_host_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def row(name: str, cap: int | None, target: str) -> SimpleNamespace:
        return SimpleNamespace(
            name=name, cap=cap, target=target, fallback_targets=(), hostnames=()
        )

    table = SimpleNamespace(
        hosts=(row("h1", 4, "u@h1.example"), row("h2", None, "u@box-2"))
    )
    monkeypatch.setattr(handler_module, "resolve_lab_hosts_table", lambda: table)
    monkeypatch.setattr(
        handler_module,
        "load_structured_overlay",
        lambda *_args: SimpleNamespace(cores_per_lane=4),
    )
    monkeypatch.setattr(handler_module.os, "cpu_count", lambda: 24)

    assert read_host_lane_cap("H1") == 4
    assert read_host_lane_cap("box-2") == 6
    with pytest.raises(ValueError, match="no lab host table row"):
        read_host_lane_cap("h3")


@pytest.mark.unit
def test_the_default_cap_reader_holds_the_host_row_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        handler_module,
        "resolve_lab_hosts_table",
        lambda: SimpleNamespace(
            hosts=(
                SimpleNamespace(
                    name="h",
                    cap=2,
                    target="u@h.example",
                    fallback_targets=(),
                    hostnames=(),
                ),
            )
        ),
    )
    handler = HandlerLaneGuardUnit(
        read_table=lambda: _running(2),
        spawn=lambda *_a, **_k: _Started(),
        lock_path=tmp_path / "admission.lock",
    )
    result = handler.handle(_start("a"))
    assert (result.refusal_code, result.lane_cap, result.started_pid) == (
        "host_lane_cap",
        2,
        None,
    )


@pytest.mark.unit
def test_the_default_table_reader_sees_a_real_tagged_engine(tmp_path: Path) -> None:
    unit = f"onexlane-capprobe-{os.getpid()}"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env={**os.environ, "ONEX_LANE_GUARD": unit},
        start_new_session=True,
    )
    try:
        handler = HandlerLaneGuardUnit(
            cap_reader=lambda _h: 1,
            spawn=lambda *_a, **_k: _Started(),
            lock_path=tmp_path / "admission.lock",
        )
        result = handler.handle(_start("a"))
        assert result.refusal_code == "host_lane_cap"
        assert unit in result.running_units
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.unit
def test_the_named_host_row_is_the_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handler_module, "local_host_short_name", lambda: "local-row")
    seen: list[str] = []

    def cap(host_name: str) -> int:
        seen.append(host_name)
        return 0

    handler = _handler(tmp_path, [], cap)
    handler.handle(_start("a"))
    handler.handle(_start("a").model_copy(update={"host_name": None}))
    words = ["run", "--unit", "onexlane-new-1", "--lane", "new", "--", "true"]
    assert main(["--host-name", "named-row", *words], handler) == 75
    assert main(words, handler) == 75
    assert seen == ["h", "local-row", "named-row", "local-row"]
