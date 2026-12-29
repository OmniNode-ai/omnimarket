# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deterministic checkpoint and result effects; no model used for filesystem relays."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from omnimarket.handlers.ledger_rows_via_node import (
    MAX_WINDOW_HOURS,
    read_ledger_rows_via_node,
    window_hours_covering,
)
from omnimarket.nodes.node_hourly_tick_effect.handlers.comment_precheck import (
    read_new_comments,
)
from omnimarket.nodes.node_hourly_tick_effect.handlers.ledger_tick_store import (
    STORE_LOOKBACK_HOURS,
    LedgerTickStore,
    is_tick_row,
)
from omnimarket.nodes.node_hourly_tick_effect.handlers.unread_queue import (
    queue_unread_readings,
)
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelHourlyTickRequest,
    ModelHourlyTickResult,
    ModelNewComments,
    ModelPreparedTick,
    ModelSweepRequest,
    ModelSweepResult,
    ModelTickState,
    ModelTickUnreadReading,
    ModelTickUnreadRequest,
    ModelTickUnreadResult,
)

HELD_CLASS_ORDER = (
    "floor_refused",
    "truncated",
    "unsourced",
    "no_consumer",
    "transport",
    "timeout",
)
LEDGER_READER = "hourly-tick"
LedgerRowsRead = Callable[[str, int], Sequence[str]]
NewCommentsRead = Callable[[str, Path], ModelNewComments]
UnreadQueue = Callable[[ModelTickUnreadRequest], ModelTickUnreadResult]
TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
FIRE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def prepared_result_path(root: Path, fire_id: str) -> Path:
    """Where the prepare command keeps the result it printed, keyed by the fire."""
    if not FIRE_ID.fullmatch(fire_id):
        raise ValueError("hourly-tick: record needs a valid fire id")
    return root / ".onex_state/hourly-tick/fires" / f"{fire_id}.prepared.json"


def build_record_request(
    prepared: ModelHourlyTickResult, sweep_text: str, fire_id: str
) -> ModelHourlyTickRequest:
    """The record request, built from the prepare result and the sweep return, never retyped.

    State, tail, facts, task type and correlation id come from the prepared result; the sweep
    fields come from the sweep return. A sweep return is a JSON object with a boolean `failed`
    (the sweep sets it on every return), so a stray file is refused and never recorded as n/a
    counts. The record validator is not loosened: the request it gets here is exactly the
    prepared state.
    """
    if prepared.phase != "prepared" or prepared.sweep_request is None:
        raise ValueError("hourly-tick: the prepared result awaits no sweep")
    try:
        raw = json.loads(sweep_text)
    except json.JSONDecodeError as error:
        raise ValueError(f"hourly-tick: sweep return is not JSON: {error}") from error
    if not isinstance(raw, dict) or not isinstance(raw.get("failed"), bool):
        raise ValueError(
            "hourly-tick: sweep return is not an object with a boolean failed"
        )
    return ModelHourlyTickRequest(
        operation="record",
        correlation_id=prepared.correlation_id,
        fire_id=fire_id,
        state=prepared.state,
        facts=prepared.sweep_request.facts,
        task_type=prepared.sweep_request.task_type,
        sweep=ModelSweepResult.model_validate(raw),
    )


def checkpoint_line(p: ModelTickState) -> str:
    return (
        f"- {p.now} 60m checkpoint: ledger rows since {p.prev}: {p.rows}; "
        f"TERMINAL {p.terminal} [{p.lanes}]; sweep since={p.sweep_since}"
    )


def tick_outcome(sweep: ModelSweepResult | None) -> dict[str, str | None]:
    if sweep is not None and sweep.failed:
        return {"phase": "degraded", "class": sweep.error_class or "unclassified"}
    if sweep is None or not (sweep.needing and sweep.accepted == 0):
        return {"phase": "completed", "class": None}
    counts = sweep.held_by_class or {}
    best = max(HELD_CLASS_ORDER, key=lambda c: counts.get(c, 0))
    return {
        "phase": "degraded",
        "class": best if counts.get(best, 0) > 0 else "unclassified",
    }


