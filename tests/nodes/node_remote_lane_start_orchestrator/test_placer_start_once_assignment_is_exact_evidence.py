# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What an assigned start writes: its own receipt and its own closing row (OMN-28588 AC2)."""

from __future__ import annotations

import errno
import io
import json
import os
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.engine_login import ModelEngineLoginDraw
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_scripted_transport import (
    ModelScriptedTransportScript,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.core import (
    FileReceiptSink,
    claim_request_id,
)
from tests.nodes.node_remote_lane_start_orchestrator.placer_start_builders import (
    BRIEF,
    LANE,
    LEASE_END,
    TICKET,
    DuplicateLedger,
    Start,
    assert_refused,
    cell_values,
    claim_line,
    facts,
    identity_digest,
    request,
    run_id,
    run_identity,
    unassigned,
)

pytestmark = pytest.mark.unit

PHASES = {
    "steps": [
        {"step": name, "phase": phase, "fatal": fatal, "timeout_seconds": 5}
        for name, phase, fatal in (
            ("resolve_registry_root", "before_engine", True),
            ("closeout_worktrees", "before_close", False),
            ("retain_run_artifacts", "after_close", False),
        )
    ]
}


def receipt_path(folder: Path, run: dict[str, Any]) -> Path:
    return folder / LANE / f"{run_id(run)}.json"


def file_start(tmp_path: Path, **kwargs: Any) -> tuple[Start, Path]:
    folder = tmp_path / "receipts"
    return Start(tmp_path, sink=FileReceiptSink(str(folder)), **kwargs), folder


def after_close(start: Start) -> bool:
    return any(c.startswith("host:retain_run_artifacts") for c in start.calls)


def fail_writes(
    monkeypatch: pytest.MonkeyPatch, folder: Path, code: int, when: Any
) -> None:
    """Every write under ``folder`` fails with ``code`` once ``when()`` is true."""
    real_open, real_os_open = io.open, os.open

    def under(path: Any) -> bool:
        return isinstance(path, (str, os.PathLike)) and str(os.fspath(path)).startswith(
            str(folder)
        )

    def guarded(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if under(path) and set(mode) & set("wxa+") and when():
            raise OSError(code, os.strerror(code))
        return real_open(path, mode, *args, **kwargs)

    def guarded_os(path: Any, flags: int, *args: Any, **kwargs: Any) -> Any:
        if under(path) and flags & (os.O_WRONLY | os.O_RDWR) and when():
            raise OSError(code, os.strerror(code))
        return real_os_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(io, "open", guarded)
    monkeypatch.setattr("builtins.open", guarded)
    monkeypatch.setattr(os, "open", guarded_os)


def test_no_receipt_file_is_written_before_the_claim_is_accepted(
    tmp_path: Path,
) -> None:
    start, folder = file_start(tmp_path)
    seen: list[bool] = []
    start.executor.before = lambda _kind: seen.append(folder.exists())
    result = start(request())
    assert seen[0] is False, result.lines
    assert receipt_path(folder, run_identity()).exists()


@pytest.mark.parametrize("why", ["expired", "brief", "host", "login"])
def test_a_refused_retry_leaves_the_receipt_byte_for_byte(
    tmp_path: Path, why: str
) -> None:
    start, folder = file_start(tmp_path, labels=("pool-a",))
    path = receipt_path(folder, run_identity())
    path.parent.mkdir(parents=True)
    path.write_bytes(b"the running receipt\n")
    wanted = request()
    if why == "expired":
        start.clock.now = LEASE_END
    if why == "brief":
        wanted = request(run=run_identity(), brief=BRIEF + " ")
    if why == "host":
        start.pool._snapshot = start.pool._snapshot.model_copy(update={"readings": ()})
    if why == "login":
        start.login.draw_login = lambda _host: ModelEngineLoginDraw(
            state="refused", refusal="cap", detail="refused"
        )
    start(wanted)
    assert path.read_bytes() == b"the running receipt\n"
    assert start.engines() == 0


def test_an_existing_receipt_after_an_accepted_claim_starts_no_engine(
    tmp_path: Path,
) -> None:
    start, folder = file_start(tmp_path, cfg={"provisioning": PHASES})
    path = receipt_path(folder, run_identity())
    path.parent.mkdir(parents=True)
    path.write_bytes(b"older\n")
    result = start(request())
    assert path.read_bytes() == b"older\n"
    assert start.engines() == 0
    assert [c for c in start.host_calls() if not c.startswith("host:draw_login")] == []
    assert len(start.rows("TERMINAL")) == 1
    assert result.outcome.value == "start-failed", result.lines


def test_an_existing_receipt_and_a_refused_close_is_not_final(tmp_path: Path) -> None:
    start, folder = file_start(tmp_path)
    path = receipt_path(folder, run_identity())
    path.parent.mkdir(parents=True)
    path.write_bytes(b"older\n")
    start.executor.refuse_kinds = {"TERMINAL"}
    result = start(request())
    assert result.receipt.final is False
    assert result.exit_code != 0


@pytest.mark.parametrize("code", [errno.EACCES, errno.ENOSPC])
def test_a_receipt_that_cannot_be_created_starts_no_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    start, folder = file_start(tmp_path)
    fail_writes(monkeypatch, folder, code, lambda: True)
    result = start(request())
    assert start.engines() == 0, result.lines
    assert len(start.rows("TERMINAL")) == 1
    assert not any("Traceback" in line for line in result.lines)


@pytest.mark.parametrize(
    "from_call", ["resolve_registry_root", "read_log_tail", "read_engine_exit"]
)
def test_a_later_write_that_fails_keeps_supervision_and_the_ledger_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, from_call: str
) -> None:
    script = ModelScriptedTransportScript(log_lines=("one", "two"))
    start, folder = file_start(tmp_path, cfg={"provisioning": PHASES}, script=script)
    fail_writes(
        monkeypatch,
        folder,
        errno.ENOSPC,
        lambda: any(c.startswith(f"host:{from_call}") for c in start.calls),
    )
    result = start(request())
    assert start.engines() == 1, result.lines
    assert len(start.rows("TERMINAL")) == 1
    assert result.receipt.final is False


def test_a_terminal_before_the_claim_and_one_with_two_run_ids_close_nothing(
    tmp_path: Path,
) -> None:
    mine = run_id(run_identity())
    for index, early in enumerate((True, False)):
        folder = tmp_path / str(index)
        folder.mkdir()
        start = Start(folder)
        row = f"2026-11-07T08:00:00Z | TERMINAL | lane={LANE} | ticket={TICKET} | run={mine}"
        if early:
            start.append_line(row)
        else:
            start.transport.on_prepare = lambda s=start, r=row: s.append_line(
                f"{r} | run=other"
            )
        start(request())
        assert len(start.rows("TERMINAL")) == 2
        assert start.rows("STATUS") == []


@pytest.mark.parametrize("assigned_first", [True, False])
def test_each_of_two_attempts_writes_its_own_terminal(
    tmp_path: Path, assigned_first: bool
) -> None:
    start = Start(tmp_path)
    second_run = run_identity(attempt=2)
    first = request()
    second = (
        unassigned(attempt=2) if assigned_first else request(run=second_run, attempt=2)
    )
    if not assigned_first:
        first = unassigned()
    done: list[Any] = []

    def meanwhile() -> None:
        start.transport.on_prepare = lambda: None
        done.append(start(second))

    start.transport.on_prepare = meanwhile
    if not assigned_first:
        start.transport.on_prepare = lambda: None
        read = start.transport.read_engine_exit

        def nested(wanted: Any) -> Any:
            start.transport.read_engine_exit = read
            done.append(start(second))
            return read(wanted)

        start.transport.read_engine_exit = nested
    start(first)
    assert done, "the second attempt did not run inside the first"
    terminals = start.rows("TERMINAL")
    runs = sorted(cell_values(row, "run")[0] for row in terminals)
    assert runs == sorted([first.run_id, second.run_id]), terminals
    assert start.rows("STATUS") == []


def test_two_assigned_attempts_of_one_lane_close_independently(tmp_path: Path) -> None:
    start = Start(tmp_path)
    second = request(run=run_identity(attempt=2), attempt=2)

    def meanwhile() -> None:
        start.transport.on_prepare = lambda: None
        start(second)

    start.transport.on_prepare = meanwhile
    start(request())
    assert len(start.rows("CLAIM")) == 2
    runs = [cell_values(row, "run")[0] for row in start.rows("TERMINAL")]
    assert sorted(runs) == sorted([run_id(run_identity()), second.run_id])


def test_an_unresolved_first_attempt_is_untouched_by_the_second(tmp_path: Path) -> None:
    start, folder = file_start(
        tmp_path, script=ModelScriptedTransportScript(start_state="unresolved")
    )
    start(request())
    path = receipt_path(folder, run_identity())
    before = path.read_bytes()
    start(request(run=run_identity(attempt=2), attempt=2))
    start(unassigned(run_id=run_id(run_identity())))
    start(request(run=run_identity(grant_id="grant-2")))
    assert path.read_bytes() == before


def stored_terminal(runs: list[str]) -> Any:
    def make(sent: str) -> str:
        if not runs:
            return ""
        cells = "".join(f" | run={r}" for r in runs)
        req = next(c for c in sent.split(" | ") if c.startswith("req="))
        return f"2026-11-07T08:00:00Z | TERMINAL | lane={LANE} | ticket={TICKET}{cells} | {req}"

    return make


@pytest.mark.parametrize("road", ["ordinary", "lease"])
@pytest.mark.parametrize("stored", ["other", "none", "two", "matching"])
def test_a_duplicate_close_counts_only_when_this_runs_terminal_is_read(
    tmp_path: Path, road: str, stored: str
) -> None:
    mine = run_id(run_identity())
    runs = {
        "other": ["other-run"],
        "none": [],
        "two": [mine, "other-run"],
        "matching": [mine],
    }[stored]
    start = Start(
        tmp_path,
        cfg={"provisioning": PHASES},
        wrap_ledger=lambda inner, path: DuplicateLedger(
            inner, path, "TERMINAL", stored_terminal(runs)
        ),
    )
    if road == "lease":
        start.executor.before = lambda _kind: setattr(start.clock, "now", LEASE_END)
    result = start(request())
    # This stored row names the run alone. The ordinary close takes it; the close of a start that failed before the
    # launch wants every cell of its own row (claim stamp, host, outcome, checkout), so it stays open there.
    assert result.receipt.final is (stored == "matching" and road == "ordinary"), (
        result.lines
    )
    if road == "ordinary":
        assert after_close(start) is (stored == "matching")
    else:
        assert not after_close(start)


def test_an_unreadable_ledger_after_a_duplicate_close_is_not_final(
    tmp_path: Path,
) -> None:
    class Reader:
        broken = False
        path = tmp_path / "ledger.md"

        def read_text(self) -> str:
            if self.broken:
                raise OSError("unreadable")
            return self.path.read_text(encoding="utf-8")

    reader = Reader()

    def broke(_sent: str) -> str:
        reader.broken = True
        return ""

    start = Start(
        tmp_path,
        cfg={"provisioning": PHASES},
        reader=reader,
        wrap_ledger=lambda inner, path: DuplicateLedger(inner, path, "TERMINAL", broke),
    )
    result = start(request())
    assert result.receipt.final is False
    assert not after_close(start)


def test_a_closeout_cell_with_a_second_run_id_never_reaches_the_ledger(
    tmp_path: Path,
) -> None:
    script = ModelScriptedTransportScript(closeout_cells=("run=another",))
    start = Start(tmp_path, cfg={"provisioning": PHASES}, script=script)
    result = start(request())
    assert [r for r in start.executor.attempts if " | TERMINAL | " in r] == [], (
        result.lines
    )
    assert result.receipt.final is False
    assert not after_close(start)


@pytest.mark.parametrize("grant", ["grant | lane=other", "grant\n| run=x"])
def test_a_delimiter_in_the_grant_id_cannot_add_a_cell(
    tmp_path: Path, grant: str
) -> None:
    start = Start(tmp_path)
    result = start(request(run=run_identity(grant_id=grant)))
    assert start.engines() == 1, result.lines
    (claim,) = start.rows("CLAIM")
    for key in ("lane", "run", "assignment", "req", "ticket"):
        assert len(cell_values(claim, key)) == 1, claim
    assert cell_values(claim, "req") == [str(claim_request_id(LANE, 1))]


@pytest.mark.parametrize(
    ("key", "value"), list(product(["owner", "repo"], [".", "..", "a/b", "a\\b"]))
)
def test_a_repository_part_that_is_a_path_is_refused(
    tmp_path: Path, key: str, value: str
) -> None:
    start = Start(tmp_path)
    wanted = f"{value}/omnimarket" if key == "owner" else f"example-org/{value}"
    run = run_identity(facts=facts(repository=wanted))
    assert_refused(start, start(request(run=run, **{key: value})), "repository")


@pytest.mark.parametrize(
    "brief",
    [
        BRIEF.replace("arm=rsd", "arm=control"),
        BRIEF.replace("arm=rsd | text", "arm=rsd | arm=control | text"),
        BRIEF.replace(f"lane={LANE}", "lane=another"),
    ],
)
def test_the_arm_is_the_one_arm_cell_of_this_lanes_claim_line(
    tmp_path: Path, brief: str
) -> None:
    start = Start(tmp_path)
    assert_refused(start, start(request(run=run_identity(brief), brief=brief)), "arm")


@pytest.mark.parametrize(
    "lines",
    [
        "```\nproves: AC2\n```",
        "~~~\nproves: AC2\n~~~",
        "> proves: AC2",
        "it proves: AC2",
        "proves: AC2 and more",
        "proves: ac2",
    ],
)
def test_criteria_come_only_from_the_lines_that_prove(
    tmp_path: Path, lines: str
) -> None:
    brief = BRIEF.replace("proves: AC2", lines)
    start = Start(tmp_path)
    assert_refused(
        start, start(request(run=run_identity(brief), brief=brief)), "criteria"
    )


@pytest.mark.parametrize(
    "lines",
    [
        "proves: AC2",
        "- proves: AC2, AC3",
        "  * Proves: AC3 AC2",
        "proves: AC2\nproves: AC4, AC2",
    ],
)
def test_the_criteria_are_the_ones_the_queue_intake_reads(
    tmp_path: Path, lines: str
) -> None:
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
        delivers_of,
    )

    brief = BRIEF.replace("proves: AC2", lines)
    run = run_identity(brief, facts=facts(brief, criteria=list(delivers_of(brief))))
    start = Start(tmp_path)
    result = start(request(run=run, brief=brief))
    assert result.outcome.value == "ended", result.lines


