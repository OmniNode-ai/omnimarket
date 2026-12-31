# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gate the scheduled roll passes before it starts (OMN-27589).

The gate does no I/O of its own: it asks the injected ports for the roll window, the record of the day's start and the
delegation runs in flight. A hold on a member this namespace does not keep, or a roll window, day record or run list
that cannot be read, is a failure that applies nothing; outside the window, on a day the roll already started on, or
while a held member's Deployment still drains runs, the roll only waits. Otherwise the gate names the day the roll may
start on.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelRoll,
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    DeclaredApplier,
    ImageTagReader,
    LabRolloutContext,
    ModelRuntimeContainer,
    ProtocolCommandRunner,
    ProtocolLabSettingsReader,
    WorkloadReader,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.failure_lines import (
    failure_summary,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    LEAVE_OUT_FLAG,
    ModelLabMemberHold,
    ModelLabMemberHolds,
    ModelLabRollDay,
    ModelLabRollGateRequest,
    ModelLabRollGateResult,
    ModelLabRollPause,
    ModelLabRollPauseRequest,
    ModelLabRollPauseResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    ProtocolRecordWriter,
    ProtocolRollDay,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_delegation_runs_in_flight import (
    runs_in_flight,
)

#: The records in the state directory: the member holds, and the window day the last roll started on.
PAUSE_FILE = "paused-roll.json"
MEMBER_HOLDS_FILE = "member-holds.json"
ROLL_DAY_FILE = "roll-day.json"


def _one_line(text: str) -> str:
    """One line with no pipe: a reason that lands in a ledger row holds neither."""
    return " ".join(text.split()).replace("|", "/")


def window_day(window: str, now: datetime) -> date | None:
    """The day the window ``HH:MM-HH:MM`` (UTC) holding ``now`` opened on, or ``None`` outside it.

    A window may cross midnight. Text that is not such a window raises ``ValueError``.
    """
    first, _, last = window.strip().partition("-")
    start = time.fromisoformat(first.strip())
    end = time.fromisoformat(last.strip())
    if start == end:
        raise ValueError("a roll window starts and ends at different times")
    at = now.astimezone(UTC)
    # Counted from the window's opening, the window is the first part of a day, whether or not it crosses midnight.
    opening = datetime.combine(at.date(), start, tzinfo=UTC) - datetime.combine(
        at.date(), time(), tzinfo=UTC
    )
    since = at - opening
    until = datetime.combine(at.date(), end, tzinfo=UTC) - opening
    return since.date() if since.time() < until.time() else None


class FileMemberHolds:
    """The member holds as one JSON file. No file holds nothing; a file that does not load raises."""

    def __init__(self, path: Path) -> None:
        self._path = path
        #: The names held by the last ``load``, which the workload reader and the applier read.
        self.names: frozenset[str] = frozenset()

    def load(self, now: datetime) -> tuple[ModelLabMemberHold, ...]:
        self.names = frozenset()
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        held = tuple(
            hold
            for hold in ModelLabMemberHolds.model_validate_json(text).holds
            if hold.expires_at > now
        )
        self.names = frozenset(hold.member for hold in held)
        return held


class FileRollDay:
    """The day of the last start as one JSON file; a file that does not load raises, so no second roll starts."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelLabRollDay | None:
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return ModelLabRollDay.model_validate_json(text)

    def write(self, day: ModelLabRollDay | None) -> None:
        if day is None:
            self._path.unlink(missing_ok=True)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staged = self._path.with_name(self._path.name + ".tmp")
        staged.write_text(day.model_dump_json(), encoding="utf-8")
        staged.replace(self._path)


class KeepingWorkloadReader(WorkloadReader):
    """A held member takes no part in any read, as a declared exception does; the record writer never follows."""

    def __init__(
        self, ctx: LabRolloutContext, holds: FileMemberHolds, record_writer: str
    ) -> None:
        super().__init__(ctx)
        self._holds = holds
        self._record_writer = record_writer

    def declared_exceptions(self, namespace: str) -> frozenset[str]:
        return super().declared_exceptions(namespace) | self._holds.names

    def read_runtime_containers(
        self, namespace: str
    ) -> tuple[ModelRuntimeContainer, ...]:
        return tuple(
            found
            for found in super().read_runtime_containers(namespace)
            if found.name != self._record_writer
        )


class _KeepingCommand(LabRolloutContext):
    """The applier's context: the declared apply command also names each held member to keep."""

    def __init__(
        self,
        reader: ProtocolLabSettingsReader,
        keys: Mapping[str, str],
        runner: ProtocolCommandRunner,
        holds: FileMemberHolds,
        declared: Mapping[str, object],
    ) -> None:
        super().__init__(reader, keys, runner)
        self._holds = holds
        self._member_prefix = str(declared["member_prefix"])
        self._dir_prefix = str(declared["overlay_dir_prefix"])

    def value(self, logical: str) -> str:
        raw = super().value(logical)
        if logical != "apply_command":
            return raw
        left_out = [
            part
            for name in sorted(self._holds.names)
            if name.startswith(self._member_prefix)
            for part in (
                LEAVE_OUT_FLAG,
                self._dir_prefix + name.removeprefix(self._member_prefix),
            )
        ]
        return shlex.join([*shlex.split(raw), *left_out])


class DelegationRunReader:
    """The runs each named Deployment has in flight, from its own log over the stored number of seconds.

    A Deployment the namespace does not run has none.
    """

    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def read(self, namespace: str, deployments: tuple[str, ...]) -> tuple[str, ...]:
        since = int(self._ctx.value("drain_log_since_seconds"))
        found: list[str] = []
        base = ("kubectl", "--namespace", namespace)
        for name in deployments:
            present = self._ctx.run_with_kubeconfig(
                "read_kubeconfig",
                (*base, "get", "deployment", name, "--ignore-not-found", "-o", "json"),
            )
            if not present.strip() or not json.loads(present):
                continue
            log = self._ctx.run_with_kubeconfig(
                "read_kubeconfig",
                (*base, "logs", f"deployment/{name}", f"--since={since}s"),
            )
            found.extend(run["run_id"] for run in runs_in_flight(log.splitlines()))
        return tuple(found)


class HandlerLabRollGate:
    """Say whether the roll due now may start, and why not when it may not; the ports do the reading."""

    def __init__(
        self,
        *,
        window: Callable[[], str],
        day: ProtocolRollDay,
        runs: DelegationRunReader,
        member_prefix: str,
        record_writer: str,
        drain_deployments: tuple[str, ...],
    ) -> None:
        self._window = window
        self._day = day
        self._runs = runs
        self._member_prefix = member_prefix
        self._record_writer = record_writer
        self._drain_deployments = drain_deployments

    def handle(self, request: ModelLabRollGateRequest) -> ModelLabRollGateResult:
        """The window day the roll may start on, or why the roll waits, or why it failed.

        The rules run in order and the first that applies answers: a hold on a workload that is
        neither a member nor the record writer fails before anything is read, and so does a roll
        window, day record or run list that cannot be read; every other case only waits.
        """
        unkept = self.unkept_holds(request.holds)
        if unkept is not None:
            return ModelLabRollGateResult(
                failed=True, reason=f"{unkept}; nothing was applied"
            )
        try:
            window = self._window()
            day = window_day(window, request.now)
        except Exception as exc:
            return self._unread("the roll window could not be read", exc)
        if day is None:
            return ModelLabRollGateResult(
                reason=f"outside the roll window {_one_line(window)} UTC"
            )
        try:
            record = self._day.read()
        except Exception as exc:
            return self._unread("the record of the day's start could not be read", exc)
        if record is not None and record.day == day:
            at = record.started_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            return ModelLabRollGateResult(
                reason=f"today's roll already started at {at}"
            )
        held = {hold.member for hold in request.holds}
        deployments = tuple(
            name for name in self._drain_deployments if name not in held
        )
        try:
            in_flight = self._runs.read(request.namespace, deployments)
        except Exception as exc:
            return self._unread("the delegation runs in flight could not be read", exc)
        if in_flight:
            ids = _one_line(", ".join(in_flight))
            return ModelLabRollGateResult(
                reason=f"waiting for {len(in_flight)} delegation runs in flight: {ids}"
            )
        return ModelLabRollGateResult(day=day)

    def unkept_holds(self, holds: tuple[ModelLabMemberHold, ...]) -> str | None:
        """The holds no apply can keep, named, or ``None`` when every hold can be kept."""
        unkept = [
            hold
            for hold in holds
            if not hold.member.startswith(self._member_prefix)
            and hold.member != self._record_writer
        ]
        if not unkept:
            return None
        named = ", ".join(f"{hold.member} ({hold.owner})" for hold in unkept)
        return f"cannot keep the holds of {named}"

    @staticmethod
    def _unread(what: str, exc: Exception) -> ModelLabRollGateResult:
        """A failed read, its reason carrying the exception as one redacted line with no pipe."""
        text = failure_summary(str(exc))
        reason = f"{what}: {text}" if text else what
        return ModelLabRollGateResult(failed=True, reason=reason)


def _busy_pause() -> Mapping[str, Any]:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_lab_rollout_scheduled_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    block: Mapping[str, Any] = contract["config"]["busy_pause"]
    return block


class ResumableApplier(DeclaredApplier):
    """The declared applier, which can also finish a roll an earlier run paused."""

    def apply(
        self,
        roll: ModelRoll,
        factory_image: str | None = None,
        *,
        resume: bool = False,
    ) -> None:
        try:
            super().apply(roll, factory_image)
        finally:
            if resume:
                # A paused roll has workloads on its to-tag already, so what ran before this apply is not what ran
                # before the roll: with nothing kept, the way back goes to the roll's from-tag.
                self._before = {}


class FileRollPause:
    """The pause record of one state directory and the judgement of a stopped roll (OMN-28116).

    A busy host lets a rollout wait run out although no runtime has failed. ``judge`` answers from the contract's
    ``busy_pause`` block whether a stop is only such a wait and which runtimes have failed. A container has failed when
    it waits with a declared reason, or is not ready after the declared number of restarts; one still being created or
    slow to become ready has not.
    """

    def __init__(self, ctx: LabRolloutContext, path: Path) -> None:
        self._ctx = ctx
        self._path = path

    def judge(self, request: ModelLabRollPauseRequest) -> ModelLabRollPauseResult:
        block = _busy_pause()
        waited = False
        if request.apply_error is not None:
            beside = re.sub(block["wait_ending_pattern"], "", request.apply_error)
            waited = (
                re.search(block["wait_ran_out_pattern"], request.apply_error)
                is not None
                and re.search(block["step_failed_pattern"], beside) is None
            )
        elif request.check_detail is not None:
            notes = [n.strip() for n in request.check_detail.split(";") if n.strip()]
            waited = bool(notes) and all(
                re.fullmatch(block["check_wait_note_pattern"], n) for n in notes
            )
        if not waited:
            return ModelLabRollPauseResult(waited=False)
        return ModelLabRollPauseResult(
            waited=True, failed=self.failed_runtimes(request.namespace)
        )

    def overdue(self, pause: ModelLabRollPause, now: datetime) -> str | None:
        """Why the pause has outlasted its bound, or None while it has not.

        The bound is the settings row; with no row, or one that is not a whole number above zero, it is the end of the
        UTC day the roll paused on, so no pause is without a bound.
        """
        row = self._ctx.optional("max_paused_minutes")
        if row.isdecimal() and int(row) > 0:
            if now - pause.paused_at > timedelta(minutes=int(row)):
                return f"the roll was paused for more than {int(row)} minutes"
            return None
        if row:
            logging.getLogger(__name__).error(
                "the pause bound row is not a whole number of minutes above zero"
            )
        if now.astimezone(UTC).date() > pause.paused_at.astimezone(UTC).date():
            return "the roll was still paused on a later UTC day"
        return None

    def failed_runtimes(self, namespace: str) -> tuple[str, ...] | None:
        """One line per pod with a failed container, or ``None`` when the pods cannot be read."""
        block = _busy_pause()
        reasons = set(block["failed_waiting_reasons"])
        limit = int(block["failed_restart_count"])
        try:
            items = json.loads(
                self._ctx.run_with_kubeconfig(
                    "read_kubeconfig",
                    (
                        "kubectl",
                        "--namespace",
                        namespace,
                        "get",
                        "pods",
                        "--output",
                        "json",
                    ),
                )
            )["items"]
        except Exception as exc:
            logging.getLogger(__name__).error(
                "the pods of %s could not be read: %s", namespace, type(exc).__name__
            )
            return None
        found: list[str] = []
        for item in items:
            name = str(item.get("metadata", {}).get("name", ""))
            status = item.get("status", {})
            for container in (
                *(status.get("initContainerStatuses") or []),
                *(status.get("containerStatuses") or []),
            ):
                waiting = (container.get("state") or {}).get("waiting") or {}
                reason = str(waiting.get("reason", ""))
                restarts = int(container.get("restartCount") or 0)
                if reason in reasons:
                    found.append(f"{name} ({reason})")
                    break
                if restarts >= limit and not container.get("ready"):
                    found.append(f"{name} (restarted {restarts} times)")
                    break
        return tuple(found)

    def read(self) -> ModelLabRollPause | None:
        """The pause in force, or None; a record that does not load raises, so the run stops and names it."""
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return ModelLabRollPause.model_validate_json(text)

    def write(self, pause: ModelLabRollPause | None) -> bool:
        """Keep or remove the pause; False when that could not be done."""
        try:
            if pause is None:
                self._path.unlink(missing_ok=True)
                return True
            self._path.parent.mkdir(parents=True, exist_ok=True)
            staged = self._path.with_name(self._path.name + ".tmp")
            staged.write_text(pause.model_dump_json(), encoding="utf-8")
            staged.replace(self._path)
        except OSError:
            logging.getLogger(__name__).error("the pause record could not be written")
            return False
        return True

    @staticmethod
    def superseded(
        pause: ModelLabRollPause,
        tags: tuple[str, ...],
        images: tuple[ModelWorkloadImage, ...],
    ) -> bool:
        """True when the paused roll must not be applied: its tag is gone, or a newer build already runs."""
        target = build_time(pause.roll.to_tag)
        if target is None or pause.roll.to_tag not in tags:
            return True
        return any(
            (built := build_time(image.tag)) is not None and built > target
            for image in images
        )


@dataclass(frozen=True)
class ScheduledRoll:
    """What a scheduled roll adds to a run: the keeping reader and applier, the records, the gate and the writer."""

    workloads: KeepingWorkloadReader
    applier: ResumableApplier
    holds: FileMemberHolds
    day: FileRollDay
    gate: HandlerLabRollGate
    writer: ProtocolRecordWriter
    pause: FileRollPause


def scheduled_roll(
    *,
    reader: ProtocolLabSettingsReader,
    keys: Mapping[str, str],
    runner: ProtocolCommandRunner,
    tags: ImageTagReader,
    records: Path,
    declared: Mapping[str, object],
    gate: type[HandlerLabRollGate],
    writer: Callable[[FileMemberHolds], ProtocolRecordWriter],
) -> ScheduledRoll:
    """Bind the scheduled roll from the contract's ``lab_roll_gate`` block and the state directory."""
    ctx = LabRolloutContext(reader, keys, runner)
    holds = FileMemberHolds(records / MEMBER_HOLDS_FILE)
    day = FileRollDay(records / ROLL_DAY_FILE)
    member_prefix = str(declared["member_prefix"])
    record_writer = str(declared["record_writer_deployment"])
    drained = declared["drain_deployments"]
    assert isinstance(drained, list)
    workloads = KeepingWorkloadReader(ctx, holds, record_writer)
    command = _KeepingCommand(reader, keys, runner, holds, declared)
    return ScheduledRoll(
        workloads=workloads,
        applier=ResumableApplier(command, tags, workloads),
        pause=FileRollPause(ctx, records / PAUSE_FILE),
        holds=holds,
        day=day,
        gate=gate(
            window=lambda: ctx.value("roll_window"),
            day=day,
            runs=DelegationRunReader(ctx),
            member_prefix=member_prefix,
            record_writer=record_writer,
            drain_deployments=tuple(str(name) for name in drained),
        ),
        writer=writer(holds),
    )


__all__: list[str] = ["HandlerLabRollGate"]
