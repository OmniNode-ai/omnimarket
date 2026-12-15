# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_landing_temporal_workflow <verb>``: the node's declared CLI.

Verbs:

* ``worker``: run the Temporal worker for the landing pass against a server (``--target-host``, ``--namespace``).
* ``start``: start one pass under the declared workflow id. While a pass with that id runs, it starts nothing and
  answers ``pass_running``: one pass at a time.
* ``decide``: a step command. Serves one tick through the landing bus tick node (node_pr_landing_bus_tick_effect): its
  overlay, its lease, its facts record and its decision node. It answers the tick's status and actions. A repeat
  delivery of the same step key answers what the first delivery recorded and serves no second tick.
* ``shadow``: run the landing shadow, at least six ticks over one recorded snapshot, and print how many decisions
  match the live decide function and each one that differs. It has no act step.
* ``shadow-tick``: a step command of the shadow. One tick's shadow decision compared with the live one.
* ``act``: a step command. Runs the declared act command for one action at most once: an intent mark is written before
  the command starts and a done mark after it finishes, so a redelivery after a worker died runs nothing again.

The act command is declared in the contract (``act_argv``); while it is empty the act step answers ``refused``, so this
node never merges anything in its deciding-only phase.

"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_landing_temporal_workflow.handlers.handler_landing_pass_act_guard import (
    HandlerLandingPassActGuard,
)
from omnimarket.nodes.node_landing_temporal_workflow.handlers.handler_landing_shadow_compare import (
    HandlerLandingShadowCompare,
)
from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_shadow import (
    ModelLandingShadowPlan,
    ModelLandingShadowStepInput,
    ModelLandingShadowTickRequest,
)
from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_temporal import (
    EnumLandingPassActOutcome,
    ModelLandingPassActAnswer,
    ModelLandingPassActGuardRequest,
    ModelLandingPassAction,
    ModelLandingPassDecision,
    ModelLandingPassPlan,
    ModelLandingPassStepInput,
    ModelLandingPassSteps,
)

NODE = "node_landing_temporal_workflow"
ENV_DECIDE_ARGV = "ONEX_LANDING_PASS_DECIDE_ARGV"
ENV_ACT_ARGV = "ONEX_LANDING_PASS_ACT_ARGV"
ENV_STEP_STATE_DIR = "ONEX_LANDING_PASS_STEP_STATE_DIR"
ENV_ACT_STATE_DIR = "ONEX_LANDING_PASS_ACT_STATE_DIR"


def contract_config() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["landing_temporal"])


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _argv(template: list[str]) -> tuple[str, ...]:
    """The contract's argv with ``{python}`` as this interpreter, so the worker runs the steps in its own venv."""
    return tuple(
        sys.executable if part == "{python}" else str(part) for part in template
    )


def build_plan(cfg: dict[str, Any]) -> ModelLandingPassPlan:
    steps = {name: _argv(list(argv)) for name, argv in cfg["steps"].items()}
    return ModelLandingPassPlan(
        steps=ModelLandingPassSteps(**steps),
        act_enabled=bool(cfg["act_enabled"]),
        act_kinds=tuple(str(k) for k in cfg["act_kinds"]),
        step_timeout_seconds=int(cfg["step_timeout_seconds"]),
        step_max_attempts=int(cfg["step_max_attempts"]),
    )


def _declared(
    environ: Mapping[str, str], env_name: str, cfg_key: str, cfg: dict[str, Any]
) -> tuple[str, ...]:
    raw = environ.get(env_name, "").strip()
    if raw:
        return tuple(str(p) for p in json.loads(raw))
    return _argv(list(cfg.get(cfg_key) or []))


def _state_dir(
    environ: Mapping[str, str], env_name: str, cfg_key: str, cfg: dict[str, Any]
) -> Path:
    directory = environ.get(env_name, "").strip()
    return Path(directory) if directory else Path.home() / str(cfg[cfg_key])


