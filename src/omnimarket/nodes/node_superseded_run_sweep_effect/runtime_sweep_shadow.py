# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_superseded_run_sweep_effect.runtime_sweep_shadow <verb>``: the sweep's shadow step (OMN-27690).

* ``shadow-step``: a step command of the landing pass. It reads the sweep request the controller wrote for that tick,
  runs ``shadow-run`` under the controller tick's environment (where the controller's own sweep gets its credentials),
  appends the record to the record file and answers it. It cancels nothing.
* ``shadow-run``: the child. One sweep step request on stdin, one dry-run record out.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import uuid
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.controller_tick_environment import controller_tick_environment
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.superseded_run.model_superseded_run_sweep_shadow import (
    ModelSupersededRunSweepShadowRecord,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.handlers.handler_superseded_run_sweep import (
    HandlerSupersededRunSweep,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.models import (
    ModelSupersededRunSweepStepRequest,
    ModelSweepShadowStepInput,
    ModelSweepShadowTickCommand,
)

NODE_MODULE = "omnimarket.nodes.node_superseded_run_sweep_effect"


def shadow_settings() -> dict[str, Any]:
    text = (
        resources.files(NODE_MODULE)
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["sweep_shadow"])


def shadow_step(
    step: ModelSweepShadowStepInput,
    settings: Mapping[str, Any],
    environ: Mapping[str, str],
) -> ModelSupersededRunSweepShadowRecord:
    """The record of one tick: run over the controller's request of that tick, else say why nothing ran."""

    def unrun(status: str, detail: str) -> ModelSupersededRunSweepShadowRecord:
        return ModelSupersededRunSweepShadowRecord.model_validate(
            {
                "tick": step.tick,
                "step_key": step.step_key,
                "status": status,
                "detail": detail,
            }
        )

    override = environ.get(str(settings["tick_command_env"]), "").strip()
    path = (
        Path(override)
        if override
        else Path(environ["HOME"]) / str(settings["tick_command"])
    )
    try:
        command = ModelSweepShadowTickCommand.model_validate_json(
            path.read_text(encoding="utf-8")
        )
        asked = json.loads(
            (Path(command.state_dir) / str(settings["request_file"])).read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError) as exc:
        return unrun("not_run", f"no sweep request read: {type(exc).__name__}")
    if asked.get("tick") != step.tick:
        return unrun(
            "not_run",
            f"the controller's newest sweep request is of tick {asked.get('tick')}: it started none this tick",
        )
    request = ModelSupersededRunSweepStepRequest(
        correlation_id=uuid.uuid5(uuid.NAMESPACE_URL, f"sweep-shadow:{step.step_key}"),
        tick=step.tick,
        heads=asked.get("heads") or {},
        budget_s=float(settings["budget_s"]),
        workers=int(settings["workers"]),
        run_timeout_s=float(settings["run_timeout_s"]),
        dry_run=True,
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-m", f"{NODE_MODULE}.runtime_sweep_shadow", "shadow-run"],
            input=request.model_dump_json(),
            env={
                **environ,
                **controller_tick_environment(command.env_files, command.env),
            },
            capture_output=True,
            text=True,
            timeout=int(settings["child_timeout_seconds"]),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return unrun("error", "the shadow sweep outlived its child timeout")
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or not lines:
        return unrun("error", f"exit {proc.returncode}: {proc.stderr.strip()[-300:]}")
    record = ModelSupersededRunSweepShadowRecord.model_validate_json(lines[-1])
    return record.model_copy(update={"step_key": step.step_key})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="node_superseded_run_sweep_effect")
    ap.add_argument("verb", choices=("shadow-step", "shadow-run"))
    verb = ap.parse_args(argv).verb
    if verb == "shadow-run":
        request = ModelSupersededRunSweepStepRequest.model_validate_json(
            sys.stdin.read()
        )
        sweeper = HandlerSupersededRunSweep(ModelONEXContainer())
        record = asyncio.run(sweeper.shadow(request))
    else:
        environ = process_environment()
        settings = shadow_settings()
        step = ModelSweepShadowStepInput.model_validate_json(sys.stdin.read())
        record = shadow_step(step, settings, environ)
        record_file = Path(environ["HOME"]) / str(settings["record_file"])
        record_file.parent.mkdir(parents=True, exist_ok=True)
        with record_file.open("a", encoding="utf-8") as fh:
            fh.write(record.model_dump_json() + "\n")
    sys.stdout.write(record.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
