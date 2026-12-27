# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-fill unit's entry: one fill pass with no model in the loop (OMN-24419).

    python -m omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick --omni-home <root> --state-dir <dir>

One pass reads the unit's overlay (node_lab_fill_effect), the lane host pool snapshot the pool writer keeps
(the free slots per host), and the work the overlay's ``work_sources`` declare, read live in goal order (the integration
ledger's NOT RUNNING lines, the red pull requests of the PR watcher, the open tickets of the Linear snapshot);
runs the select step on the bus ledger reader's rows
(select_entry) and, only when that read was ok, the whole tick (tick_entry) with the select step's holds.
Every input that is stale, unreadable or not moved ends the pass with a typed REFUSED line and a non-zero
exit before any lane is launched; no input is ever replaced by an older file.

A refusal for an input that is absent, stale or unreadable writes ``MISSING <source> age=<seconds|absent|unknown> bound=<seconds|unknown>`` first,
naming the source, then the REFUSED line (OMN-26376).

A refused pass also writes the refusing source and the reason into ``last-run.json`` with ``consecutive_refused``, the count of
refused passes in a row; the third in a row opens the host alarm (``alarm-open.json`` beside it, loud ALARM line on stderr), and
a pass that runs closes it.

Exit 0: the tick ran (what it placed is read from its own line). Exit 69: an input was unavailable, nothing
was launched. Exit 78: an overlay could not be loaded. Exit 2 or 3: the tick or select entry's own code.
"""

from __future__ import annotations

import argparse
import dataclasses
import fcntl
import io
import json
import os
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from omnibase_spi.contracts.services import ModelLaneHostPoolRequest
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.floor_projection.integration_rows import (
    read_integration_publications,
)
from omnimarket.handlers.floor_projection.snapshot_source import (
    ProtocolSnapshotSource,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    _declared_store,
    _document_from_store,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.bus_opener import workspace_root
from omnimarket.models.lab_fill.model_lab_fill_selection_overlay import (
    ModelLabFillSelectionOverlay,
)
from omnimarket.models.model_lane_host_pool_unreadable import (
    LaneHostPoolUnreadableError,
)
from omnimarket.models.overlay_documents.model_lab_fill_work_sources_settings_overlay import (
    ModelLabFillSettingsOverlay,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.friction_rollup_tick_io import (
    write_atomic,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_launch import (
    HandlerLabFillLaunch,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_select import (
    HandlerLabFillSelect,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_tick import (
    HandlerLabFillTick,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.helpers_lab_fill_mac_step import (
    appender_or_unwired,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_select import (
    ModelLabFillSelectRequest,
    ModelLabFillSelectResult,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_tick import (
    ModelLabFillTickHost,
    ModelLabFillTickRequest,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_tick_overlay import (
    OVERLAY_FILE_ENV,
    OVERLAY_ID,
    ModelLabFillTickOverlay,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_work_sources import (
    ModelLabFillWatcherSource,
    ModelLabFillWorkSource,
    ModelLabFillWorkSources,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_adapters import (
    LocalLiveChecks,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_ledger_snapshot import (
    write_ledger_snapshot,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_live_work import (
    SOURCE_INTEGRATION,
    LiveWorkRead,
    LiveWorkRows,
    LiveWorkSourceError,
    read_live_work,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_open_claims import (
    StateTableOwnerReader,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_ticket_read_command import (
    ticket_facts_reader,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.protocol_lab_fill_effect import (
    LabFillPortError,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.protocol_lab_fill_ledger_rows import (
    ProtocolLabFillLedgerRows,
)
from omnimarket.nodes.node_lab_fill_effect.select_entry import bus_ledger_rows
from omnimarket.nodes.node_lab_fill_effect.select_entry import main as run_select_entry
from omnimarket.nodes.node_lab_fill_effect.tick_entry import main as run_tick_entry
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_lane_priority import (
    RedCheckSource,
    load_priority_rules,
    read_red_checks,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.adapter_snapshot_file import (
    StampedSnapshotFileLaneHostPool,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_sources import (
    resolve_path,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.snapshot_errors import (
    PoolSnapshotSourceError,
    PoolSnapshotStaleError,
)

PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
EVIDENCE_FILE = "last-run.json"
#: Held by the pass that is launching lanes, beside its briefs.
PASS_LOCK = "launch.lock"
#: The seconds the scheduler gives this step (the schedule's activity bound); unset, the pass has no end of its own.
PASS_SECONDS_ENV = "ONEX_LAB_FILL_PASS_SECONDS"
_EXIT_INPUT_UNAVAILABLE = 69
_EXIT_OVERLAY = 78
_EXIT_SELECT_FAILED = 3
_STEP = "run_lab_fill_unit"
ALARM_FILE = "alarm-open.json"
ALARM_AFTER_REFUSED = 3


class _RefusedError(Exception):
    """An input of the pass was unavailable: the typed reason, the detail and the exit code.

    ``missing`` is the pass's loud first line when the refusal is an input that is absent, stale or unreadable (OMN-26376):
    ``MISSING <source> age=<seconds|absent|unknown> bound=<seconds|unknown>``; empty for a refusal that is no input's age.
    """

    def __init__(self, reason: str, detail: str, code: int, missing: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail
        self.code = code
        self.missing = missing


def _missing_line(
    source: str, *, age_s: int | None, bound_s: int | None, absent: bool
) -> str:
    """The loud line of an input that cannot be used: the source named, its age and the bound it was held to."""
    age = "absent" if absent else "unknown" if age_s is None else str(age_s)
    bound = "unknown" if bound_s is None else str(bound_s)
    return f"MISSING {source} age={age} bound={bound}"


def load_lab_fill_overlay(
    environ: Mapping[str, str],
    *,
    store: ProtocolOverlayStore | None = None,
    declared_store: bool = True,
) -> ModelLabFillTickOverlay:
    """The unit's overlay file with the settings store's work sources laid over it (OMN-27693).

    The store holds three settable keys, not the document: ``operator_id`` and ``work_sources.integration_rows`` replace the
    file's and a null ``work_sources.integration_ledger`` removes the retired ledger source. A store with no record leaves the file; a store
    that does not answer, or holds an invalid record, refuses and never reads as absent. ``store`` injects one; otherwise
    the process's declared store is read when ``declared_store`` is true.
    """
    overlay = load_structured_overlay(
        OVERLAY_ID,
        ModelLabFillTickOverlay,
        environ,
        file_env=OVERLAY_FILE_ENV,
        store=None,
    )
    if store is None and declared_store:
        store = _declared_store(OVERLAY_ID, environ)
    if store is None:
        return overlay
    raw = _document_from_store(store, OVERLAY_ID)
    if raw is None:
        return overlay
    try:
        held = ModelLabFillSettingsOverlay.model_validate(raw)
    except ValidationError:
        raise NodeOverlayError(
            f"settings store overlay {OVERLAY_ID} is invalid (ValidationError)"
        ) from None
    if held.operator_id is not None:
        overlay = overlay.model_copy(update={"operator_id": held.operator_id})
    sources = overlay.work_sources
    if sources is None:
        return overlay
    update: dict[str, object] = {}
    fields = held.work_sources.model_fields_set
    if "integration_rows" in fields:
        update["integration_rows"] = held.work_sources.integration_rows
    if "integration_ledger" in fields:
        update["integration_ledger"] = None
    if not update:
        return overlay
    laid = ModelLabFillWorkSources.model_validate(
        {**sources.model_dump(), **{k: _dump(v) for k, v in update.items()}}
    )
    return overlay.model_copy(update={"work_sources": laid})


def _dump(value: object) -> object:
    dump = getattr(value, "model_dump", None)
    return dump() if callable(dump) else value


def _overlay_detail(exc: Exception) -> str:
    """The error type; an overlay no root holds also names its id and the roots searched (that text holds no document value).

    An overlay that is present but wrong keeps the type alone: its errors may carry private deployment facts."""
    if isinstance(exc, NodeOverlayNotFoundError):
        return f"{type(exc).__name__}: {' '.join(str(exc).split())}"
    return type(exc).__name__


def _hosts_from_snapshot(
    overlay: ModelLabFillTickOverlay,
    clock: Callable[[], datetime],
) -> tuple[ModelLabFillTickHost, ...]:
    """Each host the pool admits lanes on, with its free lane slots (the snapshot's lane_slots, as SnapshotFloorPool sums them)."""
    pool = StampedSnapshotFileLaneHostPool(
        resolve_path(overlay.pool_snapshot_path),
        overlay.pool_record_suffix,
        overlay.pool_snapshot_max_age_seconds,
        clock,
    )
    try:
        snapshot = pool.read_pool(ModelLaneHostPoolRequest(engine=overlay.pool_engine))
    except (
        LaneHostPoolUnreadableError,
        PoolSnapshotSourceError,
        OSError,
        ValueError,
    ) as exc:
        stale = exc if isinstance(exc, PoolSnapshotStaleError) else None
        raise _RefusedError(
            "pool-snapshot",
            str(exc),
            _EXIT_INPUT_UNAVAILABLE,
            _missing_line(
                "pool-snapshot",
                age_s=None if stale is None else stale.age_seconds,
                bound_s=overlay.pool_snapshot_max_age_seconds,
                absent=stale is not None and stale.absent,
            ),
        ) from exc
    return tuple(
        sorted(
            (
                ModelLabFillTickHost(host=reading.name, free=reading.lane_slots)
                for reading in snapshot.readings
                if reading.lane_admission_refusal is None and reading.lane_slots > 0
            ),
            key=lambda host: host.host,
        )
    )


def _resolved(sources: ModelLabFillWorkSources) -> ModelLabFillWorkSources:
    """The declared sources with each path's leading variable expanded (the overlay names them; the code names none)."""

    def file_source(
        source: ModelLabFillWorkSource | None,
    ) -> ModelLabFillWorkSource | None:
        return (
            None
            if source is None
            else source.model_copy(update={"path": str(resolve_path(source.path))})
        )

    watcher: ModelLabFillWatcherSource | None = sources.pr_watcher
    if watcher is not None:
        watcher = watcher.model_copy(update={"path": str(resolve_path(watcher.path))})
    return ModelLabFillWorkSources(
        integration_rows=sources.integration_rows,
        pr_watcher=watcher,
        goal_tickets=file_source(sources.goal_tickets),
    )


def _integration_publications(
    overlay: ModelLabFillTickOverlay,
    environ: Mapping[str, str],
    snapshot_source: ProtocolSnapshotSource | None,
) -> Sequence[bytes] | None:
    """What the declared integration projection topic holds, read from the bus (None when the overlay declares none)."""
    sources = overlay.work_sources
    declared = None if sources is None else sources.integration_rows
    if declared is None:
        return None
    try:
        return read_integration_publications(
            topic=declared.topic,
            bus_lane=declared.bus_lane,
            kafka_bootstrap=declared.kafka_bootstrap,
            root=workspace_root(environ),
            window_s=declared.read_window_s,
            source=snapshot_source,
        )
    except Exception as exc:  # a broker that cannot be reached is the source's refusal, never an empty read
        raise _RefusedError(
            f"work-source:{SOURCE_INTEGRATION}",
            f"{type(exc).__name__}: {str(exc)[:200]}",
            _EXIT_INPUT_UNAVAILABLE,
            _missing_line(
                SOURCE_INTEGRATION,
                age_s=None,
                bound_s=declared.max_age_seconds,
                absent=True,
            ),
        ) from exc


def _read_work(
    overlay: ModelLabFillTickOverlay,
    now: datetime,
    publications: Sequence[bytes] | None = None,
) -> tuple[LiveWorkRead, ...]:
    """The declared sources read in goal order; one that is declared and unreadable refuses the pass, naming it."""
    if overlay.work_sources is None:
        raise _RefusedError(
            "work-source",
            "the overlay declares no work_sources",
            _EXIT_INPUT_UNAVAILABLE,
        )
    if overlay.work_sources.integration_ledger is not None:
        raise _RefusedError(
            f"work-source:{SOURCE_INTEGRATION}",
            "integration_ledger names a file on one host; declare integration_rows (the floor_integration_rows "
            "projection on the bus) instead",
            _EXIT_INPUT_UNAVAILABLE,
            _missing_line(SOURCE_INTEGRATION, age_s=None, bound_s=None, absent=True),
        )
    try:
        return read_live_work(
            _resolved(overlay.work_sources),
            (*overlay.mvp_repos, *overlay.process_repos),
            now=now.timestamp(),
            integration_publications=publications,
        )
    except LiveWorkSourceError as exc:
        raise _RefusedError(
            f"work-source:{exc.source}",
            exc.reason,
            _EXIT_INPUT_UNAVAILABLE,
            _missing_line(
                exc.source, age_s=exc.age_s, bound_s=exc.bound_s, absent=exc.absent
            ),
        ) from exc


def _work_line(reads: tuple[LiveWorkRead, ...]) -> str:
    """Each source's placed rows and what it read but did not place, for the pass's step line."""
    return " ".join(
        f"{read.source}={len(read.rows)}"
        + (
            "(skipped:"
            + ",".join(f"{k}:{v}" for k, v in sorted(read.skipped.items()))
            + ")"
            if read.skipped
            else ""
        )
        for read in reads
    )


def _candidates(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """The rows as the select step's candidates (key, kind, ticket, repo)."""
    return [
        {
            "key": row["id"],
            "kind": row["kind"],
            "ticket": row["ticket"],
            "repo": row["repo"] if isinstance(row["repo"], str) else "",
        }
        for row in rows
    ]


def _select_holds(
    overlay: ModelLabFillTickOverlay,
    candidates: list[dict[str, object]],
    environ: Mapping[str, str],
    now: datetime,
    selector: HandlerLabFillSelect | None,
    stderr: TextIO,
) -> dict[str, str]:
    """Run the select step through its entry; a not-ok ledger read refuses the pass."""
    try:
        deployment = ModelLabFillSelectionOverlay.load_deployment(environ)
    except (NodeOverlayError, ValueError) as exc:
        raise _RefusedError("overlay", _overlay_detail(exc), _EXIT_OVERLAY) from exc
    request = ModelLabFillSelectRequest(
        selection={
            "now": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "candidates": candidates,
            "deployment": dataclasses.asdict(deployment),
            "landing_lane": overlay.landing_lane,
            "attempt_limit": overlay.selection_attempt_limit,
            "attempt_window_hours": overlay.selection_attempt_window_hours,
            "cooldown_hours": overlay.selection_cooldown_hours,
            "repeat_limit": overlay.selection_repeat_limit,
            "scope_repos": list(overlay.selection_scope_repos),
        },
        ledger_reader=overlay.selection_ledger_reader,
        ledger_window_hours=overlay.selection_ledger_window_hours,
    )
    out, err = io.StringIO(), io.StringIO()
    code = run_select_entry(
        stdin=io.StringIO(request.model_dump_json()),
        stdout=out,
        stderr=err,
        selector=selector,
        environ=environ,
    )
    stderr.write(err.getvalue())
    if code == 0:
        return ModelLabFillSelectResult.model_validate_json(out.getvalue()).holds()
    if code == _EXIT_INPUT_UNAVAILABLE:
        result = ModelLabFillSelectResult.model_validate_json(out.getvalue())
        raise _RefusedError(
            f"ledger-{result.ledger_status}",
            result.ledger_reason,
            _EXIT_INPUT_UNAVAILABLE,
        )
    raise _RefusedError(f"select-exit-{code}", "", _EXIT_SELECT_FAILED)


def run_once(
    overlay: ModelLabFillTickOverlay,
    *,
    environ: Mapping[str, str],
    clock: Callable[[], datetime],
    selector: HandlerLabFillSelect | None = None,
    ticker: HandlerLabFillTick | None = None,
    snapshot_source: ProtocolSnapshotSource | None = None,
    plan_only: bool = False,
    stdout: TextIO,
    stderr: TextIO,
    refusals: list[_RefusedError] | None = None,
    red_check_readers: Mapping[str, RedCheckSource] | None = None,
    ledger_rows: ProtocolLabFillLedgerRows | None = None,
) -> int:
    """One pass: the exit code. The tick runs only when every input was read.

    ``plan_only`` (the plan step of the Temporal lab fill workflow) prints the tick request as one JSON line and
    launches nothing; the tick entry runs it from stdin as the launch step.

    OMN-26624: the delegation check results are read through ``red_check_readers`` (source name -> reader) in the
    contract's order; with none wired the reading is unreadable, which the tick reports and never reads as green.
    """
    now = clock()
    try:
        hosts = _hosts_from_snapshot(overlay, clock)
        reads = _read_work(
            overlay, now, _integration_publications(overlay, environ, snapshot_source)
        )
        rows = [row for read in reads for row in read.rows]
        holds = _select_holds(
            overlay, _candidates(rows), environ, now, selector, stderr
        )
    except _RefusedError as refusal:
        if refusals is not None:
            refusals.append(refusal)
        if refusal.missing:
            stderr.write(refusal.missing + "\n")
        stderr.write(
            f"lab-fill unit: step={_STEP} REFUSED reason={refusal.reason} detail={refusal.detail}\n"
        )
        return refusal.code
    request = overlay.tick_request(
        run_key=now.strftime("%Y-%m-%dT%H%MZ"),
        fire_id=now.strftime("%Y%m%dT%H%M%SZ") + "-lab-fill",
        hosts=hosts,
        selection_holds=holds,
        ledger_path=str(resolve_path(overlay.ledger_path)),
        brief_dir=str(resolve_path(overlay.brief_dir)),
        state_path=str(resolve_path(overlay.state_path)) if overlay.state_path else "",
        red_check_reading=read_red_checks(
            load_priority_rules(), red_check_readers or {}
        ),
    )
    stderr.write(
        f"lab-fill unit: step={_STEP} hosts={len(hosts)} held={len(holds)}"
        f" free={sum(host.free for host in hosts)} work: {_work_line(reads)}\n"
    )
    if plan_only:
        stdout.write(request.model_dump_json() + "\n")
        return 0
    with _only_pass(Path(request.brief_dir).parent) as alone:
        if not alone:
            detail = "another pass is still launching on this host"
            stderr.write(
                f"lab-fill unit: step={_STEP} REFUSED reason=pass-running detail={detail}\n"
            )
            if refusals is not None:
                refusals.append(
                    _RefusedError("pass-running", detail, _EXIT_INPUT_UNAVAILABLE)
                )
            return _EXIT_INPUT_UNAVAILABLE
        return _launch_pass(
            overlay,
            request,
            rows,
            environ=environ,
            started=now,
            ticker=ticker,
            stdout=stdout,
            stderr=stderr,
            refusals=refusals,
            ledger_rows=ledger_rows,
        )


@contextmanager
def _only_pass(state_dir: Path) -> Iterator[bool]:
    """Whether this is the host's only launching pass, held until it ends.

    A scheduler that loses its worker starts the step again and leaves the first one running: two passes that each read a
    ticket as free would each place a lane on it (OMN-19998). The kernel drops the lock with the process that holds it.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / PASS_LOCK).open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def _launch_pass(
    overlay: ModelLabFillTickOverlay,
    request: ModelLabFillTickRequest,
    rows: Sequence[Mapping[str, object]],
    *,
    environ: Mapping[str, str],
    started: datetime,
    ticker: HandlerLabFillTick | None,
    stdout: TextIO,
    stderr: TextIO,
    refusals: list[_RefusedError] | None,
    ledger_rows: ProtocolLabFillLedgerRows | None,
) -> int:
    """Launch the planned request's lanes and print the tick's result."""
    if ticker is None:
        try:
            snapshot = write_ledger_snapshot(
                ledger_rows if ledger_rows is not None else bus_ledger_rows(environ),
                overlay.selection_ledger_reader,
                overlay.selection_ledger_window_hours,
                Path(request.brief_dir).parent,
            )
        except (LabFillPortError, NodeOverlayError) as exc:
            stderr.write(
                f"lab-fill unit: step={_STEP} REFUSED reason=ledger-snapshot detail={exc}\n"
            )
            if refusals is not None:
                refusals.append(
                    _RefusedError("ledger-snapshot", str(exc), _EXIT_INPUT_UNAVAILABLE)
                )
            return _EXIT_INPUT_UNAVAILABLE
        request = request.model_copy(
            update={
                "ledger_path": snapshot,
                "pass_end_epoch_s": _pass_end(environ, started),
            }
        )
        live = LiveWorkRows(rows)
        ticker = HandlerLabFillTick(
            approved=live,
            owners=StateTableOwnerReader(SubprocessLedgerRowsReader(environ)),
            launch=HandlerLabFillLaunch(
                approved=live,
                checks=LocalLiveChecks(ticket_facts_reader(environ)),
                appender=appender_or_unwired(),
            ),
        )
    return run_tick_entry(
        stdin=io.StringIO(request.model_dump_json()),
        stdout=stdout,
        stderr=stderr,
        ticker=ticker,
    )


def _pass_end(environ: Mapping[str, str], started: datetime) -> int | None:
    """When the scheduler ends this step, from the bound it declares in the step's environment; None when it names none."""
    declared = environ.get(PASS_SECONDS_ENV, "")
    return int(started.timestamp()) + int(declared) if declared else None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick",
        description="One lab-fill pass: read the pool snapshot, select on the bus ledger rows, run the tick",
    )
    parser.add_argument(
        PROBE_FLAG,
        action="store_true",
        help="Start check: exit 0 and print one status line without loading an overlay, reading the bus or writing a file",
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help="Plan step only: print the tick request as one JSON line and launch nothing (the tick entry runs it)",
    )
    parser.add_argument(
        "--omni-home",
        help="The registry root the installer's unit passes (accepted; the overlay names every path)",
    )
    parser.add_argument(
        "--state-dir",
        help="Where last-run.json, the unit's heartbeat, is written after a pass",
    )
    return parser


def _source_of(refusal: _RefusedError) -> str:
    """The input that refused: a work source by its own name, every other refusal by its reason."""
    return refusal.reason.removeprefix("work-source:")


def _previous_streak(state_dir: Path) -> int:
    """Refused passes in a row at the last heartbeat; an absent or unreadable heartbeat starts at none."""
    try:
        streak = json.loads((state_dir / EVIDENCE_FILE).read_text("utf-8"))[
            "consecutive_refused"
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    return streak if isinstance(streak, int) and streak > 0 else 0


def _write_heartbeat(
    state_dir: str | None,
    code: int,
    now: datetime,
    refusal: _RefusedError | None = None,
    stderr: TextIO | None = None,
) -> None:
    """Leave last-run.json beside the unit's other state so the install's heartbeat check reads the last pass.

    A refused pass names its source and reason and counts the refusals in a row; the third opens the host alarm, a pass that ran closes it.
    """
    if not state_dir:
        return
    directory = Path(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    streak = _previous_streak(directory) + 1 if refusal is not None else 0
    evidence: dict[str, object] = {
        "status": "ran"
        if code == 0
        else "refused"
        if refusal is not None
        else "refused-or-failed",
        "exit_code": code,
        "written_at": stamp,
        "consecutive_refused": streak,
    }
    if refusal is not None:
        evidence["source"] = _source_of(refusal)
        evidence["reason"] = refusal.detail or refusal.reason
    write_atomic(directory / EVIDENCE_FILE, json.dumps(evidence, indent=2) + "\n")
    alarm = directory / ALARM_FILE
    if refusal is not None and streak >= ALARM_AFTER_REFUSED:
        write_atomic(
            alarm,
            json.dumps(
                {
                    "opened_at": stamp,
                    "source": evidence["source"],
                    "reason": evidence["reason"],
                    "consecutive_refused": streak,
                },
                indent=2,
            )
            + "\n",
        )
        if stderr is not None:
            stderr.write(
                f"lab-fill unit: step={_STEP} ALARM {streak} refused passes in a row"
                f" source={evidence['source']} reason={evidence['reason']}\n"
            )
    elif code == 0 and alarm.exists():
        alarm.unlink()


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    selector: HandlerLabFillSelect | None = None,
    ticker: HandlerLabFillTick | None = None,
    snapshot_source: ProtocolSnapshotSource | None = None,
    overlay_store: ProtocolOverlayStore | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    ledger_rows: ProtocolLabFillLedgerRows | None = None,
) -> int:
    """--probe exits 0 after one status line, before loading the overlay or running the pass."""
    args = _parser().parse_args(argv)
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    if args.probe:
        out.write(json.dumps({"status": PROBE_STATUS}, sort_keys=True) + "\n")
        return 0
    env = os.environ if environ is None else environ
    refused: list[_RefusedError] = []
    try:
        overlay = load_lab_fill_overlay(env, store=overlay_store)
    except (NodeOverlayError, ValueError) as exc:
        err.write(
            f"lab-fill unit: step={_STEP} REFUSED reason=overlay detail={_overlay_detail(exc)}\n"
        )
        code = _EXIT_OVERLAY
        refused.append(_RefusedError("overlay", _overlay_detail(exc), _EXIT_OVERLAY))
    else:
        code = run_once(
            overlay,
            environ=env,
            clock=clock,
            selector=selector,
            ticker=ticker,
            snapshot_source=snapshot_source,
            plan_only=args.plan,
            stdout=out,
            stderr=err,
            refusals=refused,
            ledger_rows=ledger_rows,
        )
    _write_heartbeat(
        args.state_dir, code, clock(), refused[0] if refused else None, err
    )
    return code


__all__: list[str] = ["load_lab_fill_overlay", "main", "run_once"]

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
