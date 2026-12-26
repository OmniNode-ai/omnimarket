# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a recorded run answers a lab check, and the recorder that makes the record (OMN-28442).

The decision is one pure function. The collecting half reads the publications of the node's event topic, the
stored limits and the claim rows that name the writing lanes, and reports what it could not read as unread. The
recorder runs on a lab host: it runs one lab check of a ticket's contract at a merged revision and publishes what
ran, whatever the exit code. The closer itself starts no process for a lab check.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import socket
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    UNBOUND_LABEL,
    EnumRecordedRunReason,
    ModelRecordedCheckRun,
    ModelRecordedRunAnswer,
    ModelRecordedRunChange,
    ModelRecordedRunQuestion,
    ModelRecordedRunSettings,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    LAB_WORK_BUS_LANE_ENV,
    LAB_WORK_WORKSPACE_ROOT_ENV,
    route_onex_through_canonical_wrapper,
)
from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    integration_proof_ceiling_s,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelChangeContainment,
    ModelCheckResult,
    ModelMergedChange,
)

logger = logging.getLogger(__name__)

SETTING_ID = "sprint_closer_recorded_run"
# The environment variable a lane's launcher sets; the recorder takes the producing lane from nowhere else.
PRODUCER_LANE_ENV = "ONEX_LANE"
_REVISION = re.compile(r"^[0-9a-f]{40}$")

RowsReader = Callable[[datetime, str], Sequence[str]]


def answer_recorded_run(q: ModelRecordedRunQuestion) -> ModelRecordedRunAnswer:
    if q.records_error is not None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.RECORDS_UNREAD,
            detail=f"the recorded runs could not be read ({q.records_error})",
        )
    if q.run is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NO_RECORDED_RESULT,
            detail="no recorded result",
        )
    if q.run.command != q.command:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.OTHER_COMMAND,
            detail="the recorded run ran another command than the contract states",
        )
    if q.run.exit_code != 0:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NONZERO_EXIT,
            detail=f"the recorded run exited {q.run.exit_code}",
        )
    if q.changes is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.CHANGES_UNREAD,
            detail="the ticket's merged changes could not be read",
        )
    if len(q.changes) == 0:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NO_MERGED_CHANGE,
            detail="none of the ticket's merged changes was found, so no revision can be checked",
        )
    other_repositories = sorted(
        {
            change.repository
            for change in q.changes
            if change.repository != q.run.repository
        }
    )
    if other_repositories:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NO_REVISION,
            detail=f"the recorded run names no revision of {', '.join(other_repositories)}",
        )
    lacking = sorted(change.name for change in q.changes if change.contained is False)
    if lacking:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.REVISION_LACKS_CHANGE,
            detail=f"the recorded revision {q.run.revision} lacks the merged change {', '.join(lacking)}",
        )
    unread = sorted(change.name for change in q.changes if change.contained is None)
    if unread:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.CONTAINMENT_UNREAD,
            detail=f"containment could not be read for {', '.join(unread)}",
        )
    if q.max_age_s is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.LIMIT_UNREAD,
            detail=f"the greatest age of a recorded run was not read: recorded_run_max_age_s of sprint_closer_recorded_run ({q.limit_error})",
        )
    age_seconds = (q.now - q.run.ended_at).total_seconds()
    if age_seconds > q.max_age_s:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.TOO_OLD,
            detail=f"the recorded run ended {int(age_seconds)} s ago, older than the stored recorded_run_max_age_s",
        )
    if q.writer_lanes is not None and not q.writer_lanes:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NO_WRITER_RECORDED,
            detail="no claim row names a lane that wrote the merged changes, so the producer cannot be told apart",
        )
    if q.writer_lanes is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.WRITERS_UNREAD,
            detail="the lanes that wrote the merged changes could not be read",
        )
    if q.run.producer_lane in q.writer_lanes:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.PRODUCED_BY_WRITER,
            detail=f"the run was produced by {q.run.producer_lane}, a lane that wrote the change",
        )
    return ModelRecordedRunAnswer(
        evidence_id=q.evidence_id,
        label=q.label,
        reason=EnumRecordedRunReason.ANSWERED,
        detail=f"recorded run exit 0 at {q.run.revision} by {q.run.producer_lane}",
    )


