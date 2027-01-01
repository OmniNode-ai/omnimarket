# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21261 AC9: the Claude Code hook sends a cloud prompt the way `onex cloud delegate` does.

Run by `.github/workflows/release-check.yml` with the installed candidate's python:

    python tests/ci/release_check_hook_parity.py --onex <onex> --key-file <file> \
        --base-url <dev gateway> --out <proof dir> --prompt "<prompt>"

1. The hook's exact cloud command is read from the candidate's own hook code
   (`cloud_route.cloud_first`), with Cloud taken as on and nothing blocking it.
2. That command runs for real against the dev cloud as the test customer, and so does
   the same prompt typed the way a person types it (`onex cloud delegate PROMPT --json`).
3. `judge` compares them: no flag of the hook's own, the same task type, the same gate
   set (the rule names on each run's run.json), both completed, and a hook wait of at
   least the AC9 bound. Any refusal fails the step; parity.json keeps what was seen.
"""

from __future__ import annotations

import argparse
import inspect
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# AC9: "a delegated run lasting 90-240 seconds is answered, not timed out".
LONG_RUN_BOUND_S = 240
# AC9: "the hook injects no --criteria, --criteria-mode, --max-tokens, --task-type".
# The hook may add only what carries the run, never what changes it: these three.
HOOK_TRANSPORT_FLAGS = frozenset({"--json", "--output-dir", "--timeout"})


class _Recorder:
    """Stands in for the onex process: keeps the command, runs nothing."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], float]] = []

    def run(self, args: list[str], timeout_seconds: float) -> Any:
        from omnimarket.nodes.node_hook_delegate_effect.models import (
            EnumDelegateCliState,
            ModelDelegateCliRun,
        )

        self.calls.append((list(args), float(timeout_seconds)))
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout="{}"
        )


def hook_cloud_call(prompt: str) -> tuple[list[str], float]:
    """The cloud command the candidate's hook would run for this prompt, and its limit."""
    from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook
    from omnimarket.nodes.node_hook_delegate_effect.handlers import cloud_route

    # Typed as Any: the candidate is any omnimarket version, and its hook's signature
    # changed with OMN-27629 AC56 (cloud_first lost its intent argument).
    route: Any = cloud_route
    saved, blocker = route.cloud_saved, route.cloud_blocker
    route.cloud_saved = lambda *_a, **_k: True
    route.cloud_blocker = lambda *_a, **_k: None
    try:
        return _record_cloud_call(route, cli_claude_hook, prompt)
    finally:
        route.cloud_saved, route.cloud_blocker = saved, blocker


def _record_cloud_call(
    route: Any, cli_claude_hook: Any, prompt: str
) -> tuple[list[str], float]:
    recorder = _Recorder()
    # The hook's own limit, read the way the hook reads it.
    from omnimarket.handlers.operating_limits import read_limits
    from omnimarket.models.model_operating_limits import ModelDelegationHookLimits

    limits = read_limits("delegation_hook_limits", ModelDelegationHookLimits)
    limit = float(limits.timeout_s)
    if "intent" in inspect.signature(route.cloud_first).parameters:
        # A candidate from before OMN-27629 AC56 still picks a task type from the intent.
        from omnimarket.handlers.prompt_screening.task_intent_classifier import (
            TaskClassifier,
        )

        intent = TaskClassifier().is_delegatable(prompt).classified_intent
        route.cloud_first(recorder, prompt, intent, limit)
    else:
        route.cloud_first(recorder, prompt, limit)
    if len(recorder.calls) != 1:
        raise SystemExit(f"the hook made {len(recorder.calls)} cloud calls, expected 1")
    return recorder.calls[0][0], limit


def read_run(document: dict[str, Any]) -> dict[str, Any]:
    """The run.json the cloud command wrote next to its receipt, or {} when there is none."""
    run_dir = document.get("run_dir")
    if not run_dir:
        return {}
    path = Path(str(run_dir)) / "run.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _gates(run: dict[str, Any]) -> set[str]:
    return {
        str(e.get("rule")) for e in run.get("rule_evaluations") or [] if e.get("rule")
    }


def _wait(args: list[str]) -> int | None:
    value: str | None = None
    for at, arg in enumerate(args):
        if arg == "--timeout":
            value = args[at + 1] if at + 1 < len(args) else None
        elif arg.startswith("--timeout="):
            value = arg.split("=", 1)[1]
    try:
        return None if value is None else int(float(value))
    except ValueError:
        return None


