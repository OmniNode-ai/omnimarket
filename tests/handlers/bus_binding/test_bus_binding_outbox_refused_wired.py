# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The outbox replay settles a ledger guard's refusal in code when its cause is gone (OMN-21959).

The two open rows of class ``bus-binding-outbox-refused`` read on 2026-11-02 at 06:33Z belong to lane
codex-integration-pass-2026-11-02 (requests 59946863 and 01677536): the friction guard refused a TERMINAL, and
the FRICTION row (06:32:47Z) and the TERMINAL (06:32:48Z) were then appended to the ledger. The scenario
replays them through the running replay path with the ports bound as the contract names them. The full request
ids, the refused bodies and the full refusal message are built for the scenario from that evidence (the
recorded message is elided in the evidence); they are not recorded bodies.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.bus_binding import outbox, recovery, select
from omnimarket.handlers.bus_binding.guard_port_types import GuardPorts
from omnimarket.handlers.bus_binding.guard_ports import (
    LANE_ROWS_READER,
    LANE_ROWS_WINDOW_HOURS,
    local_guard_ports,
)
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_queue,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionQueueRequest,
)
from tests.helpers.fake_ledger_rows import FakeLedgerRows
from tests.unit.bus_binding.test_bus_binding_fallback import LANE, _Switch
from tests.unit.bus_binding.test_bus_binding_fallback import (
    workspace as workspace,
)

pytestmark = pytest.mark.unit

WRITER = "codex-integration-pass-2026-11-02"
REQUESTS = (
    uuid.UUID("59946863-0000-4000-8000-000000000001"),
    uuid.UUID("01677536-0000-4000-8000-000000000002"),
)
CLAIM = f"2026-11-02T06:01:10Z | CLAIM | lane={WRITER} | ticket=OMN-17427 | actor=codex | worktree=none | integration pass"
FRICTION = f"2026-11-02T06:32:47Z | FRICTION | lane={WRITER} | existing=OMN-17427 | cost=~5 lane-minutes | ledger broker unreachable"
TERMINAL = f"2026-11-02T06:32:48Z | TERMINAL | lane={WRITER} | ticket=OMN-17427 | outcome=done | friction=ledger broker unreachable | delegated=0"
REFUSAL = (
    "ledger_lock: OMN-18274 friction guard rejected append: TERMINAL row asserts friction "
    "but no FRICTION row for the lane exists"
)
NOW = datetime(2026, 11, 2, 6, 33, tzinfo=UTC)


def _request(request_id: uuid.UUID) -> ModelWorkLedgerAppendRequest:
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"{TERMINAL} | req={request_id}",
        requested_by_lane=WRITER,
        requesting_host="h200",
        requested_at=NOW,
    )


async def _refuse(
    request: ModelWorkLedgerAppendRequest,
) -> ModelWorkLedgerAppendReceipt:
    return ModelWorkLedgerAppendReceipt(
        request_id=request.request_id,
        status=EnumWorkLedgerAppendStatus.REFUSED,
        exit_code=65,
        message=REFUSAL,
        ledger_lines=[],
        ledger_host="h200",
        duration_ms=3,
    )


def _open(state: Path) -> list[dict[str, object]]:
    rows = (
        create_handler_exception_queue()
        .handle(ModelExceptionQueueRequest(state / "exception-queue", "orchestrator"))
        .rows
    )
    return [r for r in rows if r["cls"] == recovery.REFUSED_CLASS]


def _ports(root: Path, state: Path, rows: list[str]) -> GuardPorts:
    """The actor's ports with the ledger answered through the bus reader, as the 2026-11-02 split left it."""
    ports = local_guard_ports(
        state,
        env={"OMNI_HOME": str(root)},
        ledger_reader=FakeLedgerRows(
            ["2026-11-02T15:00:00Z | STATUS | lane=other | unrelated", *rows]
        ),
    )
    assert ports is not None
    return ports


async def _replay(workspace: Path, state: Path, *, guard: GuardPorts | None) -> None:
    switch = _Switch()
    switch.up = True
    async with select.open_bound_bus(
        bus="kafka",
        lane=LANE,
        kafka_bootstrap=None,
        workspace_root=workspace,
        state_dir=state,
        open_bus=switch,
        announce=lambda _: None,
        pending_outbox=lambda: outbox.pending_count(state),
    ) as bound:
        await select.replay_outbox(bound, state, _refuse, guard=guard)


