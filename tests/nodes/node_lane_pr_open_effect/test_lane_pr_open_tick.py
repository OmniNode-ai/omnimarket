# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pr-open tick opens the PRs a lane's closeout left behind (OMN-27013).

Fake ledger rows of three kinds (a needs-pr-open TERMINAL with a body, a pr-state=unknown
TERMINAL with a body, a branch whose PR exists) and a fake opener: one open call for each of
the first two, none for the third, one answer row each.
"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.ledger_row_grammar import (
    GOVERNED_LEDGER_NAMES,
    refusal_for_payload,
    refusal_for_state,
)
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_lane_pr_open_effect import runtime_lane_pr_open_tick as tick
from omnimarket.nodes.node_lane_pr_open_effect.handlers import HandlerLanePrOpen
from omnimarket.nodes.node_lane_pr_open_effect.models import ModelLanePrOpenRequest
from omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick import (
    run_tick,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 16, 18, 30, tzinfo=UTC)
REPO = "OmniNode-ai/omnimarket"
#: The grammar judges rows by ledger name alone; no ledger is read here.
LEDGER_NAME = min(GOVERNED_LEDGER_NAMES)


class FakeOpener:
    def __init__(self, rc: int = 0, output: str = "ok") -> None:
        self.rc, self.output = rc, output
        self.created: list[str] = []
        self.bodies: list[str] = []

    def has_open_pr(self, repo: str, branch: str) -> bool:
        return False

    def create_pr(
        self,
        repo: str,
        branch: str,
        base: str | None,
        title: str,
        body_file: str,
        lane: str,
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


OTHER_REPO = "OmniNode-ai/omnibase_core"


def test_targets_split_a_comma_joined_repo_cell_into_one_target_per_repository() -> (
    None
):
    """The row that stopped the lab Job: two repositories in one repo cell, one branch (OMN-28098)."""
    cells = {"repo": f"{REPO},{OTHER_REPO}", "branch": "omn-1-a"}
    assert tick._targets(cells) == [(REPO, "omn-1-a"), (OTHER_REPO, "omn-1-a")]
    assert tick._targets({"repo": f"{REPO},{OTHER_REPO}", "branch": "b1,b2"}) == [
        (REPO, "b1"),
        (OTHER_REPO, "b2"),
    ]
    assert tick._targets({"repo": REPO, "branch": "omn-1-a"}) == [(REPO, "omn-1-a")]
    assert tick._targets({"unknown-repo": REPO, "unknown-branch": "b1,b2"}) == [
        (REPO, "b1"),
        (REPO, "b2"),
    ]


def test_a_row_naming_two_repositories_is_asked_about_one_repository_at_a_time(
    tmp_path: Path,
) -> None:
    rows = [
        "2026-12-16T17:00:00Z | TERMINAL | lane=lane-a | ticket=OMN-27000 | outcome=needs-pr-open | "
        f"repo={REPO},{OTHER_REPO} | branch=omn-1-a | done"
    ]
    asked: list[str] = []
    opener = FakeOpener()
    handler = HandlerLanePrOpen(cast(Any, StubContainer(opener)))
    run_tick(
        rows=tuple(rows),
        pr_exists=lambda repo, _branch: asked.append(repo) is not None and False,
        open_pr=lambda raw: asyncio.run(
            handler.handle(ModelLanePrOpenRequest(raw_row=raw))
        ),
        append=lambda _row: "",
        now=NOW,
        state_dir=tmp_path / "state",
    )
    assert asked == [REPO, OTHER_REPO]
    assert opener.created == ["omn-1-a", "omn-1-a"]


HOST_ENV = {
    "ONEX_LEDGER_HOST_NAME": "somehost",
    "ONEX_LEDGER_BUS_APPEND_COMMAND": "x",
}


def test_main_reads_rows_under_the_fixed_reader_name_not_the_host_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    readers: list[str] = []

    def recording_rows(reader: str, hours: int, **_: object) -> tuple[str, ...]:
        readers.append(reader)
        return ()

    monkeypatch.setattr(tick, "read_ledger_rows_via_node", recording_rows)
    tick.main(["--state-dir", str(tmp_path)])
    assert readers == ["lane-pr-open"]


def test_probe_exits_non_zero_when_the_rows_read_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)

    def exits_69(reader: str, hours: int, **_: object) -> tuple[str, ...]:
        raise LedgerRowsUnreadableError("the rows loader exited 69")

    monkeypatch.setattr(tick, "read_ledger_rows_via_node", exits_69)
    assert tick.main(["--probe"]) != 0


def _hours_old(hours: int) -> str:
    from datetime import timedelta

    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_reader_asked_for_168_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    asked: list[int] = []

    def recording_rows(reader: str, hours: int, **_: object) -> tuple[str, ...]:
        asked.append(hours)
        return ()

    monkeypatch.setattr(tick, "read_ledger_rows_via_node", recording_rows)
    tick.main(["--state-dir", str(tmp_path)])
    tick.main(["--probe"])
    assert tick.WINDOW_HOURS == 168
    assert asked == [168, 168]


