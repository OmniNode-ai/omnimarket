# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pr-open tick opens the PRs a lane's closeout left behind (OMN-27013).

Fake ledger rows of three kinds (a needs-pr-open TERMINAL with a body, a pr-state=unknown
TERMINAL with a body, a branch whose PR exists) and a fake opener: one open call for each of
the first two, none for the third, one answer row each.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_lane_pr_open_effect import runtime_lane_pr_open_tick as tick
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
)
from omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick import (
    run_tick,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 16, 18, 30, tzinfo=UTC)
REPO = "OmniNode-ai/omnimarket"


class FakeOpener:
    def __init__(self, rc: int = 0, output: str = "ok") -> None:
        self.rc, self.output = rc, output
        self.created: list[str] = []
        self.bodies: list[str] = []

    def has_open_pr(self, repo: str, branch: str) -> bool:
        return False

    def create_pr(
        self, repo: str, branch: str, base: str | None, title: str, body_file: str
    ) -> tuple[int, str]:
        self.created.append(branch)
        self.bodies.append(body_file)
        return self.rc, self.output


class StubContainer:
    def __init__(self, opener: object) -> None:
        self._opener = opener

    def get_service_optional(self, _protocol: object) -> object:
        return self._opener


def terminal(lane: str, branch: str, body: str, cell: str) -> str:
    return (
        f"2026-12-16T17:00:00Z | TERMINAL | lane={lane} | ticket=OMN-27000 | {cell} | "
        f"repo={REPO} | branch={branch} | body={body} | done"
    )


def run(rows: list[str], tmp_path: Path, opener: FakeOpener, existing: set[str]):
    appended: list[str] = []
    handler = HandlerLanePrOpen(cast(Any, StubContainer(opener)))
    report = run_tick(
        rows=tuple(rows),
        pr_exists=lambda _repo, branch: branch in existing,
        open_pr=lambda raw: asyncio.run(
            handler.handle(ModelLanePrOpenRequest(raw_row=raw))
        ),
        append=lambda row: appended.append(row) or "",
        now=NOW,
        state_dir=tmp_path / "state",
    )
    return report, appended


def test_opens_the_two_unopened_branches_and_answers_the_existing_one(
    tmp_path: Path,
) -> None:
    body = tmp_path / "body.md"
    body.write_text("body")
    rows = [
        terminal("lane-a", "omn-1-a", str(body), "outcome=needs-pr-open"),
        terminal("lane-b", "omn-2-b", str(body), "pr-state=unknown"),
        terminal("lane-c", "omn-3-c", str(body), "pr-state=unknown"),
    ]
    opener = FakeOpener()
    report, appended = run(rows, tmp_path, opener, {"omn-3-c"})
    assert opener.created == ["omn-1-a", "omn-2-b"]
    assert len(appended) == 3
    assert report.opened == 2
    assert report.skipped == 1
    assert all(" | ACK | " in r for r in appended)


def test_a_refusal_is_a_friction_row_and_is_answered_once(tmp_path: Path) -> None:
    body = tmp_path / "body.md"
    body.write_text("body")
    rows = [terminal("lane-a", "omn-1-a", str(body), "outcome=needs-pr-open")]
    opener = FakeOpener(rc=1, output="PR-DUPLICATE-REFUSED omnimarket#7935")
    _, appended = run(rows, tmp_path, opener, set())
    assert len(appended) == 1
    assert " | FRICTION | " in appended[0]
    assert "PR-DUPLICATE-REFUSED omnimarket#7935" in appended[0]
    # The next tick reads that answer back with the same rows and does not repeat it.
    _, again = run([*rows, appended[0]], tmp_path, opener, set())
    assert again == []
    assert opener.created == ["omn-1-a"]


def test_a_row_naming_no_branch_is_answered_without_an_open_call(
    tmp_path: Path,
) -> None:
    rows = ["2026-12-16T17:00:00Z | TERMINAL | lane=lane-a | pr-state=unknown | done"]
    opener = FakeOpener()
    _, appended = run(rows, tmp_path, opener, set())
    assert opener.created == []
    assert len(appended) == 1


