# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The launch step asks for what one ticket needs, and its own fences no longer refuse every row (OMN-19998).

The scheduled fill placed nothing on 2026-12-24: each ticket's TERMINAL read asked for 720 hours of every lane's rows
(51,372 rows, over the reader's bound), the fence read opened 13,050 ended lanes' receipts and passed its 60 seconds, every
ticket assigned to the operator read as another principal's, and each red pull request was fenced by itself.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_pass_lock import (
    HandlerLabFillPassLock,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_tick import _owner
from omnimarket.nodes.node_lab_fill_effect.protocols import (
    local_lab_fill_adapters as adapters,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_open_claims import (
    StateTableOwnerReader,
    open_claims_of,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.protocol_lab_fill_effect import (
    LabFillClaimFacts,
    LabFillPortError,
)
from omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick import (
    PASS_SECONDS_ENV,
    load_lab_fill_overlay,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lab_fill_temporal import (
    build_plan,
    load_config,
)
from omnimarket.nodes.node_triage_fences_effect.logic.triage_fences_receipts import (
    running_lanes,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderOverlay,
    ModelReaderRequest,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

from .fakes import FakeClock
from .test_golden_chain_lab_fill_tick import _request, _row, _tick
from .test_lab_fill_integration_rows_store_omn27693 import (
    FakeOverlayStore,
    recorded_sources,
)
from .test_runtime_lab_fill_tick import run, write_snapshot, write_unit

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 24, 6, 50, tzinfo=UTC)


class Rows:
    """A rows reader over dated TERMINAL rows: it applies the window, the ticket and the term it is asked for."""

    def __init__(self, lines: Sequence[str] = (), claims: Sequence[str] = ()) -> None:
        self.lines, self.table = tuple(lines), tuple(claims)
        self.asks: list[dict[str, Any]] = []
        self.fail = ""

    def rows(
        self,
        *,
        reader: str,
        window_hours: int,
        kinds: Sequence[str] = (),
        lanes: Sequence[str] = (),
        ticket: str = "",
        term: str = "",
    ) -> tuple[str, ...]:
        self.asks.append({"hours": window_hours, "ticket": ticket, "term": term})
        oldest = (NOW - timedelta(hours=window_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return tuple(
            line
            for line in self.lines
            if line[:20] >= oldest and ticket in line and term in line
        )

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        if self.fail:
            raise LedgerReadError(self.fail)
        return self.table


def terminal(hours_ago: float, lane: str, ticket: str, outcome: str = "done") -> str:
    at = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{at} | TERMINAL | lane={lane} | ticket={ticket} | outcome={outcome} | falsifiers=pass"


def test_a_tickets_terminal_rows_come_from_the_narrowest_window_holding_one() -> None:
    rows = Rows(
        [
            terminal(300, "oldest", "OMN-9"),
            terminal(100, "newest", "OMN-9", "blocked"),
            terminal(1, "other", "OMN-8"),
        ]
    )
    found = adapters.LocalMergedWork(rows=rows).terminal_rows("OMN-9")
    assert [r.lane for r in found] == ["newest"]
    assert [(a["hours"], a["ticket"]) for a in rows.asks] == [
        (24, "OMN-9"),
        (168, "OMN-9"),
    ]


def test_a_ticket_with_no_terminal_row_is_read_to_the_last_window() -> None:
    rows = Rows([terminal(1, "other", "OMN-8")])
    assert adapters.LocalMergedWork(rows=rows).terminal_rows("OMN-9") == ()
    assert [a["hours"] for a in rows.asks] == [24, 168, 720]


def test_the_ended_lanes_of_a_ticket_are_every_one_in_the_nodes_window() -> None:
    rows = Rows([terminal(300, "holder", "OMN-9"), terminal(1, "later", "OMN-9")])
    work = adapters.LocalMergedWork(rows=rows)
    assert work.ended_lanes("OMN-9") == ["holder", "later"]


def test_the_already_built_reports_are_asked_for_by_ticket_and_outcome() -> None:
    rows = Rows(
        [
            terminal(300, "built", "OMN-9", "skipped-already-built"),
            terminal(2, "done", "OMN-9"),
        ]
    )
    reports = adapters.LocalMergedWork(rows=rows).built_reports("OMN-9")
    assert [r.lane for r in reports] == ["built"]
    assert rows.asks == [{"hours": 720, "ticket": "OMN-9", "term": "already-built"}]


def test_the_subprocess_reader_passes_the_ticket_and_the_term(tmp_path: Path) -> None:
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    seen: list[list[str]] = []

    def answer(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    reader = SubprocessLedgerRowsReader(
        {"ONEX_LEDGER_READER_PYTHON": str(python)}, run=answer
    )
    reader.rows(reader="lab-fill-ports", window_hours=24, ticket="OMN-9", term="x")
    reader.rows(reader="lab-fill-ports", window_hours=24)
    assert seen[0][-4:] == ["--ticket", "OMN-9", "--term", "x"]
    assert "--ticket" not in seen[1]
    assert "--term" not in seen[1]


def test_a_rows_read_sends_its_ticket_to_the_query_node() -> None:
    asked: list[ModelPointQuery] = []

    class Read:
        def read(self, query: ModelPointQuery) -> ModelPointAnswer:
            asked.append(query)
            return ModelPointAnswer(lines=(), watermark=NOW)

    class Sink:
        def emit(self, event: object) -> None:
            return None

    overlay = ModelReaderOverlay.model_validate(
        {
            "moved_readers": ["lab-fill-ports"],
            "max_watermark_age_seconds": 900,
            "page_size": 10,
            "max_pages": 2,
            "route": {"kind": "inmemory"},
            "parity": {"receipt_lane": "parity", "window_hours": 48},
            "events": {"journal_env": "JOURNAL"},
        }
    )
    HandlerWorkLedgerReader(overlay, Read(), Sink(), clock=lambda: NOW).handle(
        ModelReaderRequest(
            reader="lab-fill-ports",
            query=EnumReaderQuery.ROWS,
            window_hours=24,
            ticket="OMN-9",
        )
    )
    assert [q.ticket for q in asked if q.query == "rows"] == ["OMN-9"]


def _report(claimed: Sequence[str], pulls: Sequence[tuple[str, str, int]]) -> str:
    return json.dumps(
        {
            "fenced_tickets": sorted({*claimed, *(p[0] for p in pulls)}),
            "open_claims": [{"lane": "l", "tickets": list(claimed)}],
            "open_pr_fences": [
                {"ticket": t, "repo": repo, "number": n} for t, repo, n in pulls
            ],
        }
    )


@pytest.mark.parametrize(
    ("claimed", "pulls", "fenced"),
    [
        ([], [("OMN-9", "omnimarket", 5)], False),
        (["OMN-9"], [("OMN-9", "omnimarket", 5)], True),
        ([], [("OMN-9", "omnimarket", 5), ("OMN-9", "omnibase_infra", 5)], True),
    ],
    ids=["only-its-own-pull-request", "a-live-claim", "another-open-pull-request"],
)
def test_a_red_pull_request_is_not_fenced_by_itself(
    monkeypatch: pytest.MonkeyPatch,
    claimed: list[str],
    pulls: list[tuple[str, str, int]],
    fenced: bool,
) -> None:
    monkeypatch.setattr(
        adapters.subprocess,
        "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            argv, 0, stdout=_report(claimed, pulls), stderr=""
        ),
    )
    checks = adapters.LocalLiveChecks
    assert ("OMN-9" in checks._fences("/l", "omnimarket#5")) is fenced
    # a row that names no pull request is fenced by every open one, as before
    assert "OMN-9" in checks._fences("/l")


def test_a_live_claim_on_the_pull_request_owns_its_row() -> None:
    facts = LabFillClaimFacts(
        index={},
        open_claims=[
            {
                "lane": "fix-worker",
                "subject": "omnimarket#5",
                "when": "2026-12-24T06:40:00Z",
            }
        ],
        staleness_hours=12.0,
    )
    now = NOW.timestamp()
    assert _owner("OMN-9", facts, now, "omnimarket#5")[0] == "owned:fix-worker"
    assert _owner("OMN-9", facts, now, "omnimarket#6") == ("", "")
    assert _owner("OMN-9", facts, now) == ("", "")


HEADING = "open-claims since=2026-11-24T06:48:56Z claims=2 open=2 ledger-newest=2026-12-24T06:48:47Z now=2026-12-24T06:49:00Z"
OPEN = (
    "OPEN-CLAIM lane=long-lane claim=2026-12-23T18:00:00Z db:79bf ticket=OMN-9 pr=OmniNode-ai/omnimarket#5 plan=none "
    "newest-row=2026-12-24T06:30:00Z kind=STATUS age=12h49m rows=4 host=none run=none leases=none liveness=unknown"
)


def test_the_open_claims_answer_names_each_ticket_and_pull_request() -> None:
    assert open_claims_of([HEADING, OPEN]) == [
        {"lane": "long-lane", "subject": "OMN-9", "when": "2026-12-24T06:30:00Z"},
        {
            "lane": "long-lane",
            "subject": "omnimarket#5",
            "when": "2026-12-24T06:30:00Z",
        },
    ]
    with pytest.raises(LedgerReadError, match="no heading"):
        open_claims_of([])


def test_a_claim_older_than_the_passs_rows_still_owns_its_ticket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The file holds six hours; the lane claimed thirteen hours ago and wrote a row twenty minutes ago."""
    monkeypatch.setattr(
        adapters.LocalOwnerReader,
        "claims",
        lambda *_a: LabFillClaimFacts(index={}, open_claims=[], staleness_hours=12.0),
    )
    rows = Rows(claims=[HEADING, OPEN])
    facts = StateTableOwnerReader(rows).claims("/l", ["OMN-9"])
    assert _owner("OMN-9", facts, NOW.timestamp())[0] == "owned:long-lane"
    rows.fail = "reader exited 69"
    unread = StateTableOwnerReader(rows).claims("/l", ["OMN-9"])
    assert _owner("OMN-9", unread, NOW.timestamp())[0] == "owned-unreadable"


def _receipt(folder: Path, started: datetime, folder_time: datetime) -> None:
    folder.mkdir(parents=True)
    (folder / "rlane-1.json").write_text(
        json.dumps(
            {
                "lane": folder.name,
                "status": "running",
                "started_at": started.isoformat(),
            }
        )
    )
    os.utime(folder, (folder_time.timestamp(), folder_time.timestamp()))


def test_an_ended_lanes_receipts_are_not_opened(tmp_path: Path) -> None:
    live = NOW - timedelta(minutes=30)
    _receipt(tmp_path / "live", live, live)
    ended = NOW - timedelta(days=9)
    _receipt(tmp_path / "ended", ended, ended)
    (tmp_path / "ended" / "rlane-1.json").write_text("{not json")
    os.utime(tmp_path / "ended", (ended.timestamp(), ended.timestamp()))
    assert running_lanes(tmp_path, NOW, 240) == (("live",), ())


def test_the_operator_id_of_the_settings_store_reaches_the_pass(tmp_path: Path) -> None:
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    held = {"schema_version": 1, "work_sources": {}, "operator_id": "the-operator"}
    overlay = load_lab_fill_overlay(env, store=FakeOverlayStore({"document": held}))
    assert overlay.operator_id == "the-operator"
    unset = load_lab_fill_overlay(env, store=FakeOverlayStore(None))
    assert unset.operator_id == ""


def test_the_installed_runner_is_a_version_never_the_copy_an_install_replaced(
    tmp_path: Path,
) -> None:
    base = tmp_path / ".claude/plugins/cache/omninode-internal/omni"
    for name in ("0.4.9", "0.4.10", "0.4.10.rollback-20261224T062517Z"):
        for rel in adapters._REQUIRED:
            target = base / name / "skills" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("")
    env = {"HOME": str(tmp_path)}
    assert adapters.resolve_skills_dir(env) == base / "0.4.10" / "skills"
    with pytest.raises(LabFillPortError):
        adapters.resolve_skills_dir({"HOME": str(tmp_path / "none")})


@pytest.mark.parametrize(("left", "placed"), [(419, 0), (3600, 2)])
def test_a_pass_starts_no_lane_its_scheduler_would_cut_short(
    tmp_path: Path, left: int, placed: int
) -> None:
    end = int(FakeClock().now_epoch_s()) + left
    ticker, runner, _ = _tick([_row(1), _row(2)])
    result = ticker.handle(_request(tmp_path, pass_end_epoch_s=end))
    assert result.placed == len(runner.calls) == placed
    if not placed:
        assert result.stopped == "pass-end"
        assert result.untried == ("OMN-1", "OMN-2")


def test_the_schedule_tells_the_step_the_bound_that_ends_it() -> None:
    cfg = load_config()
    plan = build_plan(
        cfg,
        task_queue="q",
        python="/venv/python",
        registry_root="/r",
        overlay_roots="/o",
    )
    assert plan.step_env[PASS_SECONDS_ENV] == str(plan.activity_timeout_seconds)
    assert plan.step_env["ONEX_LEDGER_READER_PYTHON"] == "/venv/python"


def test_a_second_pass_on_the_host_launches_nothing_while_the_first_runs(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    with HandlerLabFillPassLock().hold(tmp_path, datetime.now(UTC)) as alone:
        assert alone
        code, out, err, runner = run(env, tmp_path)
        assert code == 69
        assert out == ""
        assert runner.calls == []
        assert "reason=pass-running" in err
    code, _, _, runner = run(env, tmp_path)
    assert code == 0
    assert runner.calls