def test_the_reducers_own_comparison_of_criteria_is_unchanged() -> None:
    from omnimarket.nodes.node_placer_row_reducer.handlers.handler_placer_row_reducer import (
        field_answer,
    )
    from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
        AssignmentFacts,
        Reason,
    )

    kept = AssignmentFacts.model_validate(facts(criteria=["AC2", "AC3"]))
    given = AssignmentFacts.model_validate(facts(criteria=["AC3", "AC2", "AC2"]))
    reason, field = field_answer(kept, given, False, Reason.APPLIED)
    assert (reason.value, field.value) == ("wrong_identity", "criteria")


def test_the_missing_part_is_the_one_the_reducer_names() -> None:
    from omnimarket.nodes.node_placer_row_reducer.handlers.handler_placer_row_reducer import (
        first_missing_field,
    )
    from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_assignment import (
        HandlerRemoteLaneAssignment,
    )
    from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_assignment import (
        ModelStartJudgement,
    )

    whole = facts()
    for absent in product([False, True], repeat=len(whole)):
        if not any(absent):
            continue
        given = {
            k: (None if gone else v)
            for (k, v), gone in zip(whole.items(), absent, strict=True)
        }
        judged = ModelStartJudgement.model_validate(
            {
                "run": run_identity(facts=given),
                "real": {},
                "now": "2026-11-07T08:00:00+00:00",
                "lease_ends_at": "2026-11-07T08:10:00+00:00",
            }
        )
        named = HandlerRemoteLaneAssignment().handle(judged).refused_field
        kept = run_identity(facts=given)["facts"]
        from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
            AssignmentFacts,
        )

        expected = first_missing_field(AssignmentFacts.model_validate(kept))
        assert named is not None, json.dumps(given)
        assert named.value == expected.value, json.dumps(given)