def completion_line(
    p: ModelTickState, sweep: ModelSweepResult | None, run_id: str
) -> str:
    outcome = tick_outcome(sweep)
    counts = (
        f"FAILED error_class={outcome['class']}"
        if sweep is not None and sweep.failed
        else ", ".join(
            f"{field} {value if value is not None else 'n/a'}"
            for field in ("collected", "needing", "accepted", "held")
            for value in [getattr(sweep, field) if sweep is not None else None]
        )
    )
    phase = f"phase={outcome['phase']}" + (
        f" class={outcome['class']}" if outcome["class"] else ""
    )
    drafts = sweep.linear_file if sweep is not None and sweep.linear_file else "none"
    return (
        f"- {p.now} hourly-tick run={run_id or 'unrecorded'}: checkpoint rows {p.rows} / "
        f"TERMINAL {p.terminal}; sweep since={p.sweep_since} {counts}, {phase}; drafts {drafts}; "
        "NOT POSTED (per-message operator approval required)"
    )


def result_payload(fire_id: str, sweep: ModelSweepResult | None) -> dict[str, object]:
    return {
        "fire_id": fire_id,
        "workflow": "hourly-tick",
        **tick_outcome(sweep),
        **{
            field: getattr(sweep, field) if sweep is not None else None
            for field in ("needing", "accepted", "held", "held_by_class")
        },
    }


def facts_from_tail(tail: list[str], limit: int) -> str:
    lines = [line for line in tail if line.strip()][-limit:]
    if not lines:
        raise ValueError("hourly-tick: no facts supplied and checkpoint tail is empty")
    return "\n".join(
        [
            "Ground-truth facts, derived from the most recent orchestration "
            "checkpoint lines, oldest first.",
            "Each line is a timestamped statement of what a lane reported "
            "or what the operator ruled.",
            "Cite only what appears below. Anything not here is not a fact you may state.",
            "",
            *[line if line.startswith("- ") else f"- {line}" for line in lines],
        ]
    )


class TickReadings:
    """Each reading the tick takes: the refusal of every one it could not take, and the ledger rows it did."""

    def __init__(self) -> None:
        self.unread: dict[str, str] = {}
        self.ledger_rows: tuple[str, ...] = ()
        self._first: Exception | None = None

    def note(self, name: str, cause: str) -> None:
        self.unread.setdefault(name, cause)

    def take[T](self, name: str, read: Callable[[], T]) -> T | None:
        try:
            return read()
        except Exception as error:  # every refusal is named; the first one is raised
            self.note(name, str(error) or type(error).__name__)
            self._first = self._first or error
            return None

    def refuse_if_unread(self) -> None:
        """Raise the first refused reading's own error."""
        if self._first is not None:
            raise self._first


