# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pr-open tick appends over the bus command named once and survives one failing pr-list (OMN-27947)."""

import asyncio
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest

from omnimarket.handlers import ledger_append_via_node as append_module
from omnimarket.nodes.node_lane_pr_open_effect import runtime_lane_pr_open_tick as tick
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import ModelLanePrOpenRequest
from omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick import (
    run_tick,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
BUS_COMMAND = "/py -m a.cli append --bus-lane dev --omnibase-path /root"
HOST_ENV = {
    "ONEX_LEDGER_HOST_NAME": "somehost",
    "ONEX_LEDGER_BUS_APPEND_COMMAND": BUS_COMMAND,
}
NO_BRANCH_ROW = (
    "2026-12-19T09:00:00Z | TERMINAL | lane=lane-a | pr-state=unknown | done"
)


def _main_with(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, run: Mock) -> int:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    monkeypatch.setattr(
        tick,
        "read_ledger_rows_via_node",
        lambda _reader, _hours, **_: (NO_BRANCH_ROW,),
    )
    monkeypatch.setattr(append_module.subprocess, "run", run)
    return tick.main(["--state-dir", str(tmp_path)])


def test_bus_append_names_the_command_once_and_stamps_a_req_cell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "{}", ""))
    assert _main_with(monkeypatch, tmp_path, run) == 0
    assert run.call_count == 1
    argv = run.call_args.args[0]
    assert argv[:4] == ["/py", "-m", "a.cli", "append"]
    assert argv.count("append") == 1
    rows = run.call_args.kwargs["input"].split("\n")
    assert rows
    assert all(" | req=" in row for row in rows)


def test_bus_append_failure_is_returned_without_a_second_append(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Mock(return_value=subprocess.CompletedProcess([], 69, "", "no bus"))
    assert _main_with(monkeypatch, tmp_path, run) == 1
    assert run.call_count == 1


def test_pr_list_failure_isolated_to_its_repository(tmp_path: Path) -> None:
    rows = [
        "2026-12-19T09:00:00Z | TERMINAL | lane=lane-a | ticket=OMN-27000 | outcome=needs-pr-open | "
        "repo=OmniNode-ai/bad | branch=omn-1-a | done",
        "2026-12-19T09:01:00Z | TERMINAL | lane=lane-b | ticket=OMN-27000 | outcome=needs-pr-open | "
        "repo=OmniNode-ai/omnimarket | branch=omn-2-b | done",
        "2026-12-19T09:02:00Z | TERMINAL | lane=lane-c | pr-state=unknown | done",
    ]
    created: list[str] = []

    class Opener:
        def has_open_pr(self, repo: str, branch: str) -> bool:
            return False

        def create_pr(
            self,
            repo: str,
            branch: str,
            base: str | None,
            title: str,
            body: str,
            lane: str,
        ) -> tuple[int, str]:
            created.append(f"{repo}:{branch}")
            return 0, "ok"

    class Container:
        def get_service_optional(self, _protocol: object) -> object:
            return Opener()

    def pr_exists(repo: str, branch: str) -> bool:
        if repo.endswith("/bad"):
            raise RuntimeError("pr-list rc=1: HTTP 502")
        return False

    handler = HandlerLanePrOpen(cast(Any, Container()))
    appended: list[str] = []
    report = run_tick(
        rows=tuple(rows),
        pr_exists=pr_exists,
        open_pr=lambda raw: asyncio.run(
            handler.handle(ModelLanePrOpenRequest(raw_row=raw))
        ),
        append=lambda row: appended.append(row) or "",
        now=NOW,
        state_dir=tmp_path / "state",
    )
    assert created == ["OmniNode-ai/omnimarket:omn-2-b"]
    assert report.opened == 1
    assert report.failed == 1
    failure = [r for r in appended if " | FRICTION | " in r]
    assert len(failure) == 1
    assert "OmniNode-ai/bad" in failure[0]
    assert "HTTP 502" in failure[0]
    assert any(" | ACK | " in r and "omnimarket" in r for r in appended)
    assert any(" | ACK | " in r and "lane-c" in r for r in appended)


def test_pr_list_failure_isolated_row_is_left_unanswered_for_the_next_tick(
    tmp_path: Path,
) -> None:
    rows = [
        "2026-12-19T09:00:00Z | TERMINAL | lane=lane-a | ticket=OMN-27000 | outcome=needs-pr-open | "
        "repo=OmniNode-ai/bad | branch=omn-1-a | done"
    ]

    def pr_exists(repo: str, branch: str) -> bool:
        raise RuntimeError("pr-list rc=1: HTTP 502")

    appended: list[str] = []
    run_tick(
        rows=tuple(rows),
        pr_exists=pr_exists,
        open_pr=lambda _raw: pytest.fail("no open call for an unlisted repository"),
        append=lambda row: appended.append(row) or "",
        now=NOW,
        state_dir=tmp_path / "state",
    )
    assert len(appended) == 1
    assert " | FRICTION | " in appended[0]
    assert "re=" not in appended[0]
