# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The I/O of the fill's floor step: read the sources, store the accepted lines, deliver the alarm (OMN-28003 AC5).

``HandlerFloorBackfill`` decides and the queue backfill compute derives (both built by the node's entry); this reads the newest ``linear-<date>.json``, the lane queue's tickets and the run of
passes under the floor, stores each candidate line the queue's own intake accepts, and hands the alarm to the lab alarm
delivery node. When lines are to be derived it also reads each cloned repository's tree, shrink-only paths and ticket
commits at its base branch from the clones beside ``OMNI_HOME`` (OMN-28116 AC8). A source it cannot read is named and ends
nothing.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    WATCHER_STATE_ENV,
    load_baseline,
    watcher_open_changes_reader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    LOADED_AT_PREFIX,
    LaneQueueInputError,
    read_queue_holds,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorBackfillResult,
    ModelFloorBackfillSettings,
    ModelFloorPlanRequest,
    ModelFloorSnapshot,
    ModelSiteCommit,
    ModelSiteRepo,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    ProtocolFloorDecision,
    ProtocolFloorKeeper,
    ProtocolOpenChangeStep,
    ProtocolQueueBackfill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_floor_history import (
    JobHistoryReader,
    ended_jobs,
    record_read,
)

_LOG = logging.getLogger(__name__)

ALARM_CONDITION = "lane_fill_under_floor"
ALARM_SUBJECT = "lab-fill"
STATE_FILE = "under-floor.json"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
#: The registry root that holds the clones a site is derived from.
CLONES_ENV = "OMNI_HOME"
#: The backfill's skips that the pass names line by line (OMN-28285).
_NAMED_SKIPS = frozenset({"two-unchanged-jobs", "no-criteria", "queue-hold"})
_TICKET = re.compile(r"(?<![\w-])OMN-\d+")
_SNAPSHOT_NAME = re.compile(r"linear-\d{4}-\d{2}-\d{2}\.json")

Deliver = Callable[[ModelLabAlarmDeliveryRequest], ModelLabAlarmDeliveryResult]


class _OutOfTimeError(Exception):
    """The pass has no time left for another read of the clones."""


class SnapshotUnreadError(Exception):
    """The ticket snapshot could not be read; the text is the reason."""


def newest_snapshot(
    directories: tuple[Path, ...], now: datetime, max_age_s: int
) -> Path:
    """The newest ``linear-<date>.json`` of the declared directories, readable and fresh."""
    found = [
        path
        for directory in directories
        for path in directory.glob("linear-*.json")
        if _SNAPSHOT_NAME.fullmatch(path.name)
    ]
    if not found:
        raise SnapshotUnreadError("no linear-<date>.json in the snapshot directory")
    newest = max(found, key=lambda path: path.name)
    try:
        with newest.open("rb") as handle:
            handle.read(1)
        age = now.timestamp() - newest.stat().st_mtime
    except OSError as exc:
        raise SnapshotUnreadError(
            f"{newest.name} not readable ({type(exc).__name__})"
        ) from exc
    if age > max_age_s:
        raise SnapshotUnreadError(
            f"stale: {newest.name} is {int(age // 3600)} hours old"
        )
    return newest


def read_ticket_snapshot(path: Path) -> ModelFloorSnapshot:
    try:
        read = json.loads(path.read_text(encoding="utf-8"))
        written = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        return ModelFloorSnapshot(
            operator=str(read["operator"]),
            read_at=written.strftime(_STAMP),
            issues=tuple(read["issues"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SnapshotUnreadError(
            f"{path.name} unparseable ({type(exc).__name__})"
        ) from exc


def _watcher_unread(env: Mapping[str, str]) -> str:
    path = env.get(WATCHER_STATE_ENV, "").strip()
    if not path:
        return f"{WATCHER_STATE_ENV} is not set"
    try:
        json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"the watcher state is not readable ({type(exc).__name__})"
    return ""


Bound = Callable[[], float]


def log_step(name: str) -> None:
    """A step run in the pass's own process has no one to tell but the debug log."""
    _LOG.debug("floor step part %s", name)


def read_clone(clone: Path, bound: Bound, *args: str) -> str:
    """One read of a clone. The pod's clones belong to the host's user, so the clone is named safe for this call."""
    done = subprocess.run(
        ["git", "-C", str(clone), "-c", f"safe.directory={clone}", *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=bound(),
        check=False,
        env=scrub_git_location_env(),
    )
    if done.returncode != 0:
        raise OSError(f"git {args[0]} rc={done.returncode}")
    return done.stdout


def _base_ref(clone: Path, bound: Bound) -> str:
    """The clone's default branch as ``origin/<branch>``."""
    try:
        return read_clone(
            clone, bound, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"
        ).strip()
    except OSError:
        pass
    for ref in ("origin/dev", "origin/main"):
        try:
            read_clone(clone, bound, "rev-parse", "-q", "--verify", ref)
        except OSError:
            continue
        return ref
    raise OSError("no origin/HEAD, origin/dev or origin/main")


def _read_repo(
    clone: Path, settings: ModelFloorBackfillSettings, bound: Bound
) -> ModelSiteRepo:
    ref = _base_ref(clone, bound)
    tree = frozenset(
        read_clone(clone, bound, "ls-tree", "-r", "-z", "--name-only", ref).split("\0")
    ) - {""}
    baseline: set[str] = set()
    for name in settings.shrink_only_baselines:
        if name in tree:
            baseline |= load_baseline(read_clone(clone, bound, "show", f"{ref}:{name}"))
    log = read_clone(
        clone,
        bound,
        "-c",
        "core.quotePath=false",
        "log",
        f"--max-count={settings.commit_log_limit}",
        "--name-only",
        "--format=%x01%s",
        ref,
    )
    commits: list[ModelSiteCommit] = []
    for record in log.split("\x01")[1:]:
        subject, _, files = record.partition("\n")
        if _TICKET.search(subject):
            commits.append(
                ModelSiteCommit(
                    subject=subject,
                    paths=tuple(f for f in files.split("\n") if f in tree),
                )
            )
    return ModelSiteRepo(
        repo=clone.name,
        base=ref.removeprefix("origin/"),
        tree=tree,
        baseline=frozenset(baseline),
        commits=tuple(commits),
    )


def _clones(root: Path, settings: ModelFloorBackfillSettings) -> list[Path]:
    """The clones under the declared directories, one per name; ``OMNI_HOME`` itself is the registry, not a source."""
    found: dict[str, Path] = {}
    for relative in settings.site_roots:
        for child in sorted((root / relative).resolve().glob("*")):
            if (
                child != root
                and not child.name.startswith(settings.site_skip_prefixes)
                and (child / ".git").exists()
            ):
                found.setdefault(child.name, child)
    return list(found.values())


def _site_repos(
    env: Mapping[str, str],
    settings: ModelFloorBackfillSettings,
    left_s: Callable[[], float],
) -> tuple[tuple[ModelSiteRepo, ...], list[str], str]:
    """Each repository this host holds, why any could not be read, and where the time ran out, if it did.

    A part of the clones resolves a name that two repositories carry, so a read cut short gives no repository.
    """
    named = env.get(CLONES_ENV, "").strip()
    if not named:
        return (), [f"repo-trees: {CLONES_ENV} is not set"], ""
    timeouts = cast(
        "Mapping[str, float]",
        load_packaged_contract_section("node_lane_fill_tick_effect", "timeouts"),
    )

    def bound() -> float:
        left = left_s()
        if left <= 0:
            raise _OutOfTimeError
        return min(float(timeouts["git_s"]), left)

    read: list[ModelSiteRepo] = []
    unread: list[str] = []
    clones = _clones(Path(named).resolve(), settings)
    if not clones:
        unread.append(f"repo-trees: no clone under {CLONES_ENV}")
    for position, clone in enumerate(clones):
        try:
            bound()
            read.append(_read_repo(clone, settings, bound))
        except _OutOfTimeError:
            return (), unread, f"{position} of {len(clones)}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            if left_s() <= 0:
                return (), unread, f"{position} of {len(clones)}"
            unread.append(f"repo-tree: {clone.name}: {exc}"[:200])
    return tuple(read), unread, ""


def _queued_tickets(queue: HandlerFloorFillWorkQueue) -> tuple[str, ...]:
    """The ticket cell of every line the queue holds, in any state."""
    named: set[str] = set()
    for document in queue.documents().values():
        cells = document.split("\t")
        if len(cells) > 1:
            named.add(cells[1])
    return tuple(sorted(named))


def _load_state(path: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def _save_state(path: Path, passes: int, *, attempted: bool, delivered: bool) -> None:
    scratch = path.with_name(f".{path.name}.tmp")
    scratch.write_text(
        json.dumps(
            {"passes_under": passes, "attempted": attempted, "delivered": delivered}
        ),
        encoding="utf-8",
    )
    scratch.replace(path)


def send_alarm(
    deliver: Deliver,
    outcome: EnumDeliveryCondition,
    detail: str,
    *,
    condition: str = ALARM_CONDITION,
    subject: str = ALARM_SUBJECT,
) -> str:
    """Hand one reading to the delivery node; answers why it was not delivered, else empty."""
    alarms: tuple[ModelLabAlarm, ...] = ()
    if outcome is EnumDeliveryCondition.ALARM:
        alarms = (ModelLabAlarm(condition=condition, subject=subject, detail=detail),)
    try:
        result = deliver(
            ModelLabAlarmDeliveryRequest(
                correlation_id=str(uuid.uuid4()),
                condition=condition,
                outcome=outcome,
                alarms=alarms,
                evidence=detail,
                # The delivery sends it once, for an episode it posted, before it clears it (OMN-26619).
                recovery_detail=f"{condition}: {detail}"
                if outcome is EnumDeliveryCondition.OK
                else "",
            )
        )
    except (OSError, ValueError, RuntimeError, NodeOverlayError) as exc:
        return f"{type(exc).__name__}: {exc}"[:200]
    if result.outcome is EnumDeliveryOutcome.FAILED:
        return result.failure[:200] or "the delivery failed"
    return ""


def floor_keeper(
    queue: HandlerFloorFillWorkQueue,
    env: Mapping[str, str],
    now: Callable[[], datetime],
    state_dir: Path,
    snapshot_dirs: tuple[Path, ...],
    deliver: Deliver,
    decision: ProtocolFloorDecision,
    backfill: ProtocolQueueBackfill,
    *,
    ends: datetime,
    open_changes_step: ProtocolOpenChangeStep | None = None,
    job_history: JobHistoryReader | None = None,
    step: Callable[[str], None] = log_step,
) -> ProtocolFloorKeeper:
    """The floor step of one pass, which has until ``ends``.

    ``open_changes_step`` stores the lines of open red or conflicting pull requests first, at or over the floor too
    (OMN-28003 AC10). ``step`` is told the name of each part (``FLOOR_STEPS``) as it starts.
    """
    settings = ModelFloorBackfillSettings.model_validate(
        load_packaged_contract_section("node_lane_fill_tick_effect", "floor_backfill")
    )
    state_file = state_dir / STATE_FILE

    def keep(reading: ModelFloorBackfillRequest, /) -> ModelFloorBackfillResult:
        opened: tuple[str, ...] = ()
        open_skipped: dict[str, int] = {}
        open_unread: tuple[str, ...] = ()
        open_named: tuple[str, ...] = ()
        if open_changes_step is not None and not reading.refusal:
            step("open-changes")
            until = ends - timedelta(seconds=settings.store_reserve_s)
            if (until - now()).total_seconds() >= settings.derive_min_s:
                opened, skipped_open, open_unread, open_named = open_changes_step(
                    reading.claimed_tickets, until, reading.floor
                )
                open_skipped = {f"open-{k}": v for k, v in skipped_open.items()}
        state = _load_state(state_file)
        attempted = bool(state.get("attempted"))
        delivered = bool(state.get("delivered"))
        if reading.count >= reading.floor:
            # End the delivery's episode; when that cannot be said the state is kept, so a later pass says it.
            if attempted and send_alarm(
                deliver,
                EnumDeliveryCondition.OK,
                f"the lab fill is at its floor: count={reading.count} floor={reading.floor}",
            ):
                _save_state(state_file, 0, attempted=True, delivered=delivered)
            elif state:
                _save_state(state_file, 0, attempted=False, delivered=False)
            return ModelFloorBackfillResult(
                count=reading.count,
                floor=reading.floor,
                passes_under=0,
                stored=opened,
                skipped=open_skipped,
                unread=open_unread,
                skipped_lines=open_named,
            )

        unread: list[str] = []
        snapshot: ModelFloorSnapshot | None = None
        queued: tuple[str, ...] = ()
        derive = not reading.refusal and (reading.pending == 0 or reading.unfilled > 0)
        deadline = ""
        derive_until = ends - timedelta(seconds=settings.store_reserve_s)
        left = int((ends - now()).total_seconds())
        if derive and left < settings.derive_min_s:
            derive = False
            deadline = (
                f"skipped: {max(0, left)}s left, under the {settings.derive_min_s}s "
                "the derivation needs"
            )
        step("snapshot")
        try:
            path = newest_snapshot(snapshot_dirs, now(), settings.snapshot_max_age_s)
            if derive:
                snapshot = read_ticket_snapshot(path)
        except SnapshotUnreadError as exc:
            unread.append(f"linear-snapshot: {exc}")
        if watcher := _watcher_unread(env):
            unread.append(f"pr-watcher: {watcher}")
        if reading.refusal:
            unread.append(f"fill-pass: refused {reading.refusal}")
        if snapshot is not None:
            step("queued-tickets")
            try:
                queued = _queued_tickets(queue)
            except (OSError, ValueError, RuntimeError) as exc:
                unread.append(f"lane-queue: {type(exc).__name__}")
                snapshot = None
        repos: tuple[ModelSiteRepo, ...] = ()
        if snapshot is not None:
            step("clone-reads")
            repos, unread_repos, cut_at = _site_repos(
                env, settings, lambda: (derive_until - now()).total_seconds()
            )
            unread.extend(unread_repos)
            if cut_at:
                snapshot = None
                deadline = f"skipped: the clone reads ran out of time at {cut_at}"

        jobs: dict[str, Any] = {}
        if snapshot is not None and job_history is not None:
            step("job-history")
            try:
                jobs = ended_jobs(
                    job_history(
                        now() - timedelta(seconds=settings.history_lookback_s),
                        # The derivation keeps the time it needs, however slow the ledger is.
                        min(
                            settings.history_read_max_s,
                            (derive_until - now()).total_seconds()
                            - settings.derive_min_s,
                        ),
                    ),
                    queue,
                    settings.history_one_job_s,
                )
            except (LaneQueueInputError, OSError, ValueError, RuntimeError) as exc:
                # With no history every line is derived, and the pass says why.
                unread.append(f"job-history: {exc}"[:200])

        step("derive")
        plan = decision.handle(
            ModelFloorPlanRequest(
                reading=reading,
                alarm_after_passes=settings.alarm_after_passes,
                passes_before=int(state.get("passes_under", 0)),
                alarm_delivered=delivered,
                snapshot=snapshot,
                queued_tickets=queued,
                unread=tuple(unread),
                repos=repos,
                ended_jobs=jobs,
                out_of_time=lambda: now() >= derive_until,
            )
        )
        if plan.tickets_unread:
            deadline = f"stopped with {plan.tickets_unread} open tickets not read"

        skipped: Counter[str] = Counter(plan.skipped)
        accepted: dict[str, str] = {}
        named: list[str] = []
        open_changes = watcher_open_changes_reader(env)
        try:
            candidates: list[str] = []
            if plan.facts is not None:
                derived = backfill.handle(
                    plan.facts.model_copy(update={"holds": read_queue_holds(env).holds})
                )
                skipped.update(each.reason for each in derived.skipped)
                named = [
                    f"ticket={each.ticket} reason={each.reason}"
                    + (f" line={each.row_id}" if each.row_id else "")
                    + (f" {each.detail}" if each.detail else "")
                    for each in derived.skipped
                    if each.reason in _NAMED_SKIPS
                ]
                candidates = [line.tsv for line in derived.lines]
            step("store")
            for line in candidates:
                if len(accepted) >= reading.floor - reading.count:
                    break
                taken, refused = split_lines(
                    line,
                    require_read_at=True,
                    open_changes=open_changes,
                    umbrella_tickets=queue.umbrella_tickets,
                )
                if refused:
                    skipped["intake-refused"] += 1
                accepted.update(taken)
            if accepted:
                queue.enqueue_documents(accepted)
                loaded = now().astimezone(UTC).strftime(_STAMP)
                for lane in accepted:
                    queue.put_document(LOADED_AT_PREFIX + lane, loaded)
                    cells = accepted[lane].split("\t")
                    record_read(
                        queue,
                        lane,
                        cells[1],
                        cells[5].replace("\\n", "\n"),
                        loaded,
                    )
        except (OSError, ValueError, RuntimeError, NodeOverlayError) as exc:
            accepted = {}
            unread.append(f"lane-queue: {type(exc).__name__}: {exc}"[:200])

        step("alarm")
        alarm, failure = "", ""
        if plan.alarm_detail:
            attempted = True
            failure = send_alarm(
                deliver, EnumDeliveryCondition.ALARM, plan.alarm_detail
            )
            delivered = not failure
            alarm = "undelivered" if failure else "delivered"
        _save_state(
            state_file, plan.passes_under, attempted=attempted, delivered=delivered
        )
        return ModelFloorBackfillResult(
            count=reading.count,
            floor=reading.floor,
            passes_under=plan.passes_under,
            stored=(*opened, *accepted),
            skipped={**open_skipped, **skipped},
            unread=(*open_unread, *unread),
            alarm=alarm,
            alarm_failure=failure,
            deadline=deadline,
            skipped_lines=(*open_named, *named),
        )

    return keep


__all__ = [
    "ALARM_CONDITION",
    "CLONES_ENV",
    "STATE_FILE",
    "Deliver",
    "SnapshotUnreadError",
    "floor_keeper",
    "newest_snapshot",
    "read_clone",
    "read_ticket_snapshot",
    "send_alarm",
]
