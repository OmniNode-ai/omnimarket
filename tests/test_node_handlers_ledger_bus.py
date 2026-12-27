# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab stack reaper reads and writes the work ledger only over the bus (OMN-26525).

Every test runs with the ledger path variable unset, in an empty directory with no ledger file, and with
every open of a ledger-named path refused. The rows loader node and the append node are doubled at
the process seam, so the production client code of both runs.
"""

from __future__ import annotations

import builtins
import io
import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_stack_reaper_effect import (
    runtime_lab_stack_reaper as cli,
)
from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.handler_lab_stack_reaper import (
    HandlerLabStackReaper,
)
from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.lab_stack_reaper_leases import (
    LeaseStore,
)
from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.lab_stack_support import (
    Completed,
)
from omnimarket.nodes.node_lab_stack_reaper_effect.models import (
    ModelLabStackReaperRequest,
    ModelLabStackReaperResult,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 10, 15, 12, tzinfo=UTC)
CLAIMED = "2026-10-15T10:00:00Z"
CLOSED = "2026-10-15T10:01:00Z"
PROJECT = "lab-omn1001-test"
ROWS = (
    f"{CLAIMED} | CLAIM | lane=worker | ticket=none | scratch evidence",
    f"{CLOSED} | TERMINAL | lane=worker | closes-CLAIM={CLAIMED} | scratch evidence",
)
NODE_DIR = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_lab_stack_reaper_effect"
)


class Bus:
    """The rows loader node and the append command, answered at ``subprocess.run``."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rows: Sequence[str] = ROWS,
        *,
        exit_code: int = 0,
    ) -> None:
        self.rows = list(rows)
        self.exit_code = exit_code
        self.reads: list[list[str]] = []
        self.appends: list[str] = []
        monkeypatch.setattr(subprocess, "run", self.run)
        monkeypatch.setenv("ONEX_WORK_LEDGER_COMMAND", "scratch-bus-append")

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "omnimarket.nodes.node_ledger_rows_loader_effect" in argv:
            self.reads.append(argv)
            out = "".join(f"{line}\n" for line in self.rows)
            return subprocess.CompletedProcess(argv, self.exit_code, out, "")
        if argv[0] == "scratch-bus-append":
            self.appends.append(str(kwargs["input"]))
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        raise AssertionError(f"unexpected subprocess: {argv}")


def _census_names() -> tuple[str, ...]:
    """The ledger file name and path variable the census counts, from its packaged overlay."""
    overlay = yaml.safe_load(
        (
            NODE_DIR.parent / "node_work_ledger_file_census_effect/overlay.example.yaml"
        ).read_text(encoding="utf-8")
    )
    found = (*overlay["names"], *overlay["path_variables"])
    assert len(found) >= 2, "the census overlay names no ledger file or variable"
    return found


class Docker:
    def __init__(self) -> None:
        self.projects = {PROJECT}
        self.downs = 0

    def run(self, argv: Sequence[str]) -> Completed:
        argv = list(argv)
        if argv[:3] == ["docker", "compose", "ls"]:
            listing = [{"Name": n, "ConfigFiles": ""} for n in self.projects]
            return Completed(0, json.dumps(listing), "")
        if argv[:2] == ["docker", "ps"]:
            return Completed(0, "test-runtime", "")
        if argv[:2] == ["docker", "compose"] and "config" in argv:
            return Completed(0, json.dumps({"networks": {}}), "")
        if argv[:2] == ["docker", "compose"] and argv[-1] == "down":
            self.downs += 1
            self.projects.discard(argv[3])
            return Completed(0, "", "")
        raise AssertionError(f"unexpected subprocess: {argv}")