def _safe(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", key)


def _read_step_input() -> ModelLandingPassStepInput:
    return ModelLandingPassStepInput.model_validate_json(sys.stdin.read())


def _last_json(text: str) -> dict[str, Any] | None:
    lines = text.strip().splitlines()
    if not lines:
        return None
    try:
        loaded = json.loads(lines[-1])
    except json.JSONDecodeError:
        return None
    return dict(loaded) if isinstance(loaded, dict) else None


def serve_one_tick(
    step: ModelLandingPassStepInput, environ: Mapping[str, str]
) -> ModelLandingPassDecision:
    """One tick of the bus tick node, under a request whose id is fixed by the step key."""
    from omnimarket.models.landing_bus_tick import (
        EnumBusTickStatus,
        ModelLandingBusTickRequest,
    )
    from omnimarket.nodes.node_pr_landing_bus_tick_effect import (
        NodePrLandingBusTickEffect,
    )
    from omnimarket.nodes.node_pr_landing_bus_tick_effect.runtime_bus_tick import (
        build_log,
        load_bus_tick_overlay,
    )

    overlay = load_bus_tick_overlay()
    if overlay.act_enabled:
        return ModelLandingPassDecision(
            status="act_refused",
            detail="the bus tick overlay enables act mode; the decide step runs observe mode only",
            decided_at=_now(),
        )
    host = environ.get(overlay.host_env, "").strip()
    if not host:
        return ModelLandingPassDecision(
            status="overlay_refused",
            detail=f"the host identity variable {overlay.host_env} is unset or empty",
            decided_at=_now(),
        )
    correlation_id = uuid.uuid5(uuid.NAMESPACE_URL, f"landing-pass:{step.step_key}")
    request = ModelLandingBusTickRequest(
        correlation_id=correlation_id,
        scope=overlay.scope,
        requested_at=datetime.now(UTC),
        requested_by=NODE,
    )
    result = NodePrLandingBusTickEffect(
        overlay=overlay, host=host, log=build_log(overlay)
    ).handle(request)
    actions = (
        tuple(
            ModelLandingPassAction(kind=str(a.kind.value), subject=a.subject)
            for a in result.actions
        )
        if result.status is EnumBusTickStatus.COMPLETED
        else ()
    )
    detail = result.failure_detail or (
        result.failure_reason.value if result.failure_reason is not None else ""
    )
    return ModelLandingPassDecision(
        status=result.status.value,
        actions=actions,
        detail=str(detail or ""),
        correlation_id=str(correlation_id),
        decided_at=_now(),
    )


def cmd_decide(cfg: dict[str, Any], environ: Mapping[str, str]) -> int:
    step = _read_step_input()
    # Temporal delivers an activity at least once: a step key whose tick already finished answers what it recorded.
    memo = _state_dir(environ, ENV_STEP_STATE_DIR, "step_state_directory", cfg) / (
        _safe(step.step_key) + ".json"
    )
    if memo.is_file():
        sys.stdout.write(memo.read_text(encoding="utf-8").strip() + "\n")
        return 0
    argv = _declared(environ, ENV_DECIDE_ARGV, "decide_argv", cfg)
    if argv:
        proc = subprocess.run(
            argv,
            input=step.model_dump_json(),
            capture_output=True,
            text=True,
            timeout=int(cfg["step_timeout_seconds"]),
            check=False,
        )
        raw = _last_json(proc.stdout)
        if proc.returncode != 0 or raw is None:
            sys.stderr.write(
                f"{argv[0]} exited {proc.returncode}: {proc.stderr.strip()[-300:]}\n"
            )
            return 1
        decision = ModelLandingPassDecision.model_validate(raw)
    else:
        decision = serve_one_tick(step, environ)
    memo.parent.mkdir(parents=True, exist_ok=True)
    memo.write_text(decision.model_dump_json() + "\n", encoding="utf-8")
    sys.stdout.write(decision.model_dump_json() + "\n")
    return 0


def cmd_act(cfg: dict[str, Any], environ: Mapping[str, str]) -> int:
    step = _read_step_input()
    if step.action is None:
        raise SystemExit("refused: the act step needs an action")
    action = step.action
    argv = _declared(environ, ENV_ACT_ARGV, "act_argv", cfg)
    base = _state_dir(environ, ENV_ACT_STATE_DIR, "act_state_directory", cfg)
    intent = base / (_safe(action.key) + ".intent")
    done = base / (_safe(action.key) + ".done")
    guard = HandlerLandingPassActGuard().handle(
        ModelLandingPassActGuardRequest(
            action_key=action.key,
            intent_recorded=intent.is_file(),
            done_recorded=done.is_file(),
            act_declared=bool(argv),
        )
    )

    def answer(outcome: EnumLandingPassActOutcome, detail: str) -> int:
        sys.stdout.write(
            ModelLandingPassActAnswer(
                kind=action.kind, subject=action.subject, outcome=outcome, detail=detail
            ).model_dump_json()
            + "\n"
        )
        return 0

    if not guard.run:
        # A refusal, a finished act and an unfinished one are the pass's answer, never a failed attempt to retry.
        outcome = guard.outcome or EnumLandingPassActOutcome.REFUSED
        return answer(outcome, guard.detail)
    base.mkdir(parents=True, exist_ok=True)
    intent.write_text(f"{step.step_key} {_now()}\n", encoding="utf-8")
    proc = subprocess.run(
        argv,
        input=step.model_dump_json(),
        capture_output=True,
        text=True,
        timeout=int(cfg["step_timeout_seconds"]),
        check=False,
    )
    if proc.returncode != 0:
        # The command returned and said it failed: the action is open again for the next delivery.
        intent.unlink(missing_ok=True)
        sys.stderr.write(
            f"{argv[0]} exited {proc.returncode}: {proc.stderr.strip()[-300:]}\n"
        )
        return 1
    done.write_text(f"{step.step_key} {_now()}\n", encoding="utf-8")
    return answer(EnumLandingPassActOutcome.ACTED, proc.stdout.strip()[-300:])


def cmd_shadow_tick(environ: Mapping[str, str]) -> int:
    """A step command: one tick of the shadow. It reads the recorded snapshot and acts on nothing.

    The snapshot file is JSON: the controller's facts, or ``{"facts": <facts>, "live_actions": ["<kind>:<subject>"]}``
    when the live controller's own decision for that snapshot was recorded.
    """
    step = ModelLandingShadowStepInput.model_validate_json(sys.stdin.read())
    raw = json.loads(Path(step.snapshot_path).read_text(encoding="utf-8"))
    recorded = raw.get("live_actions") if "facts" in raw else None
    facts = raw.get("facts", raw)
    answer = HandlerLandingShadowCompare().handle(
        ModelLandingShadowTickRequest(
            tick=step.tick,
            facts_json=json.dumps(facts),
            fair_share=step.fair_share,
            live_actions=None if recorded is None else tuple(str(a) for a in recorded),
        )
    )
    sys.stdout.write(answer.model_dump_json() + "\n")
    return 0


async def _connect(target_host: str, namespace: str) -> Any:
    from temporalio.client import Client

    return await Client.connect(target_host, namespace=namespace)


async def run_worker(target_host: str, namespace: str, task_queue: str) -> None:
    from temporalio.worker import Worker

    from omnimarket.nodes.node_landing_temporal_workflow.handlers.temporal_landing_pass import (
        LandingPassStepActivity,
        LandingPassWorkflow,
        LandingShadowStepActivity,
        LandingShadowWorkflow,
    )

    client = await _connect(target_host, namespace)
    await Worker(
        client,
        task_queue=task_queue,
        workflows=[LandingPassWorkflow, LandingShadowWorkflow],
        activities=[
            LandingPassStepActivity(dict(process_environment())).landing_pass_step,
            LandingShadowStepActivity(dict(process_environment())).landing_shadow_step,
        ],
    ).run()


async def start_one(
    target_host: str, namespace: str, task_queue: str, workflow_id: str, wait: bool
) -> dict[str, Any]:
    from omnimarket.nodes.node_landing_temporal_workflow.handlers.temporal_landing_pass import (
        start_pass,
    )

    cfg = contract_config()
    client = await _connect(target_host, namespace)
    started = await start_pass(
        client, build_plan(cfg), workflow_id=workflow_id, task_queue=task_queue
    )
    out: dict[str, Any] = started.model_dump()
    if wait and started.started:
        result = await client.get_workflow_handle(
            workflow_id, run_id=started.run_id
        ).result()
        out["result"] = json.loads(str(result))
    return out


async def shadow_one(
    target_host: str,
    namespace: str,
    task_queue: str,
    workflow_id: str,
    snapshot: str,
    ticks: int,
    fair_share: bool,
) -> dict[str, Any]:
    """Run one shadow of ``ticks`` ticks over the recorded snapshot and answer its report."""
    from omnimarket.nodes.node_landing_temporal_workflow.handlers.temporal_landing_pass import (
        start_shadow,
    )

    client = await _connect(target_host, namespace)
    plan = ModelLandingShadowPlan(
        step=_argv(["{python}", "-m", NODE, "shadow-tick"]),
        snapshot_path=str(Path(snapshot).resolve()),
        ticks=ticks,
        fair_share=fair_share,
    )
    started = await start_shadow(
        client, plan, workflow_id=workflow_id, task_queue=task_queue
    )
    out: dict[str, Any] = started.model_dump()
    if started.started:
        result = await client.get_workflow_handle(
            workflow_id, run_id=started.run_id
        ).result()
        out["report"] = json.loads(str(result))
    return out


def main(argv: list[str] | None = None) -> int:
    cfg = contract_config()
    ap = argparse.ArgumentParser(prog=NODE)
    sub = ap.add_subparsers(dest="verb", required=True)
    for verb in ("worker", "start"):
        p = sub.add_parser(verb)
        p.add_argument("--target-host", required=True)
        p.add_argument("--namespace", default=cfg["namespace"])
        p.add_argument("--task-queue", default=cfg["task_queue"])
    sub.choices["start"].add_argument("--workflow-id", default=cfg["workflow_id"])
    sub.choices["start"].add_argument("--wait", action="store_true")
    shadow = sub.add_parser("shadow")
    shadow.add_argument("--target-host", required=True)
    shadow.add_argument("--namespace", default=cfg["namespace"])
    shadow.add_argument("--task-queue", default=cfg["task_queue"])
    shadow.add_argument("--workflow-id", default="onex-landing-shadow")
    shadow.add_argument("--snapshot", required=True)
    shadow.add_argument("--ticks", type=int, default=6)
    shadow.add_argument("--fair-share", action="store_true")
    for verb in ("decide", "act", "shadow-tick"):
        sub.add_parser(verb)
    args = ap.parse_args(argv)

    if args.verb == "decide":
        return cmd_decide(cfg, process_environment())
    if args.verb == "act":
        return cmd_act(cfg, process_environment())
    if args.verb == "shadow-tick":
        return cmd_shadow_tick(process_environment())
    if args.verb == "shadow":
        shadowed = asyncio.run(
            shadow_one(
                args.target_host,
                args.namespace,
                args.task_queue,
                args.workflow_id,
                args.snapshot,
                args.ticks,
                args.fair_share,
            )
        )
        sys.stdout.write(json.dumps(shadowed, sort_keys=True) + "\n")
        return 0 if shadowed.get("started") else 75
    if args.verb == "worker":
        asyncio.run(run_worker(args.target_host, args.namespace, args.task_queue))
        return 0
    out = asyncio.run(
        start_one(
            args.target_host,
            args.namespace,
            args.task_queue,
            args.workflow_id,
            args.wait,
        )
    )
    sys.stdout.write(json.dumps(out, sort_keys=True) + "\n")
    return 0 if out.get("started") else 75