def record_topic() -> str:
    """The event topic of a recorded run, as this node's contract declares it."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["event_bus"]["publish_topics"][0])


def count_answered(
    state: Mapping[str, object], answers: Sequence[ModelRecordedRunAnswer]
) -> dict[str, object]:
    """A copy of dod_verify's state in which each answered lab check counts as verified.

    The closeout decision reads the counters, so they move with the check, as the eligibility rule reads it.
    """
    counted = dict(state)
    items = counted.get("checks")
    checks: list[object] = []
    moved: list[Mapping[str, object]] = []
    for item in items if isinstance(items, list) else []:
        mine = [a for a in answers if a.evidence_id == item.get("evidence_id")]
        if (
            mine
            and item.get("status") == "skipped"
            and all(a.reason is EnumRecordedRunReason.ANSWERED for a in mine)
        ):
            item = {**item, "status": "verified", "message": mine[0].detail}
            moved.append(item)
        checks.append(item)
    if not moved:
        return counted
    counted["checks"] = checks
    verified = _count(counted, "verified_count") + len(moved)
    counted["verified_count"] = verified
    counted["skipped_count"] = max(0, _count(counted, "skipped_count") - len(moved))
    counted["behavior_proving_count"] = _count(counted, "behavior_proving_count") + sum(
        i.get("proof_class") == "behavior" for i in moved
    )
    total = _count(counted, "total_checks")
    if verified + _count(counted, "non_probative_count") == total and not _count(
        counted, "failed_count"
    ):
        counted["status"] = "verified"
        counted["error_message"] = None
    return counted


def _count(state: Mapping[str, object], name: str) -> int:
    value = state.get(name)
    return value if isinstance(value, int) else 0


def read_recorded_runs(
    ticket_id: str, publications: Sequence[bytes]
) -> tuple[ModelRecordedCheckRun, ...]:
    """The ticket's recorded runs among the topic's publications.

    Raises when a publication cannot be read and may be the ticket's: skipping it would let an older run stand for
    a newer one.
    """
    found: list[ModelRecordedCheckRun] = []
    for raw in publications:
        row = json.loads(raw)
        if row["ticket_id"] == ticket_id:
            found.append(ModelRecordedCheckRun.model_validate(row))
    return tuple(found)


def newest_run(
    runs: Sequence[ModelRecordedCheckRun], label: str, evidence_id: str
) -> ModelRecordedCheckRun | None:
    """The newest run of this label and check; of two ended at one time, the one with the higher exit code."""
    # dod_verify names a check "<repo>:<id>" when a ticket's contracts come from several repositories.
    found = [
        r
        for r in runs
        # A check with no live binding is looked up as unbound, yet its run carries the
        # contract's label when every binding was retired, so any label of the check counts.
        if label in (UNBOUND_LABEL, r.label)
        and evidence_id in (r.evidence_id, f"{r.repository}:{r.evidence_id}")
    ]
    if not found:
        return None
    return max(found, key=lambda r: (r.ended_at, r.exit_code != 0, r.model_dump_json()))


def writer_lanes_from_rows(
    ticket_id: str, rows: Sequence[str], not_after: datetime
) -> tuple[str, ...]:
    """The lanes that claimed the ticket no later than its last merged change: each could have written one."""
    lanes: set[str] = set()
    for row in rows:
        cells = [cell.strip() for cell in row.split("|")]
        if len(cells) < 3 or cells[1] != "CLAIM":
            continue
        fields = dict(cell.split("=", 1) for cell in cells[2:] if "=" in cell)
        if fields.get("ticket") != ticket_id or not fields.get("lane"):
            continue
        try:
            at = datetime.fromisoformat(cells[0])
        except ValueError:
            continue
        if at.tzinfo is not None and at <= not_after:
            lanes.add(fields["lane"])
    return tuple(sorted(lanes))


def read_writer_lanes(
    ticket_id: str,
    changes: Sequence[ModelMergedChange] | None,
    lookback_s: int | None,
    rows: RowsReader,
) -> tuple[str, ...] | None:
    """The writing lanes; None when the merge times, the limit or the rows could not be read."""
    if not changes or lookback_s is None:
        return None
    times = [c.merged_at for c in changes if c.merged_at is not None]
    if len(times) != len(changes):
        return None
    try:
        read = rows(min(times) - timedelta(seconds=lookback_s), ticket_id)
    except Exception as exc:
        logger.warning(
            "%s: claim rows unreadable: %s: %s", ticket_id, type(exc).__name__, exc
        )
        return None
    return writer_lanes_from_rows(ticket_id, read, max(times))


def claim_rows_via_node(reader: str) -> RowsReader:
    """Claim rows that name a ticket, asked of the ledger rows loader node."""

    def rows(since: datetime, ticket_id: str) -> Sequence[str]:
        return read_ledger_rows_range_via_node(
            reader, since, kinds=("CLAIM",), terms=(f"ticket={ticket_id}",)
        )

    return rows


def read_recorded_run_settings() -> tuple[ModelRecordedRunSettings | None, str | None]:
    """The stored limits, or why they were not read. No file and no code holds a value."""
    try:
        return partial(load_store_setting, SETTING_ID, ModelRecordedRunSettings)(), None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"[:300]


def recorded_run_answers(
    *,
    ticket_id: str,
    checks: Sequence[ModelCheckResult],
    runs: Sequence[ModelRecordedCheckRun],
    records_error: str | None,
    changes: Sequence[ModelMergedChange] | None,
    containments: Sequence[ModelChangeContainment],
    settings: ModelRecordedRunSettings | None,
    limit_error: str | None,
    writer_lanes: tuple[str, ...] | None,
    now: datetime,
) -> tuple[ModelRecordedRunAnswer, ...]:
    """One answer per lab check and label."""
    contained = {
        (c.repository, c.commit, c.revision): c.contained for c in containments
    }
    answers: list[ModelRecordedRunAnswer] = []
    for check in checks:
        if not check.lab_commands:
            continue
        for label in check.lab_labels:
            run = newest_run(runs, label, check.evidence_id)
            seen = (
                None
                if changes is None
                else tuple(
                    ModelRecordedRunChange(
                        repository=c.repository,
                        name=c.name,
                        contained=None
                        if run is None or c.commit is None
                        else contained.get((c.repository, c.commit, run.revision)),
                    )
                    for c in changes
                )
            )
            command = (
                run.command
                if run is not None and run.command in check.lab_commands
                else check.lab_commands[0]
            )
            answers.append(
                answer_recorded_run(
                    ModelRecordedRunQuestion(
                        ticket_id=ticket_id,
                        label=label,
                        evidence_id=check.evidence_id,
                        command=command,
                        run=run,
                        records_error=records_error,
                        changes=seen,
                        max_age_s=None
                        if settings is None
                        else settings.recorded_run_max_age_s,
                        limit_error=limit_error,
                        writer_lanes=writer_lanes,
                        now=now,
                    )
                )
            )
    return tuple(answers)


def publish_recorded_run(
    run: ModelRecordedCheckRun,
    *,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    environ: Mapping[str, str],
) -> None:
    async def send() -> None:
        async with open_lane_bus(
            bus="kafka",
            lane=None if kafka_bootstrap else bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            root=workspace_root(environ),
        ) as bus:
            await bus.publish(
                record_topic(),
                f"{run.ticket_id}/{run.evidence_id}/{run.label}".encode(),
                run.model_dump_json().encode("utf-8"),
            )

    asyncio.run(send())


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return done.stdout


def run_in_checkout(
    command: str, repo_dir: Path, revision: str, environ: Mapping[str, str]
) -> int:
    """Run the check the way dod_verify runs a command check, in a throwaway checkout of ``revision``."""
    env = dict(environ)
    env.setdefault(LAB_WORK_BUS_LANE_ENV, "dev")
    if not env.get(LAB_WORK_WORKSPACE_ROOT_ENV) and env.get("OMNI_HOME"):
        env[LAB_WORK_WORKSPACE_ROOT_ENV] = env["OMNI_HOME"]
    with tempfile.TemporaryDirectory(prefix="recorded-run-") as scratch:
        checkout = Path(scratch) / repo_dir.name
        _git(
            repo_dir,
            "clone",
            "--quiet",
            "--shared",
            "--no-checkout",
            ".",
            str(checkout),
        )
        _git(checkout, "checkout", "--quiet", "--detach", revision)
        with subprocess.Popen(
            [
                "bash",
                "-o",
                "pipefail",
                "-c",
                route_onex_through_canonical_wrapper(command),
            ],
            cwd=checkout,
            env=env,
            start_new_session=True,
        ) as proc:
            try:
                return proc.wait(timeout=integration_proof_ceiling_s(command))
            except BaseException:
                os.killpg(proc.pid, signal.SIGKILL)
                raise


def lab_checks_of_contract(
    contract: Mapping[str, object],
) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """(evidence id, command, labels) of each contract item whose one check is a lab check."""
    items = contract.get("dod_evidence")
    found: list[tuple[str, str, tuple[str, ...]]] = []
    for item in items if isinstance(items, list) else []:
        checks = item.get("checks") if isinstance(item, dict) else None
        if not isinstance(checks, list) or len(checks) != 1:
            continue
        command = str(checks[0].get("command") or checks[0].get("check_value") or "")
        if integration_proof_ceiling_s(command) is None:
            continue
        binds = item.get("binds_ac")
        labels = tuple(str(b) for b in binds) if isinstance(binds, list) else ()
        found.append((str(item.get("id", "")), command, labels or (UNBOUND_LABEL,)))
    return tuple(found)


def record_run(
    *,
    ticket_id: str,
    repo_dir: Path,
    revision: str,
    evidence_id: str | None,
    environ: Mapping[str, str],
    publish: Callable[[ModelRecordedCheckRun], None],
    execute: Callable[[str, Path, str, Mapping[str, str]], int] = run_in_checkout,
    host: str | None = None,
) -> tuple[ModelRecordedCheckRun, ...]:
    """Run one lab check of the ticket's contract at ``revision`` and publish what ran, whatever its exit code."""
    lane = environ.get(PRODUCER_LANE_ENV, "").strip()
    missing = [
        name
        for name, value in (
            (PRODUCER_LANE_ENV, lane),
            ("--ticket", ticket_id),
            ("--revision (the full 40-character sha)", _REVISION.match(revision or "")),
            ("--repo-dir", repo_dir.is_dir()),
        )
        if not value
    ]
    if missing:
        raise ValueError(f"REFUSED: missing input {', '.join(missing)}")
    contract = yaml.safe_load(
        _git(repo_dir, "show", f"{revision}:contracts/{ticket_id}.yaml")
    )
    checks = [
        c
        for c in lab_checks_of_contract(contract)
        if evidence_id is None or c[0] == evidence_id
    ]
    if len(checks) != 1:
        raise ValueError(
            f"REFUSED: the contract of {ticket_id} at {revision} has {len(checks)} lab checks"
            f"{f' with id {evidence_id}' if evidence_id else '; name one with --evidence-id'}"
        )
    found_id, command, labels = checks[0]
    try:
        origin = _git(repo_dir, "remote", "get-url", "origin").strip()
    except subprocess.CalledProcessError:
        origin = str(repo_dir)
    repository = origin.rstrip("/").split("/")[-1].removesuffix(".git")
    started = datetime.now(UTC)
    code = execute(command, repo_dir, revision, environ)
    ended = datetime.now(UTC)
    runs = tuple(
        ModelRecordedCheckRun(
            ticket_id=ticket_id,
            label=label,
            evidence_id=found_id,
            command=command,
            repository=repository,
            revision=revision,
            host=host or socket.gethostname(),
            started_at=started,
            ended_at=ended,
            exit_code=code,
            producer_lane=lane,
        )
        for label in labels
    )
    for run in runs:
        publish(run)
    return runs


__all__ = [
    "PRODUCER_LANE_ENV",
    "SETTING_ID",
    "answer_recorded_run",
    "claim_rows_via_node",
    "count_answered",
    "lab_checks_of_contract",
    "newest_run",
    "publish_recorded_run",
    "read_recorded_run_settings",
    "read_recorded_runs",
    "read_writer_lanes",
    "record_run",
    "record_topic",
    "recorded_run_answers",
    "run_in_checkout",
    "writer_lanes_from_rows",
]