def test_unknown_terminal_opens_one_request_per_branch_with_a_generated_body(
    tmp_path: Path,
) -> None:
    """The real pr-state=unknown shape: unknown-repo= and unknown-branch= (comma-joined), no body=."""
    rows = [
        "2026-12-16T17:00:00Z | TERMINAL | lane=lane-a | ticket=OMN-27000 | pr-state=unknown | "
        f"unknown-repo={REPO} | unknown-branch=omn-1-a,omn-2-b | the push left no PR"
    ]
    opener = FakeOpener()
    report, appended = run(rows, tmp_path, opener, set())
    assert opener.created == ["omn-1-a", "omn-2-b"]
    assert all(Path(b).is_file() for b in opener.bodies)
    assert "the push left no PR" in Path(opener.bodies[0]).read_text()
    assert "opened by the pr-open tick" in Path(opener.bodies[0]).read_text()
    assert report.opened == 2
    assert len(appended) == 1
    assert " | ACK | " in appended[0]


def test_a_missing_body_file_is_replaced_by_a_generated_one(tmp_path: Path) -> None:
    rows = [
        terminal(
            "lane-a", "omn-1-a", str(tmp_path / "gone.md"), "outcome=needs-pr-open"
        )
    ]
    opener = FakeOpener()
    _, appended = run(rows, tmp_path, opener, set())
    assert opener.created == ["omn-1-a"]
    assert Path(opener.bodies[0]).is_file()
    assert len(appended) == 1
    assert " | ACK | " in appended[0]


HOST_ENV = {
    "ONEX_LEDGER_HOST_NAME": "somehost",
    "ONEX_LEDGER_BUS_APPEND_COMMAND": "x",
}


def test_main_reads_rows_under_the_fixed_reader_name_not_the_host_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    readers: list[str] = []

    def recording_rows(reader: str, hours: int) -> tuple[str, ...]:
        readers.append(reader)
        return ()

    monkeypatch.setattr(tick, "read_ledger_rows_via_node", recording_rows)
    tick.main(["--state-dir", str(tmp_path)])
    assert readers == ["lane-pr-open"]


def test_probe_exits_non_zero_when_the_rows_read_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)

    def exits_69(reader: str, hours: int) -> tuple[str, ...]:
        raise LedgerRowsUnreadableError("the rows loader exited 69")

    monkeypatch.setattr(tick, "read_ledger_rows_via_node", exits_69)
    assert tick.main(["--probe"]) != 0


def test_reader_asked_for_168_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    asked: list[int] = []

    def recording_rows(reader: str, hours: int) -> tuple[str, ...]:
        asked.append(hours)
        return ()

    monkeypatch.setattr(tick, "read_ledger_rows_via_node", recording_rows)
    tick.main(["--state-dir", str(tmp_path)])
    assert tick.WINDOW_HOURS == 168
    assert asked == [168]


def _old_terminal(hours_old: int) -> str:
    stamp = (NOW - timedelta(hours=hours_old)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"{stamp} | TERMINAL | lane=lane-a | ticket=OMN-27000 | outcome=needs-pr-open | "
        f"repo={REPO} | branch=omn-1-a | done"
    )


def test_terminal_row_60_hours_old_opens_its_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through ``main``: the reader hands back a row only when it is asked for a wide enough window."""
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    row = _old_terminal(60)

    def windowed_rows(reader: str, hours: int) -> tuple[str, ...]:
        return (row,) if hours >= 60 else ()

    opened: list[str] = []

    class FakeHandler:
        def __init__(self, _container: object) -> None:
            pass

        async def handle(
            self, request: ModelLanePrOpenRequest
        ) -> ModelLanePrOpenResult:
            opened.append(request.raw_row)
            return ModelLanePrOpenResult(outcome=EnumLanePrOpenOutcome.OPENED)

    monkeypatch.setattr(tick, "read_ledger_rows_via_node", windowed_rows)
    monkeypatch.setattr(tick, "HandlerLanePrOpen", FakeHandler)
    monkeypatch.setattr(tick, "scm_pr_exists", lambda _repo, _branch: False)
    monkeypatch.setattr(
        tick, "append_row_via_bus", lambda *_args, **_kwargs: (True, "")
    )
    assert tick.main(["--state-dir", str(tmp_path)]) == 0
    assert len(opened) == 1
    assert "branch=omn-1-a" in opened[0]


def test_answered_row_older_than_48_hours_is_not_reopened(tmp_path: Path) -> None:
    row = _old_terminal(60)
    stamp = (NOW - timedelta(hours=59)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ack = (
        f"{stamp} | ACK | from=lane-pr-open-tick | id={stamp}-lane-pr-open-tick | to=lane-a | "
        f"re={row.split(' | ', 1)[0]}-lane-a | ticket=OMN-27013 | opened"
    )
    opener = FakeOpener()
    report, appended = run([row, ack], tmp_path, opener, set())
    assert opener.created == []
    assert appended == []
    assert report.opened == 0