def test_terminal_row_60_hours_old_opens_its_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = tmp_path / "body.md"
    body.write_text("body")
    stamp = _hours_old(60)
    row = terminal("lane-a", "omn-1-a", str(body), "outcome=needs-pr-open").replace(
        "2026-12-16T17:00:00Z", stamp, 1
    )

    def window_reader(reader: str, hours: int, **_: object) -> tuple[str, ...]:
        # Like the ledger reader: only rows inside the asked window come back.
        return (row,) if hours >= 60 else ()

    opener = FakeOpener()
    monkeypatch.setattr(tick, "process_environment", lambda: HOST_ENV)
    monkeypatch.setattr(tick, "read_ledger_rows_via_node", window_reader)
    monkeypatch.setattr(tick, "scm_pr_exists", lambda _repo, _branch, **_: False)
    monkeypatch.setattr(tick, "append_row_via_bus", lambda *_a, **_k: (True, ""))
    monkeypatch.setattr(tick, "ModelONEXContainer", lambda: StubContainer(opener))
    assert tick.main(["--state-dir", str(tmp_path)]) == 0
    assert opener.created == ["omn-1-a"]


def test_answered_row_older_than_48_hours_is_not_reopened(tmp_path: Path) -> None:
    body = tmp_path / "body.md"
    body.write_text("body")
    stamp = _hours_old(60)
    row = terminal("lane-a", "omn-1-a", str(body), "outcome=needs-pr-open").replace(
        "2026-12-16T17:00:00Z", stamp, 1
    )
    ack = f"{_hours_old(59)} | ACK | lane=lane-pr-open-tick | re={stamp}-lane-a | answered"
    opener = FakeOpener()
    _, appended = run([row, ack], tmp_path, opener, set())
    assert opener.created == []
    assert appended == []


def test_answer_id_is_unique_per_request_and_stable_per_request(
    tmp_path: Path,
) -> None:
    """One pass answers many requests under one stamp; the ledger host refuses a repeated id (OMN-28072)."""
    body = tmp_path / "body.md"
    body.write_text("body")
    rows = [
        terminal("lane-a", "omn-1-a", str(body), "outcome=needs-pr-open"),
        terminal("lane-b", "omn-2-b", str(body), "pr-state=unknown"),
        terminal("lane-c", "omn-3-c", str(body), "pr-state=unknown"),
    ]
    _, appended = run(rows, tmp_path, FakeOpener(), {"omn-3-c"})
    ids = [
        next(c for c in row.split(" | ") if c.startswith("id="))
        for row in appended
        if " | ACK | " in row
    ]
    assert len(ids) == 3
    assert len(set(ids)) == 3
    _, again = run(rows, tmp_path, FakeOpener(), {"omn-3-c"})
    again_ids = [
        next(c for c in row.split(" | ") if c.startswith("id=")) for row in again
    ]
    assert again_ids == ids
    assert tick._answer_id("2026-12-16T18:30:00Z", "x") != tick._answer_id(
        "2026-12-16T18:30:00Z", "y"
    )


def test_answer_id_rows_of_one_pass_are_accepted_by_the_ledger_grammar(
    tmp_path: Path,
) -> None:
    """The ledger host takes an id only as ``<row stamp>-<from cell>``; every built row must pass that rule."""
    body = tmp_path / "body.md"
    body.write_text("body")
    rows = [
        terminal("lane-a", "omn-1-a", str(body), "outcome=needs-pr-open"),
        terminal("lane-b", "omn-2-b", str(body), "pr-state=unknown"),
        terminal("lane-c", "omn-3-c", str(body), "pr-state=unknown"),
    ]
    _, appended = run(rows, tmp_path, FakeOpener(), {"omn-3-c"})
    assert len(appended) == 3
    ledger = ""
    for row in appended:
        assert refusal_for_payload(row, LEDGER_NAME) is None
        assert refusal_for_state(row, ledger, LEDGER_NAME) is None
        ledger += row + "\n"
    # The answers read back as answered, so the next pass repeats none of them.
    _, again = run([*rows, *appended], tmp_path, FakeOpener(), {"omn-3-c"})
    assert again == []


def test_answer_id_friction_row_of_a_multi_line_refusal_is_one_accepted_row(
    tmp_path: Path,
) -> None:
    """The ledger host refuses a second unindented line, a hold phrase in free text and so the whole answer."""
    body = tmp_path / "body.md"
    body.write_text("body")
    rows = [terminal("lane-a", "omn-1-a", str(body), "outcome=needs-pr-open")]
    output = 'PR-DUPLICATE-REFUSED omnimarket#7935\nsaid "do not merge" | held'
    _, appended = run(rows, tmp_path, FakeOpener(rc=1, output=output), set())
    assert len(appended) == 1
    assert len(appended[0].splitlines()) == 1
    assert "PR-DUPLICATE-REFUSED omnimarket#7935" in appended[0]
    assert refusal_for_payload(appended[0], LEDGER_NAME) is None