def judged(**changes: Any) -> Any:
    """The node's own decision entry, asked once."""
    from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_assignment import (
        HandlerRemoteLaneAssignment,
    )
    from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_assignment import (
        ModelStartJudgement,
    )

    real = {k: v for k, v in facts().items() if k != "host"} | {"attempt": 1}
    values = {
        "run": run_identity(),
        "real": real,
        "host": "host-a",
        "now": "2026-11-07T08:00:00+00:00",
        "lease_ends_at": "2026-11-07T08:10:00+00:00",
    } | changes
    named = (
        HandlerRemoteLaneAssignment()
        .handle(ModelStartJudgement.model_validate(values))
        .refused_field
    )
    return None if named is None else named.value


def test_the_host_stands_behind_every_real_fact_in_the_one_order() -> None:
    other_host = run_identity(facts=facts(host="host-b"))
    real = {k: v for k, v in facts().items() if k != "host"} | {"attempt": 2}
    assert judged() is None
    assert judged(run=other_host) == "host"
    assert judged(run=other_host, real=real) == "attempt"
    assert judged(run=other_host, host=None) is None


@pytest.mark.parametrize("bare", ["omnimarket", "example-org/..", "a/b/c"])
def test_a_malformed_repository_is_missing_even_when_both_sides_agree(
    bare: str,
) -> None:
    real = {k: v for k, v in facts().items() if k != "host"} | {
        "attempt": 1,
        "repository": bare,
    }
    assert (
        judged(run=run_identity(facts=facts(repository=bare)), real=real)
        == "repository"
    )


def test_a_malformed_repository_is_named_before_a_missing_commit(
    tmp_path: Path,
) -> None:
    start = Start(tmp_path)
    run = run_identity(facts=facts(repository="omnimarket", commit=None))
    assert_refused(start, start(request(run=run)), "repository")


@pytest.mark.parametrize("arm", ["rsd", "control"])
def test_two_arms_that_differ_name_the_arm_whichever_the_assignment_says(
    tmp_path: Path, arm: str
) -> None:
    brief = BRIEF.replace("arm=rsd | text", "arm=rsd | arm=control | text")
    start = Start(tmp_path)
    run = run_identity(brief, facts=facts(brief, arm=arm))
    assert_refused(start, start(request(run=run, brief=brief)), "arm")


def test_our_grant_with_a_trailing_space_is_not_the_grant_without(
    tmp_path: Path,
) -> None:
    start = Start(tmp_path)
    start.append_line(claim_line([identity_digest(run_identity(grant_id="grant-1"))]))
    result = start(request(run=run_identity(grant_id="grant-1 ")))
    assert result.outcome.value == "claim-refused", result.lines
    assert start.engines() == 0
