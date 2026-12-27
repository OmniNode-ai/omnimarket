# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one landing state mirror pull from a launchd unit (OMN-27594).

The host installer's ``registry_module_tick`` runs
``python -m omnimarket.nodes.node_host_installer_landing_state_mirror_effect.runtime_landing_state_mirror --omni-home <root>
--state-dir <evidence dir>`` with ``ONEX_LANDING_STATE_SOURCE`` (``<ssh host>:<directory>`` of the lab copy; no default) in
the environment. The pull writes into ``$HOME/.local/state/omni/landing``; ``--state-dir`` is where ``last-run.json`` and
the run lock live. ``last-run.json`` is written by every run that took the lock, with ``ok`` false and the reason when
the pull was refused or failed. A second run while one holds the lock exits 0 at once.
Exit codes: 0 pulled or skipped, 1 a read or pull failed, 2 refused (setting or HOME missing or malformed),
3 a Mac controller agent is loaded, 4 a diverged file.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO, cast

from omnibase_core.container import ModelONEXContainer
from omnibase_core.resolution.resolver_handler import resolve_handler

from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_host_installer_landing_state_mirror_effect.handlers.handler_landing_state_mirror import (
    RUNNER_PROTOCOL,
    HandlerLandingStateMirror,
    Runner,
    run_command,
)
from omnimarket.nodes.node_host_installer_landing_state_mirror_effect.models.model_landing_state_mirror import (
    ModelLandingStateMirrorRequest,
    ModelLandingStateMirrorResult,
)

SOURCE_ENV = "ONEX_LANDING_STATE_SOURCE"
CONTROLLER_LABEL = "ai.omninode.landing-controller"
EVIDENCE_FILE = "last-run.json"


class _RunnerContainer:
    """The part of the container the handler uses, over the command runner this process was given."""

    def __init__(self, run: Runner) -> None:
        self._run = run

    def get_service(
        self, protocol_type: object, service_name: str | None = None
    ) -> object:
        if protocol_type is not RUNNER_PROTOCOL:
            raise LookupError(f"no service for {protocol_type}")
        return self._run


def _handle(
    run: Runner, request: ModelLandingStateMirrorRequest
) -> ModelLandingStateMirrorResult:
    """Resolve the handler the contract names, give it the container, and run one pull."""
    handler_class = resolve_handler(
        f"{HandlerLandingStateMirror.__module__}:{HandlerLandingStateMirror.__name__}"
    )
    handler = cast(
        HandlerLandingStateMirror,
        handler_class(cast(ModelONEXContainer, _RunnerContainer(run))),
    )
    return handler.handle(request)


def controller_loaded(run: Runner, uid: int) -> bool:
    return (
        run(["launchctl", "print", f"gui/{uid}/{CONTROLLER_LABEL}"], 15).returncode == 0
    )


def _say(stream: TextIO, text: str) -> None:
    stream.write(f"landing-state-mirror: {text}\n")


def _write_evidence(state_dir: Path, now: datetime, **fields: object) -> None:
    record = {"ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "phase": "end", **fields}
    tmp = state_dir / (EVIDENCE_FILE + ".tmp")
    tmp.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(state_dir / EVIDENCE_FILE)


def run_once(
    environ: Mapping[str, str],
    state_dir: Path,
    run: Runner = run_command,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    uid: int | None = None,
) -> int:
    home = environ.get("HOME", "").strip()
    source = environ.get(SOURCE_ENV, "").strip()
    if not home or not source:
        _say(
            sys.stderr,
            f"HOME and {SOURCE_ENV} (the lab copy, '<ssh host>:<directory>') are required",
        )
        return 2
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            _say(sys.stdout, "another run holds the lock; skipped")
            return 0
        try:
            result = _handle(
                run,
                ModelLandingStateMirrorRequest(
                    source=source,
                    destination=str(Path(home) / ".local/state/omni/landing"),
                    controller_loaded=controller_loaded(
                        run, os.getuid() if uid is None else uid
                    ),
                ),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _write_evidence(
                state_dir, now(), ok=False, source=source, reason=str(exc)[:300]
            )
            _say(sys.stderr, f"failed: {exc}")
            return 1
        _write_evidence(
            state_dir,
            now(),
            ok=result.exit_code == 0,
            source=source,
            code=result.exit_code,
            reason=result.reason,
            lab_tick=result.lab_tick,
            files=result.files,
        )
    if result.exit_code:
        _say(sys.stderr, f"refused ({result.exit_code}): {result.reason}")
    else:
        pulled = " ".join(f"{name}={what}" for name, what in result.files.items())
        _say(sys.stdout, f"pulled {source} newest_tick={result.lab_tick} {pulled}")
    return result.exit_code


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onex-landing-state-mirror")
    parser.add_argument(
        "--omni-home", help="registry root (the tick unit passes it; unused)"
    )
    parser.add_argument(
        "--state-dir", type=Path, required=True, help="Where last-run.json is written"
    )
    args = parser.parse_args(argv)
    return run_once(process_environment(), args.state_dir)


if __name__ == "__main__":
    raise SystemExit(main())
