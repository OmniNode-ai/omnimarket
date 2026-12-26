# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one lab check of a ticket's contract at a merged revision and publish what ran (OMN-28442).

It runs on a lab host and publishes the run whatever its exit code. The ticket closer reads the newest one back and
starts no lab check itself.
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import socket
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import partial
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    UNBOUND_LABEL,
    ModelRecordedCheckRun,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    LAB_WORK_BUS_LANE_ENV,
    LAB_WORK_WORKSPACE_ROOT_ENV,
    route_onex_through_canonical_wrapper,
)
from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    integration_proof_ceiling_s,
)
from omnimarket.nodes.node_lab_check_record_effect.models.model_lab_check_record import (
    ModelLabCheckRecordRequest,
    ModelLabCheckRecordResult,
)

# The environment variable a lane's launcher sets; the recorder takes the producing lane from nowhere else.
PRODUCER_LANE_ENV = "ONEX_LANE"
_REVISION = re.compile(r"^[0-9a-f]{40}$")


def record_topic() -> str:
    """The event topic of a recorded run, as this node's contract declares it."""
    text = (
        resources.files("omnimarket.nodes.node_lab_check_record_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["terminal_event"])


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


class HandlerLabCheckRecord:
    """The node's one operation: run the check, publish the run, return what was published."""

    def handle(self, request: ModelLabCheckRecordRequest) -> ModelLabCheckRecordResult:
        environ = process_environment()
        return ModelLabCheckRecordResult(
            runs=record_run(
                ticket_id=request.ticket_id,
                repo_dir=request.repo_dir,
                revision=request.revision,
                evidence_id=request.evidence_id,
                environ=environ,
                publish=partial(
                    publish_recorded_run,
                    bus_lane=request.bus_lane,
                    kafka_bootstrap=request.kafka_bootstrap,
                    environ=environ,
                ),
            )
        )


__all__ = [
    "PRODUCER_LANE_ENV",
    "HandlerLabCheckRecord",
    "lab_checks_of_contract",
    "publish_recorded_run",
    "record_run",
    "record_topic",
    "run_in_checkout",
]
