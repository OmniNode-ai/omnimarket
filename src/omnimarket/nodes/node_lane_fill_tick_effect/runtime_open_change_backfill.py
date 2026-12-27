# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The I/O of the open-change step: read the watcher, the queue and the clones, store a line per chosen change.

``HandlerOpenChangeBackfill`` decides which changes and in what order (OMN-28003 AC10). Each line is made by the fill's
shared producer (``build_producer_row``): it declares the fix site from the change's own files, quotes the ticket's
criteria, names what the change delivers and asks the queue's intake, so a row the intake would refuse is not stored.
Before those, it stores the lines of the changes the landing controller says nobody works:
``node_unworked_repair_line_compute`` reads its UNWORKED notices and decides (OMN-28126 AC8). They take no room from
the floor. It runs on every pass the floor step runs, at or over the floor too, and stores ahead of the ticket-derived lines.
Storing a line starts nothing. It keeps at most as many of its lines waiting as the pass's floor, so the queue is
topped up pass by pass and the order of work is read again each time.
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import yaml

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.unworked_repair import (
    ModelUnworkedRepairPlanRequest,
    ModelUnworkedRepairSettings,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_hold_list import (
    apply_hold_list,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    WATCHER_STATE_ENV,
    build_producer_row,
    watcher_open_changes_reader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LOADED_AT_PREFIX,
    LaneQueueInputError,
    read_queue_holds,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_open_change_backfill import (
    LANE_PREFIX,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_open_change_backfill import (
    ModelOpenChange,
    ModelOpenChangePlanRequest,
    ModelOpenChangeSettings,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolOpenChangeDecision,
    ProtocolOpenChangeStep,
    ProtocolUnworkedRepairDecision,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_backfill import (
    CLONES_ENV,
    SnapshotUnreadError,
    newest_snapshot,
    read_clone,
    read_ticket_snapshot,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_history import (
    JobHistoryReader,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_RULES = (
    "SHELL RULE: never write a command that raises a permission prompt (no rm on a variable path, no delete loops, no "
    "cd chains). GitHub work only through onex scm, never gh. Linear only through the ticketing node. Never merge, arm, "
    "queue or rerun; never widen or remove a check; never change a setting; never write to production, staging or cloud. "
    "No host names in a public repository. SECRET RULE: never read, print or copy a secret value. Report a cause only "
    "when measured. A cancelled run is not a failure. Read your inbox before a push. Load /rsd build before writing "
    "code and /rsd check before the push."
)


def _brief(change: ModelOpenChange, read_at: str, why: str = "") -> str:
    what = []
    if change.conflicting:
        what.append(
            f"It conflicts with {change.base}: merge {change.base} into the branch and resolve, keeping both sides."
        )
    if change.failing:
        what.append(
            f"Failing checks: {', '.join(change.failing)}. Read each failing job log and fix this change's own failure "
            "at its cause. A check that also fails on unchanged base code is a shared fault: name it with file and "
            "line, do not paper over it. An aggregate check is red because one of its jobs is; fix that job."
        )
    return "\n".join(
        (
            f"Read at: {read_at}",
            _RULES,
            "kind: code",
            f"continues-pr={change.ref}",
            f"Problem: open pull request {change.ref} (branch {change.head_ref}, base {change.base}) at head "
            f"{change.head_sha[:10]} has no worker.{why}",
            f"Do: {' '.join(what)} Push once, give the lab proof for the exact head, hand off to the landing controller.",
            f"Falsifier: at head {change.head_sha[:10]} the change cannot land; at the new head its checks are green "
            "and it has no conflict.",
        )
    )


class _Clones:
    """Reads of the clones beside ``OMNI_HOME``; a base tree is read once per pass."""

    def __init__(self, root: Path, bound: Callable[[], float]) -> None:
        self._root = root
        self._bound = bound
        self._trees: dict[tuple[str, str], frozenset[str]] = {}

    def _read(self, repo: str, *args: str) -> str | None:
        clone = self._root / repo
        if not (clone / ".git").exists():
            return None
        try:
            return read_clone(clone, self._bound, *args)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def tree(self, repo: str, base: str) -> frozenset[str]:
        if (repo, base) not in self._trees:
            out = self._read(
                repo, "ls-tree", "-r", "-z", "--name-only", f"origin/{base}"
            )
            self._trees[(repo, base)] = frozenset((out or "").split("\0")) - {""}
        return self._trees[(repo, base)]

    def files(self, change: ModelOpenChange) -> list[tuple[str, str]] | None:
        out = self._read(
            change.repo,
            "diff",
            "--name-status",
            "--no-renames",
            f"origin/{change.base}...{change.head_sha}",
        )
        if out is None:
            return None
        rows = (line.split("\t", 1) for line in out.splitlines() if "\t" in line)
        return [(path, "removed" if st == "D" else "changed") for st, path in rows]

    def contract(self, change: ModelOpenChange) -> Mapping[str, Any] | None:
        out = self._read(
            change.repo, "show", f"{change.head_sha}:contracts/{change.ticket}.yaml"
        )
        if out is None:
            return None
        try:
            data = yaml.safe_load(out)
        except yaml.YAMLError:
            return None
        return data if isinstance(data, dict) else None


def open_change_step(
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    snapshot_dirs: tuple[Path, ...],
    decision: ProtocolOpenChangeDecision,
    repair_decision: ProtocolUnworkedRepairDecision,
    read_notices: JobHistoryReader,
) -> ProtocolOpenChangeStep:
    """Store a line for each open red or conflicting change of ours with no worker, until ``until``."""
    settings = ModelOpenChangeSettings.model_validate(
        load_packaged_contract_section("node_lane_fill_tick_effect", "open_changes")
    )
    git_s = cast(
        "Mapping[str, float]",
        load_packaged_contract_section("node_lane_fill_tick_effect", "timeouts"),
    )["git_s"]
    max_age_s = cast(
        "Mapping[str, int]",
        load_packaged_contract_section("node_lane_fill_tick_effect", "floor_backfill"),
    )["snapshot_max_age_s"]

    repair_settings = ModelUnworkedRepairSettings.model_validate(
        load_packaged_contract_section(
            "node_unworked_repair_line_compute", "unworked_repair"
        )
    )
    notice_bounds = cast(
        "Mapping[str, int]",
        load_packaged_contract_section(
            "node_lane_fill_tick_effect", "unworked_notices"
        ),
    )

    def step(
        claimed_tickets: tuple[str, ...], until: datetime, floor: int
    ) -> tuple[tuple[str, ...], dict[str, int], tuple[str, ...], tuple[str, ...]]:
        """``(stored lanes, skipped by reason, unread sources, lines left out by name)``."""
        skipped: Counter[str] = Counter()
        named: list[str] = []
        root = env.get(CLONES_ENV, "").strip()
        if not root:
            return (), {}, (f"open-changes: {CLONES_ENV} is not set",), ()
        try:
            watcher = json.loads(
                Path(env.get(WATCHER_STATE_ENV, "").strip()).read_text(encoding="utf-8")
            )
            operator, changes = str(watcher["operator"]), dict(watcher["prs"])
            snapshot = read_ticket_snapshot(
                newest_snapshot(snapshot_dirs, now(), max_age_s)
            )
        except SnapshotUnreadError as exc:
            return (), {}, (f"open-changes: linear-snapshot: {exc}",), ()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return (), {}, (f"open-changes: pr-watcher: {type(exc).__name__}",), ()

        def bound() -> float:
            return max(1.0, min(git_s, (until - now()).total_seconds()))

        clones = _Clones(Path(root).resolve(), bound)
        stored: list[str] = []
        unread: list[str] = []
        notices: tuple[str, ...] = ()
        try:
            notices = tuple(
                read_notices(
                    now() - timedelta(seconds=notice_bounds["lookback_s"]),
                    min(
                        notice_bounds["read_max_s"],
                        (until - now()).total_seconds(),
                    ),
                )
            )
        except (LaneQueueInputError, OSError, ValueError, RuntimeError) as exc:
            # The open changes are still stored, and the pass says what it could not read.
            unread.append(f"unworked-notices: {type(exc).__name__}: {exc}"[:200])

        def store(change: ModelOpenChange, why: str) -> None:
            """Declare one line for ``change``, or count why the intake would not take it."""
            row = build_producer_row(
                change.ticket,
                change.repo,
                change.ref,
                _brief(change, snapshot.read_at, why),
                ticket_title="",
                ticket_text="",
                ticket_state=change.ticket_state,
                live_criteria=change.criteria,
                pr_files=clones.files(change),
                pr_title=change.title,
                contract=clones.contract(change),
                tree_for=clones.tree,
                public_repos=(),
                parked={},
                now=stamp,
                open_changes=open_changes,
                environ=env,
                base=change.base,
            )
            if row.status != "write":
                skipped[f"no-line-{row.status}"] += 1
                return
            line = "\t".join(
                (
                    change.lane,
                    change.ticket,
                    change.repo,
                    "lab",
                    change.ref,
                    row.brief.replace("\n", "\\n"),
                    "sonnet",
                )
            )
            taken, refused = split_lines(
                line,
                require_read_at=True,
                open_changes=open_changes,
                umbrella_tickets=queue.umbrella_tickets,
            )
            if refused:
                skipped["intake-refused"] += 1
                return
            taken, held = apply_hold_list(taken, read_queue_holds(env))
            if held:
                skipped["queue-hold"] += 1
                named.extend(
                    f"ticket={each.ticket} reason=queue-hold {each.reason}"
                    for each in held
                )
                return
            queue.enqueue_documents(taken)
            queue.put_document(LOADED_AT_PREFIX + change.lane, stamp)
            stored.append(change.lane)

        try:
            open_changes = watcher_open_changes_reader(env)
            stamp = now().astimezone(UTC).strftime(_STAMP)

            def queued() -> tuple[dict[str, Any], list[str], list[list[str]]]:
                rows = queue.rows()
                pending = list(queue.pending(rows))
                return (
                    rows,
                    pending,
                    [(queue.document(name) or "").split("\t") for name in pending],
                )

            rows, _, waiting = queued()
            repair_plan = repair_decision.handle(
                ModelUnworkedRepairPlanRequest(
                    notices=notices,
                    changes=changes,
                    operator_login=operator,
                    operator_assignee=snapshot.operator,
                    issues=snapshot.issues,
                    settings=repair_settings,
                    claimed_tickets=claimed_tickets,
                    queued_lanes=tuple(rows),
                    waiting_changes=tuple(c[4] for c in waiting if len(c) > 4),
                )
            )
            skipped.update({f"unworked-{k}": v for k, v in repair_plan.skipped.items()})
            for position, repair in enumerate(repair_plan.repairs):
                if now() >= until:
                    skipped["out-of-time"] += len(repair_plan.repairs) - position
                    break
                store(
                    ModelOpenChange.model_validate(
                        repair.model_dump(exclude={"reason", "handoff_lane"})
                    ),
                    f" The landing controller holds it at {repair_settings.notice_gate}, "
                    f"reason {repair.reason}, handed off by {repair.handoff_lane}.",
                )

            # Read again: the lines just stored count as waiting lines of this source.
            rows, pending, waiting = queued()
            room = floor - sum(1 for name in pending if name.startswith(LANE_PREFIX))
            plan = decision.handle(
                ModelOpenChangePlanRequest(
                    changes=changes,
                    operator_login=operator,
                    operator_assignee=snapshot.operator,
                    issues=snapshot.issues,
                    order_terms=settings.order_terms,
                    claimed_tickets=claimed_tickets,
                    queued_lanes=tuple(rows),
                    waiting_changes=tuple(c[4] for c in waiting if len(c) > 4),
                    waiting_tickets=tuple(c[1] for c in waiting if len(c) > 1),
                )
            )
            skipped.update(plan.skipped)
            taken_before = len(stored)
            for position, change in enumerate(plan.candidates):
                if len(stored) - taken_before >= room:
                    break
                if now() >= until:
                    skipped["out-of-time"] += len(plan.candidates) - position
                    break
                store(change, "")
        except (OSError, ValueError, RuntimeError, NodeOverlayError) as exc:
            unread.append(
                f"open-changes: lane-queue: {type(exc).__name__}: {exc}"[:200]
            )
        return tuple(stored), dict(skipped), tuple(unread), tuple(named)

    return step


__all__ = ["open_change_step"]