@pytest.fixture(autouse=True)
def no_ledger_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger_name, *_, path_variable = _census_names()
    monkeypatch.delenv(path_variable, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ONEX_LEDGER_BUS_APPEND_COMMAND", raising=False)
    real_open = io.open

    def guarded(file: Any, *args: Any, **kwargs: Any) -> Any:
        assert ledger_name not in str(file), f"opened a ledger file: {file}"
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(io, "open", guarded)
    monkeypatch.setattr(builtins, "open", guarded)


def _pass(
    tmp_path: Path, docker: Docker, monkeypatch: pytest.MonkeyPatch
) -> ModelLabStackReaperResult:
    census = tmp_path / "census.yaml"
    census.write_text(
        "lanes:\n  dev:\n    compose_project: protected-dev\n", encoding="utf-8"
    )
    store = LeaseStore(tmp_path / "leases")
    store.directory.mkdir()
    store.add(PROJECT, "worker", CLAIMED, "one", ())
    return HandlerLabStackReaper(docker.run).handle(
        ModelLabStackReaperRequest(
            "reap",
            lease_dir=store.directory,
            census=census,
            now=NOW,
            execute=True,
            fence_wait_s=0,
        )
    )


def test_the_pass_reads_claims_and_appends_its_rows_over_the_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus, docker = Bus(monkeypatch), Docker()
    result = _pass(tmp_path, docker, monkeypatch)
    assert result.ok, result.line()
    assert docker.downs == 1
    control, read = bus.reads
    assert [control[i + 1] for i, a in enumerate(control) if a == "--kind"] == ["CLAIM"]
    assert [read[i + 1] for i, a in enumerate(read) if a == "--lane"] == ["worker"]
    assert read[read.index("--reader") + 1] == "lab-stack-reaper"
    since = datetime.fromisoformat(read[read.index("--since") + 1])
    assert abs(datetime.now(UTC) - since - timedelta(hours=336)) < timedelta(minutes=5)
    assert [read[i + 1] for i, a in enumerate(read) if a == "--kind"] == [
        "CLAIM",
        "TERMINAL",
    ]
    assert "--file-ledger" not in read
    assert [row.split(" | ")[1] for row in bus.appends] == ["STATUS"]
    assert not list(tmp_path.rglob("*LEDGER*"))


@pytest.mark.parametrize(
    ("exit_code", "rows"),
    [(69, ROWS), (1, ROWS), (0, ())],
    ids=["unreadable-or-stale", "loader-failed", "no-claim-row"],
)
def test_an_unproven_read_refuses_the_pass_before_any_removal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exit_code: int,
    rows: tuple[str, ...],
) -> None:
    bus = Bus(monkeypatch, rows, exit_code=exit_code)
    docker = Docker()
    result = _pass(tmp_path, docker, monkeypatch)
    assert result.decision == "refused", result.line()
    assert len(bus.reads) == 1
    assert docker.downs == 0
    assert [row.split(" | ")[1] for row in bus.appends] == ["FRICTION", "STATUS"]


def test_no_file_path_in_the_request_the_contract_or_the_handlers() -> None:
    assert "ledger" not in ModelLabStackReaperRequest.model_fields
    sources = [NODE_DIR / "contract.yaml", *sorted(NODE_DIR.glob("handlers/*.py"))]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for name in (
            *_census_names(),
            "request.ledger.",
            "request.ledger,",
            "window_sources",
            "LedgerWriterLock",
            "ledger writer mutex",
            "--append",
        ):
            assert name not in text, f"{path.name} still carries {name!r}"
    assert (
        yaml.safe_load((NODE_DIR / "contract.yaml").read_text())["name"]
        == NODE_DIR.name
    )


def test_no_file_path_is_required_by_the_command_line() -> None:
    assert cli.build_parser().parse_args(["reap"]).ledger is None


@pytest.mark.parametrize(
    "relative",
    [
        "node_operator_access_mode_effect/contract.yaml",
        "node_operator_access_mode_effect/handlers/handler_remote_setup_check.py",
        "node_silent_failure_alarm_effect/contract.yaml",
        "node_silent_failure_alarm_effect/handlers/handler_silent_failure_alarm.py",
        "node_silent_failure_alarm_effect/runtime_silent_failure_alarm.py",
    ],
)
def test_no_file_path_in_the_other_omnimarket_copies(relative: str) -> None:
    """The remote setup check and the silent alarm had already moved; this keeps them moved."""
    text = (NODE_DIR.parent / relative).read_text(encoding="utf-8")
    for name in _census_names():
        assert name not in text, f"{relative} carries {name!r}"
