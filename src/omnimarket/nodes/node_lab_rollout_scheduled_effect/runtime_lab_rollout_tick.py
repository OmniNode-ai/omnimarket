# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One run of the lab rollout, the unit the host installer renders on the host that reaches the lab cluster (OMN-27589).

The runtime builds the rollout handler with no settings and no ports, so inside the runtime it logs "not bound" and
never rolls; nothing else called ``create_handler``. This module is that caller. The unit starts it through the host
store reader (the unit's ``store_environment``), which puts every settings-store key the node contract declares into
this process's environment, so no value sits in a file on the host. It runs commands with the host's own tools, runs
one due tick, marks ``--state-dir`` as the scheduled rollout's, writes ``last-run.json`` under ``--state-dir`` and exits 0 when the run completed (a roll, or nothing
to roll), 1 when it failed and 3 when the settings are not bound. ``--probe`` reads the settings and runs nothing.

``--record-running TAG``, started the same way with the unit's ``--state-dir``, records a build applied outside the
scheduled roll as proven (OMN-28156): it rolls nothing, exits 0 when it recorded the tag and 1 when it refused.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.host_store_environment import host_store_environment
from omnimarket.handlers.ledger_append_via_node import (
    HOST_BUS_APPEND_COMMAND_ENV,
    append_row_via_bus,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_status,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_alert_channel import (
    AlertChannelSender,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileBranchPin,
    FileFailedRollAlarm,
    FilePinAlarm,
    FileRollHold,
    FileRollWait,
    ModelCommandResult,
    RollLockBusyError,
    roll_lock,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_proven_build import (
    FileProvenBuild,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    create_record_proven_handler,
    load_lab_alarm_channel_settings,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelRecordProvenBuildRequest,
)

EXIT_COMPLETED = 0
EXIT_FAILED = 1
EXIT_UNREADABLE = 3

#: The state-directory files a scheduled run and a branch deploy share (OMN-27589).
ROLL_LOCK_FILE = "roll.lock"
BRANCH_PIN_FILE = "branch-pin.json"
#: A recorded roll hold: the namespace takes no roll until the newest build holds its commit or it expires.
ROLL_WAIT_FILE = "roll-hold.json"
#: The build this namespace last passed its check on, which another namespace's update may follow (OMN-28156).
PROVEN_BUILD_FILE = "proven-build.json"
#: Every scheduled tick writes this into the state directory it uses. A branch deploy or release refuses a directory
#: without it, because the roll lock and the branch pin in another directory are ones the scheduled rollout never reads.
SCHEDULED_MARK_FILE = "scheduled-rollout-mark.json"
#: Set by the unit of a namespace that follows another one: the name of that unit's state directory, beside this one.
FOLLOWS_ENV = "LAB_ROLLOUT_FOLLOWS"


class StoreSettingsReader:
    """The declared keys as the host store reader put them in the environment; an absent key reads as unset."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = dict(values)

    def read(self, key_name: str) -> str | None:
        return self._values.get(key_name)


class SubprocessCommandPort:
    """Runs a command with a base environment plus the call's own, under one bound.

    The base is this process's environment without the settings-store keys, so no command inherits a credential the
    store reader put here; a command that needs the cluster gets its kubeconfig file from the port, per call.
    """

    def __init__(self, timeout_s: int, base_env: Mapping[str, str]) -> None:
        self._timeout_s = timeout_s
        self._base_env = dict(base_env)

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        done = subprocess.run(
            list(argv),
            input=stdin,
            capture_output=True,
            text=True,
            env={**self._base_env, **env},
            timeout=self._timeout_s,
            check=False,
        )
        if done.returncode != 0:
            sys.stderr.write(
                f"{Path(argv[0]).name} exited {done.returncode}: {done.stderr[-2000:]}\n"
            )
        return ModelCommandResult(
            returncode=done.returncode, stdout=done.stdout, stderr=done.stderr
        )


def owner_row_writer(
    environ: Mapping[str, str],
) -> Callable[[str, uuid.UUID], tuple[bool, str]]:
    """The failed-roll owner row's append, over the bus command the unit declares; with none, nothing is sent."""

    def append(row: str, request_id: uuid.UUID) -> tuple[bool, str]:
        command_env = runtime_lab_rollout_status.COMMAND_ENV
        if command_env not in environ and HOST_BUS_APPEND_COMMAND_ENV not in environ:
            return False, "the unit declares no ledger bus append command"
        return append_row_via_bus(
            row,
            lane=runtime_lab_rollout_status.LANE,
            request_id=request_id,
            command_env=command_env,
            environ=environ,
        )

    return append


def run_once(
    *,
    environ: Mapping[str, str],
    now: datetime,
    state_dir: Path | None,
    command_timeout_s: int,
    probe: bool = False,
    registry_root: Path | None = None,
) -> int:
    """Read the settings, run one tick, write the evidence file, return the exit code."""
    keys = load_lab_rollout_keys()
    values = {key: environ[key] for key in keys.values() if key in environ}
    missing = sorted(key for key in keys.values() if not values.get(key, "").strip())
    reading: dict[str, object] = {"ran_at": now.isoformat(), "unset_keys": missing}
    if probe:
        sys.stdout.write(f"PROBE unset_keys={','.join(missing) or 'none'}\n")
        return EXIT_COMPLETED
    if state_dir is None:
        sys.stderr.write("--state-dir is required for a run\n")
        return EXIT_UNREADABLE
    # Before the lock, so a tick that finds a deploy holding it, or one with unbound settings, still marks.
    _write(state_dir, SCHEDULED_MARK_FILE, {"marked_at": now.isoformat()})
    followed = environ.get(FOLLOWS_ENV, "").strip()
    alert_library, alert_timeout_s = load_lab_alarm_channel_settings()
    inherited = {k: v for k, v in environ.items() if k not in set(keys.values())}
    handler = create_handler(
        reader=StoreSettingsReader(values),
        runner=SubprocessCommandPort(
            command_timeout_s,
            inherited,
        ),
        clock=lambda: datetime.now(UTC),
        hold=FileRollHold(state_dir / "held-roll.json"),
        pin=FileBranchPin(state_dir / BRANCH_PIN_FILE),
        wait=FileRollWait(state_dir / ROLL_WAIT_FILE),
        backup_alarm=FilePinAlarm(state_dir / "backup-wait-alarm.json"),
        pin_alarm=FilePinAlarm(state_dir / "pin-alarm.json"),
        proven=FileProvenBuild(state_dir / PROVEN_BUILD_FILE),
        registry_root=registry_root,
        lag_alarm=FilePinAlarm(state_dir / "merged-lag-alarm.json"),
        runtime_lag_alarm=FilePinAlarm(state_dir / "runtime-lag-alarm.json"),
        alarm_state=FileFailedRollAlarm(state_dir / "failed-roll-alarm.json"),
        alarm_send=AlertChannelSender(
            inherited,
            registry_root=registry_root,
            log=state_dir / "alert-delivery-failures.log",
            library=alert_library,
            timeout_s=alert_timeout_s,
        ),
        alarm_gate_file=state_dir / "alarm-post-gate.json",
        alarm_owner_row=owner_row_writer(environ),
        follows=(
            FileProvenBuild(state_dir.parent / followed / PROVEN_BUILD_FILE)
            if followed
            else None
        ),
    )
    tick = ModelRuntimeTick(
        now=now,
        tick_id=uuid.uuid4(),
        sequence_number=1,
        scheduled_at=now,
        correlation_id=uuid.uuid4(),
        scheduler_id="host:lab-rollout",
        tick_interval_ms=1000,
    )
    try:
        with roll_lock(state_dir / ROLL_LOCK_FILE, 0):
            event = handler.handle(tick)
    except RollLockBusyError:
        # A branch deploy is applying: this run rolls nothing and the next one reads the pin it leaves.
        reading["outcome"] = "completed"
        reading["detail"] = "no roll; a branch deploy holds the roll lock"
        reading["exit_code"] = EXIT_COMPLETED
        _write(state_dir, "last-run.json", reading)
        sys.stdout.write(json.dumps(reading) + "\n")
        return EXIT_COMPLETED
    if event is None:
        code = EXIT_UNREADABLE
        reading["detail"] = "the rollout settings are not bound (no namespace key)"
    else:
        code = EXIT_COMPLETED if event.outcome == "completed" else EXIT_FAILED
        reading["outcome"] = event.outcome
        reading["detail"] = event.detail
    reading["exit_code"] = code
    _write(state_dir, "last-run.json", reading)
    sys.stdout.write(json.dumps(reading) + "\n")
    return code


def record_running(
    tag: str,
    *,
    environ: Mapping[str, str],
    now: datetime,
    state_dir: Path | None,
    command_timeout_s: int,
) -> int:
    """Record ``tag`` as this namespace's proven build if it is running and passes the check; return the exit code.

    It takes the roll lock, so no roll runs under it, and leaves ``last-run.json`` to the scheduled run.
    """
    if state_dir is None or not (state_dir / SCHEDULED_MARK_FILE).is_file():
        sys.stderr.write(
            f"--state-dir must be the scheduled unit's: it holds no {SCHEDULED_MARK_FILE}\n"
        )
        return EXIT_FAILED
    keys = load_lab_rollout_keys()
    handler = create_record_proven_handler(
        reader=StoreSettingsReader(
            {key: environ[key] for key in keys.values() if key in environ}
        ),
        runner=SubprocessCommandPort(
            command_timeout_s,
            {k: v for k, v in environ.items() if k not in set(keys.values())},
        ),
        proven=FileProvenBuild(state_dir / PROVEN_BUILD_FILE),
        clock=lambda: now,
    )
    if handler is None:
        sys.stderr.write("the rollout settings are not bound (no namespace key)\n")
        return EXIT_UNREADABLE
    try:
        with roll_lock(state_dir / ROLL_LOCK_FILE, 0):
            result = handler.handle(ModelRecordProvenBuildRequest(tag=tag))
    except RollLockBusyError:
        sys.stderr.write("a roll or branch deploy holds the roll lock; try again\n")
        return EXIT_FAILED
    sys.stdout.write(result.model_dump_json() + "\n")
    return EXIT_COMPLETED if result.recorded else EXIT_FAILED


def _write(state_dir: Path, name: str, reading: Mapping[str, object]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    held = state_dir / f"{name}.tmp"
    held.write_text(json.dumps(reading), encoding="utf-8")
    held.replace(state_dir / name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick",
        description=__doc__,
    )
    parser.add_argument("--omni-home", dest="registry_root", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--command-timeout-seconds", type=int, default=2400)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--record-running", metavar="TAG")
    args = parser.parse_args(argv)
    if args.record_running is not None:
        return record_running(
            args.record_running,
            environ=host_store_environment(),
            now=datetime.now(UTC),
            state_dir=args.state_dir,
            command_timeout_s=args.command_timeout_seconds,
        )
    return run_once(
        environ=host_store_environment(),
        now=datetime.now(UTC),
        state_dir=args.state_dir,
        command_timeout_s=args.command_timeout_seconds,
        probe=args.probe,
        registry_root=args.registry_root,
    )


if __name__ == "__main__":
    sys.exit(main())