async def test_the_replay_settles_the_two_recorded_rows_and_appends_nothing(
    workspace: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    for request_id in REQUESTS:
        outbox.queue_request(state, _request(request_id))
    # 06:33Z: the replay finds both refused while the ledger holds only the CLAIM; the cause stands, so both
    # are reported once, as they were.
    ports = _ports(tmp_path, state, [CLAIM])
    await _replay(workspace, state, guard=ports)
    assert sorted(str(r["key"]) for r in _open(state)) == sorted(
        f"lane={WRITER} request={r}" for r in REQUESTS
    )
    # Later the FRICTION row and the TERMINAL land in the ledger. The next replay settles both rows in code,
    # appends nothing a second time and emits nothing.
    ports = _ports(tmp_path, state, [CLAIM, FRICTION, TERMINAL])
    await _replay(workspace, state, guard=ports)
    assert _open(state) == []
    assert outbox.pending_count(state) == 0


async def test_a_refusal_whose_cause_is_gone_is_never_emitted(
    workspace: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    outbox.queue_request(state, _request(REQUESTS[0]))
    ports = _ports(tmp_path, state, [CLAIM, FRICTION, TERMINAL])
    await _replay(workspace, state, guard=ports)
    assert _open(state) == []
    kept = list((outbox.outbox_dir(state) / outbox.REFUSED_DIRNAME).glob("*.json"))
    assert len(kept) == 1
    assert "already holds every row" in kept[0].read_text(encoding="utf-8")


async def test_a_cause_that_stands_is_emitted_once_and_not_again(
    workspace: Path, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    outbox.queue_request(state, _request(REQUESTS[0]))
    ports = _ports(tmp_path, state, [CLAIM])
    await _replay(workspace, state, guard=ports)
    first = _open(state)
    await _replay(workspace, state, guard=ports)
    assert _open(state) == first
    assert len(first) == 1
    assert outbox.pending_count(state) == 0


async def test_a_friction_row_that_landed_alone_requeues_the_terminal(
    workspace: Path, tmp_path: Path
) -> None:
    """The cause is made good but the TERMINAL is still lost: it is queued again, as a new request."""
    state = tmp_path / "state"
    outbox.queue_request(state, _request(REQUESTS[0]))
    ports = _ports(tmp_path, state, [CLAIM])
    await _replay(workspace, state, guard=ports)
    ports = _ports(tmp_path, state, [CLAIM, FRICTION])
    await _replay(workspace, state, guard=ports)
    assert _open(state) == []
    queued = outbox.pending(state)
    assert [q.rows for _, q in queued] == [
        f"{TERMINAL} | req={queued[0][1].request_id}"
    ]
    assert queued[0][1].request_id != REQUESTS[0]
    assert queued[0][1].requested_by_lane == WRITER


async def test_an_unreadable_ledger_never_settles_a_refusal(
    workspace: Path, tmp_path: Path
) -> None:
    """The ledger cannot be read: the cause is unknown, so the case is reported as it was and nothing is appended."""
    state = tmp_path / "state"
    for request_id in REQUESTS:
        outbox.queue_request(state, _request(request_id))
    reader = FakeLedgerRows(
        [CLAIM, FRICTION, TERMINAL], error="reader exited 69: bus unreachable"
    )
    ports = local_guard_ports(
        state, env={"OMNI_HOME": str(tmp_path)}, ledger_reader=reader
    )
    assert ports is not None
    await _replay(workspace, state, guard=ports)
    assert sorted(str(r["key"]) for r in _open(state)) == sorted(
        f"lane={WRITER} request={r}" for r in REQUESTS
    )
    assert outbox.pending_count(state) == 0
    assert reader.calls
    kept = list((outbox.outbox_dir(state) / outbox.REFUSED_DIRNAME).glob("*.json"))
    assert len(kept) == 2
    assert all("settled" not in k.read_text(encoding="utf-8") for k in kept)


def test_the_lane_rows_come_from_the_named_reader_and_window_only(
    tmp_path: Path,
) -> None:
    reader = FakeLedgerRows(
        [CLAIM, FRICTION, TERMINAL, "2026-11-02T15:00:00Z | STATUS | lane=other | x"]
    )
    ports = local_guard_ports(tmp_path, env={}, ledger_reader=reader)
    assert ports is not None
    assert list(ports.lane_rows(WRITER)) == [CLAIM, FRICTION, TERMINAL]
    assert list(ports.lane_rows(WRITER)) == [CLAIM, FRICTION, TERMINAL]
    assert list(ports.lane_rows("other")) == [
        "2026-11-02T15:00:00Z | STATUS | lane=other | x"
    ]
    # Each lane's rows are one read narrowed to that lane, read once (OMN-27896): the week of every lane's rows
    # was about 150 pages of 1000 rows in the query node's window lane, for the rows of one or two lanes.
    assert reader.calls == [
        (LANE_ROWS_READER, LANE_ROWS_WINDOW_HOURS, ()),
        (LANE_ROWS_READER, LANE_ROWS_WINDOW_HOURS, ()),
    ]
    assert reader.lanes_asked == [(WRITER,), ("other",)]
    assert LANE_ROWS_READER == "bus-binding-guard-lane-rows"
    assert LANE_ROWS_WINDOW_HOURS == 168


def test_the_contract_names_no_ledger_file() -> None:
    from omnimarket.handlers.bus_binding.guard_ports import settlement_policy

    assert settlement_policy() == {"worktree_root_env": "OMNI_HOME"}


def test_the_actor_does_not_append_a_terminal_the_ledger_already_holds(
    tmp_path: Path,
) -> None:
    """Before this change the actor saw the FRICTION row and appended the landed TERMINAL a second time."""
    from omnimarket.handlers.bus_binding.guard_refusal import settle_guard_refusals

    state = tmp_path / "state"
    refused = outbox.outbox_dir(state) / outbox.REFUSED_DIRNAME
    refused.mkdir(parents=True)
    for n, request_id in enumerate(REQUESTS):
        path = refused / f"{n:020d}_{request_id}.json"
        path.write_text(
            _request(request_id)
            .model_dump_json()
            .replace(
                '"requested_at"',
                '"refusal":{"message":"'
                + REFUSAL
                + '","exit_code":65,"ledger_host":"h200"},"requested_at"',
            ),
            encoding="utf-8",
        )
    recovery.report_refused_to_writers(state, NOW)
    assert len(_open(state)) == 2
    appended: list[str] = []
    ledger = [CLAIM, FRICTION, TERMINAL]
    ports = GuardPorts(
        lane_rows=lambda lane: ledger if lane == WRITER else [],
        refused_rows=lambda path: Path(path).read_text(encoding="utf-8"),
        path_exists=lambda _: True,
        append=lambda rows: appended.append(rows) is None,
    )
    results = settle_guard_refusals(state, ports, now=NOW)
    assert [r.resolved for r in results] == [True, True]
    assert appended == []
    assert _open(state) == []