def probe_ledger(
    request: ModelHourlyTickRequest,
    read_rows: LedgerRowsRead | None = None,
    readings: TickReadings | None = None,
) -> tuple[ModelTickState, LedgerTickStore]:
    """The window, read from ledger rows alone; a host that never ticked reads one hour back."""
    now = request.now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    read = read_rows or read_ledger_rows_via_node
    readings = readings or TickReadings()

    def ledger_rows() -> tuple[list[str], list[str]]:
        rows = list(read(LEDGER_READER, STORE_LOOKBACK_HOURS))
        stamped = [x for x in rows if len(x) >= 20 and TS.fullmatch(x[:20])]
        if not stamped:
            raise ValueError("hourly-tick: the ledger read returned no rows")
        return rows, stamped

    taken = readings.take("ledger rows", ledger_rows)
    readings.refuse_if_unread()
    assert taken is not None
    ledger, timestamped = taken
    readings.ledger_rows = tuple(ledger)
    store = LedgerTickStore(ledger)
    if refused := store.unreadable_pointer():
        readings.note("sweep pointer", refused)
    first = (
        datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ") - timedelta(hours=1)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = store.last_checkpoint() or first
    since = store.sweep_pointer() or prev
    # The tick's own rows are its state, not the window's work: the file store never counted them.
    work = [line for line in timestamped if not is_tick_row(line)]
    rows = [line for line in work if prev < line[:20] <= now]
    terminal = [line for line in rows if "| TERMINAL |" in line]
    lanes: set[str] = set()
    for line in terminal:
        for field in line.split("|"):
            if match := re.match(r"^lane=[A-Za-z0-9_.:-]+", field.strip()):
                lanes.add(match.group())
                break
    recent = [line for line in work if line[:20] <= now][-request.tail_lines :]
    state = ModelTickState(
        now=now,
        prev=prev,
        sweep_since=since,
        rows=len(rows),
        terminal=len(terminal),
        lanes=",".join(sorted(lanes)),
        ledger_total=sum(
            bool(re.match(r"^\d{4}-\d{2}-\d{2}T", line)) for line in ledger
        ),
        tail=[line.strip()[:400] for line in recent],
    )
    return state, store


def probe(
    root: Path,
    request: ModelHourlyTickRequest,
    read_rows: LedgerRowsRead | None = None,
    readings: TickReadings | None = None,
) -> ModelTickState:
    readings = readings or TickReadings()

    def checkpoint() -> tuple[list[str], str]:
        lines = (root / request.checkpoint_file).read_text().splitlines()
        found = [
            m.group(1)
            for line in lines
            if (m := re.match(r"^- ([0-9T:Z-]*) 60m checkpoint:", line))
        ]
        if not found:
            raise ValueError("hourly-tick: probe field PREV is not an ISO-Z timestamp")
        return lines, found[-1]

    def pointer() -> str:
        value = "".join((root / request.sweep_state_file).read_text().split())
        if not TS.fullmatch(value):
            raise ValueError(
                "hourly-tick: probe field SWEEP_SINCE is not an ISO-Z timestamp"
            )
        return value

    checked = readings.take("checkpoint window start", checkpoint)
    since = readings.take("sweep pointer", pointer)
    now = request.now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    # The window's rows come over the bus from the work ledger reader node, never from the ledger file.
    wall_now = datetime.now(UTC)

    def ledger_rows() -> tuple[list[str], list[str]]:
        hours = STORE_LOOKBACK_HOURS
        if checked is not None:
            start = datetime.strptime(checked[1], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=UTC
            )
            if request.now is None and wall_now - start > timedelta(
                hours=MAX_WINDOW_HOURS
            ):
                raise ValueError(
                    f"hourly-tick: the last checkpoint {checked[1]} is older than the {MAX_WINDOW_HOURS} hour ledger read window"
                )
            hours = window_hours_covering(start, wall_now)
        read = read_rows or read_ledger_rows_via_node
        rows = list(read(LEDGER_READER, hours))
        stamped = [x for x in rows if len(x) >= 20 and TS.fullmatch(x[:20])]
        if not stamped:
            raise ValueError("hourly-tick: the ledger read returned no rows")
        return rows, stamped

    taken = readings.take("ledger rows", ledger_rows)
    if taken is not None:
        readings.ledger_rows = tuple(taken[0])
    readings.refuse_if_unread()
    assert checked is not None
    assert since is not None
    assert taken is not None
    tail, prev = checked
    ledger, timestamped = taken
    rows = [line for line in timestamped if prev < line[:20] <= now]
    terminal = [line for line in rows if "| TERMINAL |" in line]
    lanes: set[str] = set()
    for line in terminal:
        for field in line.split("|"):
            if match := re.match(r"^lane=[A-Za-z0-9_.:-]+", field.strip()):
                lanes.add(match.group())
                break
    return ModelTickState(
        now=now,
        prev=prev,
        sweep_since=since,
        rows=len(rows),
        terminal=len(terminal),
        lanes=",".join(sorted(lanes)),
        ledger_total=sum(
            bool(re.match(r"^\d{4}-\d{2}-\d{2}T", line)) for line in ledger
        ),
        tail=[line.strip() for line in tail[-request.tail_lines :] if line.strip()],
    )


def append_readback(path: Path, line: str) -> str:
    with path.open("a") as f:
        f.write(line + "\n")
    readback = path.read_text().splitlines()[-1]
    if readback != line:
        raise OSError("hourly-tick: append readback differs")
    return f"READBACK: {readback}"


def write_pointer(path: Path, value: str) -> str:
    path.write_text(value + "\n")
    return f"READBACK: {path.read_text().strip()}"


class HandlerHourlyTick:
    """Definition-B effect core, dispatched by the shared runtime adapter.

    prepare first reads the new comments through the ticketing node and asks for no
    sweep when none lacks the actor line (OMN-28386).
    prepare writes the checkpoint before returning the sweep input; record consumes
    that exact state and the sweep return, writing the completion and atomic fire
    result. The sweep pointer moves only when the window was read: a skipped sweep
    moves it in prepare, a sweep whose Linear read did not fail moves it in record,
    and a failed read leaves it so the next tick reads the hour again (OMN-20047).
    The unconverted sweep is invoked by the host caller.
    """

    def __init__(
        self,
        read_rows: LedgerRowsRead | None = None,
        read_comments: NewCommentsRead | None = None,
        unread_queue: UnreadQueue | None = None,
    ) -> None:
        self.read_rows = read_rows
        self.read_comments = read_comments
        self.unread_queue = unread_queue

    async def queue_unread(
        self,
        root: Path,
        request: ModelHourlyTickRequest,
        readings: TickReadings,
    ) -> str | None:
        """Send the unread request and store its repair line; the readback names what happened.

        A repair worker already claimed is found in the work ledger, read here over the tick's lookback: the
        record step reads no ledger rows of its own, and a files prepare reads only back to its checkpoint.
        A repair that cannot be queued is named beside the tick's own result and never replaces it.
        """
        if not readings.unread or request.dry_run:
            return None
        send = self.unread_queue or queue_unread_readings
        read = self.read_rows or read_ledger_rows_via_node
        claim_rows: tuple[str, ...] = ()
        try:
            claim_rows = tuple(
                await asyncio.to_thread(read, LEDGER_READER, STORE_LOOKBACK_HOURS)
            )
        except Exception as error:  # named with the rest; the repair is still queued
            readings.note("ledger rows", str(error) or type(error).__name__)
        try:
            queued = await asyncio.to_thread(
                send,
                ModelTickUnreadRequest(
                    now=request.now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    readings=tuple(
                        ModelTickUnreadReading(name=name, cause=cause)
                        for name, cause in readings.unread.items()
                    ),
                    ledger_rows=(*readings.ledger_rows, *claim_rows),
                    registry_root=root,
                    state_root=root
                    / ".onex_state/hourly-tick"
                    / str(request.correlation_id)
                    / "unread",
                ),
            )
        except Exception as error:  # the queue or bus is one more thing named
            readback = f"QUEUE-FAILED: {type(error).__name__}: {error}"
        else:
            readback = f"QUEUE-{queued.outcome.upper()}: {queued.lane} {queued.refusal}".strip()
        sys.stderr.write(
            f"hourly-tick: unread {', '.join(readings.unread)}; {readback}\n"
        )
        return readback

    async def handle(self, request: ModelHourlyTickRequest) -> ModelHourlyTickResult:
        env_root = os.environ.get("OMNI_HOME")
        root = request.registry_root or (Path(env_root) if env_root else None)
        if root is None:
            raise ValueError("hourly-tick: set OMNI_HOME")
        readbacks: dict[str, str | None] = dict.fromkeys(
            ("checkpoint", "pointer", "completion", "result")
        )
        store: LedgerTickStore | None = None
        readings = TickReadings()
        snapshot_path = (
            root / ".onex_state/hourly-tick/prepared" / f"{request.correlation_id}.json"
        )
        if request.operation == "record":
            if not snapshot_path.is_file():
                raise ValueError(
                    "hourly-tick: no node-owned prepared state for this correlation"
                )
            prepared = ModelPreparedTick.model_validate_json(snapshot_path.read_text())
            if (
                request.state != prepared.state
                or request.fire_id != prepared.request.fire_id
            ):
                raise ValueError(
                    "hourly-tick: caller changed the prepared state or fire id"
                )
            sweep = request.sweep
            request = prepared.request.model_copy(
                update={"operation": "record", "sweep": sweep}
            )
            readbacks.update(prepared.readbacks)
            state = prepared.state
            if request.state_store == "ledger":
                store = LedgerTickStore([])
        else:
            try:
                if request.state_store == "ledger":
                    state, store = probe_ledger(request, self.read_rows, readings)
                else:
                    state = probe(root, request, self.read_rows, readings)
            except Exception:
                await self.queue_unread(root, request, readings)
                raise
        if state is None:
            raise ValueError("hourly-tick: record requires prepared state")
        facts = request.facts or facts_from_tail(state.tail, request.tail_lines)
        skipped = request.skip_sweep or request.dry_run
        sweep_result = request.sweep
        new_comments = None
        if request.operation == "prepare" and not skipped:
            # OMN-28386: read before any write, so a failed read leaves the hour unread.
            read = self.read_comments or read_new_comments
            since = state.sweep_since
            new_comments = readings.take("new comments", lambda: read(since, root))
            if new_comments is None:
                await self.queue_unread(root, request, readings)
                readings.refuse_if_unread()
            assert new_comments is not None
            if new_comments.nothing_to_act_on:
                skipped = True
                sweep_result = ModelSweepResult(
                    collected=new_comments.total, needing=0, accepted=0, held=0
                )
        if request.operation == "record" and sweep_result and sweep_result.failed:
            readings.note(
                "sweep",
                f"the sweep failed: error_class={sweep_result.error_class or 'unclassified'}",
            )
        if repair := await self.queue_unread(root, request, readings):
            readbacks["repair"] = repair
        if request.operation == "prepare" and not request.dry_run:
            if store is not None:
                line = checkpoint_line(state)
                readbacks["checkpoint"] = (
                    f"LEDGER-ROW: {store.record_checkpoint(state.now, line, state.sweep_since)}"
                )
                if skipped:
                    readbacks["pointer"] = (
                        f"LEDGER-ROW: {store.record_pointer(state.now)}"
                    )
            else:
                readbacks["checkpoint"] = append_readback(
                    root / request.checkpoint_file, checkpoint_line(state)
                )
                if skipped:
                    readbacks["pointer"] = write_pointer(
                        root / request.sweep_state_file, state.now
                    )
            snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_snapshot = snapshot_path.with_suffix(".json.tmp")
            temporary_snapshot.write_text(
                ModelPreparedTick(
                    request=request, state=state, readbacks=readbacks
                ).model_dump_json()
                + "\n"
            )
            temporary_snapshot.replace(snapshot_path)
        sweep_request = (
            ModelSweepRequest(
                since=state.sweep_since, facts=facts, task_type=request.task_type
            )
            if request.operation == "prepare" and not skipped
            else None
        )
        done = ""
        phase: Literal["prepared", "completed", "degraded"] = "prepared"
        outcome = tick_outcome(sweep_result)
        if request.operation == "record" or skipped:
            done = completion_line(
                state, sweep_result, request.run_id or request.fire_id
            )
            phase = "degraded" if outcome["phase"] == "degraded" else "completed"
            if not request.dry_run:
                failed_read = request.sweep is not None and request.sweep.failed
                if request.operation == "record" and store is not None:
                    readbacks["pointer"] = (
                        f"READBACK: {state.sweep_since}"
                        if failed_read
                        else f"LEDGER-ROW: {store.record_pointer(state.now)}"
                    )
                elif request.operation == "record":
                    pointer = root / request.sweep_state_file
                    readbacks["pointer"] = (
                        f"READBACK: {pointer.read_text().strip()}"
                        if failed_read
                        else write_pointer(pointer, state.now)
                    )
                if store is not None:
                    readbacks["completion"] = (
                        f"LEDGER-ROW: {store.record_completion(state.now, done)}"
                    )
                else:
                    readbacks["completion"] = append_readback(
                        root / request.checkpoint_file, done
                    )
                if request.fire_id:
                    directory = root / ".onex_state/morning-workflows/results"
                    directory.mkdir(parents=True, exist_ok=True)
                    path = directory / f"{request.fire_id}.json"
                    temporary = path.with_suffix(".json.tmp")
                    temporary.write_text(
                        json.dumps(
                            result_payload(request.fire_id, sweep_result),
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
                    temporary.replace(path)
                    readbacks["result"] = f"READBACK: {path.read_text().strip()}"
        return ModelHourlyTickResult(
            correlation_id=request.correlation_id,
            state=state,
            checkpoint_line=checkpoint_line(state),
            completion_line=done,
            window={"from": state.prev, "to": state.now},
            sweep_since=state.sweep_since,
            ledger_rows=state.rows,
            terminal_rows=state.terminal,
            terminal_lanes=state.lanes,
            ledger_total_control=state.ledger_total,
            facts_source="caller-supplied"
            if request.facts
            else f"derived from the last {request.tail_lines} checkpoint lines",
            dry_run=request.dry_run,
            sweep_skipped=skipped,
            sweep_request=sweep_request,
            new_comments=new_comments,
            sweep=sweep_result,
            phase=phase,
            degraded=phase == "degraded",
            held_class=outcome["class"],
            readbacks=readbacks,
        )
