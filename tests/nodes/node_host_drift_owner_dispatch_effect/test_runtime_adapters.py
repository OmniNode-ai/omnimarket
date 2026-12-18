# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime adapters of the host drift owner dispatch read real files and a real subprocess (OMN-24239)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.runtime_adapters import (
    FileDispatchRecord,
    FileDriftOpenItems,
    LedgerQueryLiveLanes,
    SubprocessLanePlacer,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.protocols import (
    LiveLanesUnreadableError,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 13, 16, 0, 0, tzinfo=UTC)
CAUSE = "host-drift:h-example:env-file:host-env"

# The layout the host drift checker writes (read from a lab host 2026-11-13): host, last_check_at, open[], generation, outbox.
STATE = {
    "host": "h-example",
    "last_check_at": "2026-11-13T15:30:54Z",
    "open": [
        {
            "key": "env-file:host-env",
            "kind": "env-file",
            "declared": "no secret name beyond the store bootstrap names",
            "observed": "a file holds 1 secret names",
            "first_seen_at": "2026-11-07T00:01:37Z",
            "bound_seconds": 3600,
            "verdict": "DRIFT",
        }
    ],
    "generation": 1120,
    "outbox": [],
}


def test_the_checkers_state_file_is_read_with_its_host(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps(STATE), encoding="utf-8")
    state = FileDriftOpenItems(path).read()
    assert state.host == "h-example"
    assert [(i.host, i.key, i.first_seen_at) for i in state.items] == [
        ("h-example", "env-file:host-env", "2026-11-07T00:01:37Z")
    ]


def test_the_dispatch_record_round_trips_and_is_empty_when_absent(
    tmp_path: Path,
) -> None:
    record = FileDispatchRecord(tmp_path / "sub" / "dispatched.json")
    assert record.load() == {}
    record.save({CAUSE: "2026-11-13T16:00:00Z"})
    assert record.load() == {CAUSE: "2026-11-13T16:00:00Z"}


OPEN_CLAIM = (
    "OPEN-CLAIM lane={lane} claim=2026-11-13T10:00:00Z db:abc ticket=OMN-24239 pr=none plan=none "
    "newest-row=2026-11-13T10:00:00Z kind=CLAIM age=6h0m rows=1 host=h-example run=none leases=none "
    "liveness=unknown | cause={cause}"
)


def _ledger(
    rows_by_kind: dict[str, list[dict[str, str]]],
    open_claim_lines: list[str] | None = None,
) -> tuple[
    Callable[..., CompletedProcess[str]], list[list[str]], list[dict[str, object]]
]:
    """A stand-in for the bus read command: the typed request arrives on stdin, as the reader nodes send it."""
    calls: list[list[str]] = []
    requests: list[dict[str, object]] = []

    def run(argv: list[str], **kwargs: object) -> CompletedProcess[str]:
        calls.append(argv)
        request = json.loads(str(kwargs["input"]))
        requests.append(request)
        if request["query"] == "open-claims":
            answer: dict[str, object] = {
                "lines": [
                    "open-claims since=x claims=1 open=1",
                    *(open_claim_lines or []),
                ],
                "next_cursor": None,
                "error": None,
                "refusal": None,
                "status": "ok",
            }
        else:
            kind = request["kinds"][0] if request.get("kinds") else request.get("kind")  # type: ignore[index]
            answer = {
                "rows": rows_by_kind.get(str(kind), []),
                "error": None,
                "refusal": None,
                "status": "ok",
            }
        return CompletedProcess(
            argv, 0, "[onex] warning\n" + json.dumps(answer) + "\n", ""
        )

    return run, calls, requests


def _claim(lane: str) -> dict[str, str]:
    return {
        "row_lane": lane,
        "row_type": "CLAIM",
        "text": f"2026-11-13T10:00:00Z | CLAIM | lane={lane} | cause={CAUSE}",
    }


def _live(run: Callable[..., CompletedProcess[str]]) -> LedgerQueryLiveLanes:
    return LedgerQueryLiveLanes(
        ("onex-example", "ledger", "query", "--bus-lane", "dev"),
        72,
        50,
        30,
        lambda: NOW,
        run,
        lambda: "11111111-1111-4111-8111-111111111111",
    )


def test_an_open_claim_naming_the_cause_covers_it_from_one_point_read() -> None:
    lane = "host-drift-x-20261113T1000Z"
    run, _, requests = _ledger({}, [OPEN_CLAIM.format(lane=lane, cause=CAUSE)])
    live = _live(run).read((CAUSE,))
    assert live.covered_causes == (CAUSE,)
    assert live.covered_lanes == (lane,)
    # One read on the point lane, no rows window read: the rows reads of every cause key were the reads that timed out (exit 3, OMN-24239).
    assert [r["query"] for r in requests] == ["open-claims"]
    assert requests[0]["claims_since"] == "2026-11-10T16:00:00Z"


def test_an_open_claim_that_does_not_name_the_cause_does_not_cover_it() -> None:
    run, _, requests = _ledger(
        {}, [OPEN_CLAIM.format(lane="l", cause="host-drift:h-example:other")]
    )
    assert _live(run).read((CAUSE,)).covered_causes == ()
    assert [r["query"] for r in requests] == ["open-claims", "rows"]


