# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One apply of the tracked lab-checks manifests, the unit the host installer renders (OMN-28166).

``... runtime_lab_checks_rollout --omni-home PATH --state-dir PATH``, started through the host store reader, which puts
the checks-deploy login and the lab rollout's apply command in this process's environment. It writes ``last-run.json``
under ``--state-dir`` and exits 0 when everything was applied, 1 when an object was not (each is named) and 3 when
nothing could be read. ``--probe`` reads the settings and runs nothing.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from math import ceil
from pathlib import Path
from subprocess import TimeoutExpired
from time import monotonic
from typing import Any

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.handlers.host_store_environment import host_store_environment
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.models.model_operating_limits import ModelLabChecksRolloutLimits
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutConfigError,
    LabRolloutContext,
    ModelCommandResult,
    ProtocolCommandRunner,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_checks_rollout import (
    HandlerLabChecksRollout,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_checks_rollout import (
    ModelLabChecksRolloutRequest,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    EXIT_COMPLETED,
    EXIT_FAILED,
    EXIT_UNREADABLE,
    StoreSettingsReader,
    SubprocessCommandPort,
)


class _WithinRun:
    """Each command gets what is left of the run at most; with nothing left it is not started, and its object is named.

    So the record is written before the unit's own bound ends the process, however many commands hang.
    """

    def __init__(
        self,
        runner_for: Callable[[int], ProtocolCommandRunner],
        *,
        run_seconds: int,
        command_seconds: int,
    ) -> None:
        self._runner_for = runner_for
        self._run_seconds = run_seconds
        self._command_seconds = command_seconds
        self._ends = monotonic() + run_seconds

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        left = ceil(self._ends - monotonic())
        if left <= 0:
            raise LabRolloutCommandError(
                f"{argv[0]} not started: the run's {self._run_seconds} s are spent"
            )
        runner = self._runner_for(min(left, self._command_seconds))
        return runner.run(argv, env=env, stdin=stdin)


def _container(ctx: LabRolloutContext) -> ModelONEXContainer:
    """A container with the run's context bound, which the handler resolves it from."""
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=LabRolloutContext, instance=ctx
        )
    )
    return container


def _declared() -> dict[str, Any]:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_lab_rollout_scheduled_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    block: dict[str, Any] = contract["config"]["lab_checks_rollout"]
    return block


def _flag(command: str, flag: str) -> str:
    words = shlex.split(command)
    if flag in words[:-1]:
        return words[words.index(flag) + 1]
    raise LabRolloutCommandError(f"the apply command names no {flag}")


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: ProtocolCommandRunner | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_checks_rollout",
        description=__doc__,
    )
    parser.add_argument("--omni-home", dest="registry_root", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--command-timeout-seconds", type=int, default=300)
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args(argv)
    declared = _declared()
    keys: dict[str, str] = declared["settings_store"]
    environ = host_store_environment() if environ is None else environ
    unset = sorted(k for k in keys.values() if not environ.get(k, "").strip())
    if args.probe:
        sys.stdout.write(f"PROBE unset_keys={','.join(unset) or 'none'}\n")
        return EXIT_COMPLETED
    if args.state_dir is None:
        sys.stderr.write("--state-dir is required for a run\n")
        return EXIT_UNREADABLE
    base_env = {k: v for k, v in environ.items() if k not in set(keys.values())}
    reading: dict[str, object] = {"ran_at": datetime.now(UTC).isoformat()}
    try:
        limits = read_limits(
            declared["limits_record"], ModelLabChecksRolloutLimits, host_files=True
        )
        within_run = _WithinRun(
            lambda seconds: runner or SubprocessCommandPort(seconds, base_env),
            run_seconds=limits.run_seconds,
            command_seconds=args.command_timeout_seconds,
        )
        ctx = LabRolloutContext(StoreSettingsReader(environ), keys, within_run)
        command = ctx.value("apply_command")
        # The manifests sit beside the apply script the lab rollout runs, in a directory named after their namespace.
        overlay = Path(_flag(command, "--script")).parent
        handler = HandlerLabChecksRollout(_container(ctx))
        receipt = handler.handle(
            ModelLabChecksRolloutRequest(
                overlay_clone=Path(_flag(command, "--overlay-clone")),
                ref=_flag(command, "--ref"),
                directory=str(overlay / declared["namespace"]),
                namespace=declared["namespace"],
            )
        )
    except LimitsUnreadError as exc:
        code = EXIT_UNREADABLE
        reading["detail"] = str(exc)
    except LabRolloutConfigError as exc:
        code = EXIT_UNREADABLE
        reading["detail"] = f"a setting is not bound: {exc}"
    except (LabRolloutCommandError, TimeoutExpired) as exc:
        code = EXIT_UNREADABLE
        reading["detail"] = str(exc)
    else:
        code = EXIT_FAILED if receipt.not_applied else EXIT_COMPLETED
        reading.update(receipt.model_dump(mode="json"))
        for item in receipt.not_applied:
            sys.stderr.write(f"NOT APPLIED {item.name}: {item.reason}\n")
    reading["exit_code"] = code
    args.state_dir.mkdir(parents=True, exist_ok=True)
    held = args.state_dir / "last-run.json.tmp"
    held.write_text(json.dumps(reading), encoding="utf-8")
    held.replace(args.state_dir / "last-run.json")
    sys.stdout.write(json.dumps(reading) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