def judge(
    *,
    hook_args: list[str],
    hook_doc: dict[str, Any],
    hook_run: dict[str, Any],
    direct_doc: dict[str, Any],
    direct_run: dict[str, Any],
    hook_limit_s: float,
) -> list[str]:
    """Every way the two runs differ that AC9 forbids; [] when they agree."""
    flags = sorted({a.split("=", 1)[0] for a in hook_args if a.startswith("--")})
    refusals = [
        f"the hook adds {flag} of its own; the person's command has none"
        for flag in flags
        if flag not in HOOK_TRANSPORT_FLAGS
    ]
    for side, doc in (("hook", hook_doc), ("direct", direct_doc)):
        if doc.get("status") != "completed":
            refusals.append(
                f"the {side} run did not complete: {doc.get('status')!r} {doc.get('failure_reason')!r}"
            )
    if not hook_doc.get("task_type") or not direct_doc.get("task_type"):
        refusals.append(
            f"a run recorded no task type: hook {hook_doc.get('task_type')!r}, "
            f"direct {direct_doc.get('task_type')!r}"
        )
    elif hook_doc.get("task_type") != direct_doc.get("task_type"):
        refusals.append(
            f"task type differs: hook {hook_doc.get('task_type')!r}, direct {direct_doc.get('task_type')!r}"
        )
    hook_gates, direct_gates = _gates(hook_run), _gates(direct_run)
    if not hook_gates and not direct_gates:
        refusals.append(
            "no gate was recorded on either run, so the gate set cannot be compared"
        )
    elif hook_gates != direct_gates:
        refusals.append(
            f"gate set differs: hook {sorted(hook_gates)}, direct {sorted(direct_gates)}"
        )
    wait = _wait(hook_args)
    if wait is None:
        refusals.append(
            "the hook's cloud command names no --timeout, so its wait is unknown"
        )
    elif wait < LONG_RUN_BOUND_S:
        refusals.append(
            f"the hook waits {wait} s for a cloud run; AC9 needs a run of up to {LONG_RUN_BOUND_S} s answered"
        )
    if hook_limit_s < LONG_RUN_BOUND_S:
        refusals.append(
            f"the hook itself gives up after {hook_limit_s:g} s; AC9 needs a run of up to {LONG_RUN_BOUND_S} s answered"
        )
    return refusals


def _run_cloud(
    onex: str, args: list[str], extra: list[str], out: Path
) -> tuple[dict[str, Any], float]:
    started = time.monotonic()
    done = subprocess.run(
        [onex, *args, *extra], capture_output=True, text=True, check=False
    )
    seconds = round(time.monotonic() - started, 1)
    document = parse_document(done.stdout) or {
        "status": f"exit {done.returncode}",
        "failure_reason": done.stderr[-400:],
    }
    out.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return document, seconds


def parse_document(stdout: str) -> dict[str, Any] | None:
    """The --json document: the last object that starts a line and runs to the end
    of the output, pretty-printed or on one line; None when there is none."""
    lines = stdout.splitlines()
    for at in reversed(range(len(lines))):
        if not lines[at].lstrip().startswith("{"):
            continue
        for text in ("\n".join(lines[at:]), lines[at]):
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return None


def _without_output_dir(args: list[str]) -> list[str]:
    if "--output-dir" not in args:
        return list(args)
    at = args.index("--output-dir")
    return args[:at] + args[at + 2 :]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--onex", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--prompt", required=True)
    given = parser.parse_args(argv)
    given.out.mkdir(parents=True, exist_ok=True)
    auth = ["--api-key-file", given.key_file, "--base-url", given.base_url]

    hook_args, limit = hook_cloud_call(given.prompt)
    hook_doc, hook_s = _run_cloud(
        given.onex,
        _without_output_dir(hook_args),
        ["--output-dir", str(given.out / "hook"), *auth],
        given.out / "hook.json",
    )
    direct_doc, direct_s = _run_cloud(
        given.onex,
        ["cloud", "delegate", given.prompt, "--json"],
        ["--output-dir", str(given.out / "direct"), *auth],
        given.out / "direct.json",
    )
    hook_run, direct_run = read_run(hook_doc), read_run(direct_doc)
    refusals = judge(
        hook_args=hook_args,
        hook_doc=hook_doc,
        hook_run=hook_run,
        direct_doc=direct_doc,
        direct_run=direct_run,
        hook_limit_s=limit,
    )
    record = {
        "prompt": given.prompt,
        "hook_args": [a if a != given.prompt else "<prompt>" for a in hook_args],
        "hook_limit_s": limit,
        "hook_seconds": hook_s,
        "direct_seconds": direct_s,
        "task_type": {
            "hook": hook_doc.get("task_type"),
            "direct": direct_doc.get("task_type"),
        },
        "gates": {
            "hook": sorted(_gates(hook_run)),
            "direct": sorted(_gates(direct_run)),
        },
        "hook_cli_parity_match": not refusals,
        "refusals": refusals,
    }
    (given.out / "parity.json").write_text(
        json.dumps(record, indent=2), encoding="utf-8"
    )
    print(json.dumps(record, indent=2))
    for refusal in refusals:
        print(f"::error::AC9: {refusal}")
    return 1 if refusals else 0


if __name__ == "__main__":
    sys.exit(main())