def test_a_cause_with_no_open_claim_is_read_for_a_stopped_lane() -> None:
    lane = "host-drift-x-20261113T1000Z"
    run, _, requests = _ledger(
        {
            "CLAIM": [_claim(lane)],
            "TERMINAL": [
                {
                    "row_lane": lane,
                    "row_type": "TERMINAL",
                    "text": "TERMINAL | lane=x | outcome=blocked | BLOCKER: the brief check refused",
                }
            ],
        }
    )
    live = _live(run).read((CAUSE,))
    assert live.covered_causes == ()
    assert live.stopped_blockers == {CAUSE: "the brief check refused"}
    claim_request = requests[1]
    assert claim_request["term"] == CAUSE
    assert claim_request["since"] == "2026-11-10T16:00:00Z"


def test_a_claim_with_no_terminal_is_a_live_lane() -> None:
    run, _, _ = _ledger({"CLAIM": [_claim("host-drift-x-20261113T1000Z")]})
    live = _live(run).read((CAUSE,))
    assert live.covered_causes == (CAUSE,)
    assert live.covered_lanes == ("host-drift-x-20261113T1000Z",)


def test_a_claim_followed_by_a_terminal_is_not_live() -> None:
    run, _, _ = _ledger(
        {
            "CLAIM": [_claim("host-drift-x-20261113T1000Z")],
            "TERMINAL": [
                {
                    "row_lane": "host-drift-x-20261113T1000Z",
                    "row_type": "TERMINAL",
                    "text": "x",
                }
            ],
        }
    )
    live = _live(run).read((CAUSE,))
    assert live.covered_causes == ()
    assert live.covered_lanes == ()


def test_a_claim_that_does_not_name_the_cause_does_not_cover_it() -> None:
    other = {
        "row_lane": "l",
        "row_type": "CLAIM",
        "text": "2026-11-13T10:00:00Z | CLAIM | lane=l | cause=other",
    }
    run, _, _ = _ledger({"CLAIM": [other]})
    assert _live(run).read((CAUSE,)).covered_causes == ()


def test_every_read_stamps_the_deadline_it_stops_waiting_at_and_the_command_bound() -> (
    None
):
    """A read the caller gave up on is dropped by the node (its request carries a deadline); the CLI's own bus bound is the declared one, not its 60 s default."""
    run, calls, requests = _ledger({"CLAIM": [_claim("l")]})
    _live(run).read((CAUSE,))
    assert len(requests) >= 2
    for request, argv in zip(requests, calls, strict=True):
        assert request["deadline"] == "2026-11-13T16:00:30Z"
        assert request["correlation_id"] == "11111111-1111-4111-8111-111111111111"
        assert argv[argv.index("--timeout") + 1] == "30"
        assert "--stdin" in argv


def test_a_failed_ledger_read_is_unreadable_never_no_lanes() -> None:
    def run(argv: list[str], **_: object) -> CompletedProcess[str]:
        return CompletedProcess(
            argv, 2, "", "Error: the ledger node refused the read\n"
        )

    with pytest.raises(
        LiveLanesUnreadableError,
        match=r"exited 2: Error: the ledger node refused the read",
    ):
        _live(run).read((CAUSE,))


def test_a_ledger_answer_with_a_refusal_is_unreadable() -> None:
    def run(argv: list[str], **_: object) -> CompletedProcess[str]:
        return CompletedProcess(
            argv, 0, json.dumps({"rows": [], "lines": [], "refusal": "too large"}), ""
        )

    with pytest.raises(LiveLanesUnreadableError, match="too large"):
        _live(run).read((CAUSE,))


def test_a_read_the_bus_bound_ended_names_the_timeout() -> None:
    """The recorded failure of 2026-12-18 on four lab hosts (exit 3), verbatim."""

    def run(argv: list[str], **_: object) -> CompletedProcess[str]:
        return CompletedProcess(
            argv,
            1,
            "",
            "<frozen runpy>:128: RuntimeWarning: 'omnibase_core.cli.cli_commands' found in sys.modules\n"
            "Error: Work-ledger read refused (TimeoutError)\n",
        )

    with pytest.raises(
        LiveLanesUnreadableError,
        match=r"ledger query exited 1: Error: Work-ledger read refused \(TimeoutError\)",
    ):
        _live(run).read((CAUSE,))


def _argv(code: str, tmp: Path) -> tuple[str, ...]:
    return (sys.executable, "-c", code, "--lane", "lane-x")


def test_a_runner_that_exits_zero_started_and_one_that_exits_nonzero_did_not(
    tmp_path: Path,
) -> None:
    runner = SubprocessLanePlacer(20, tmp_path / "logs")
    assert runner.place(_argv("raise SystemExit(0)", tmp_path)).started is True
    failed = runner.place(
        _argv("import sys; print('no placement'); sys.exit(3)", tmp_path)
    )
    assert failed.started is False
    assert failed.detail == "runner exited 3: no placement"


def test_a_runner_still_running_past_the_settle_window_started(tmp_path: Path) -> None:
    outcome = SubprocessLanePlacer(0.2, tmp_path / "logs").place(
        _argv("import time; time.sleep(3)", tmp_path)
    )
    assert outcome.started is True


def test_a_runner_that_cannot_be_executed_did_not_start(tmp_path: Path) -> None:
    outcome = SubprocessLanePlacer(1, tmp_path / "logs").place(
        ("/no/such/interpreter", "--lane", "lane-x")
    )
    assert outcome.started is False
    assert outcome.detail.startswith("dispatch failed")
