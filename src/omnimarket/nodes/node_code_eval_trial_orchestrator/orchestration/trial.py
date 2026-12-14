# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run a single, versioned code-eval exercise or rebuild its private evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path
from subprocess import SubprocessError
from typing import Literal
from uuid import UUID, uuid4

import yaml

from omnimarket.models.model_factor_arm import EnumArmLabel

from .trial_bridge import freeze_task
from .trial_case import TrialCase, historical_case
from .trial_context import ContextItem, prepare_trial_context, verify_trial_payload
from .trial_evidence import (
    ModelAssignment,
    ModelControl,
    ModelDesign,
    ModelReceipt,
    ModelTrialPlan,
    assignment_id,
    deliver,
    digest,
    initialize,
    read_evidence,
)
from .trial_provider import TrialProviderError, TrialReply
from .trial_report import replay, verify_offline


def design() -> ModelDesign:
    overlay = yaml.safe_load(
        Path(__file__).with_name("trial.yaml").read_text(encoding="utf-8")
    )
    return ModelDesign.model_validate(overlay["trial"])


def check_frozen_requests(plan: ModelTrialPlan) -> None:
    """Catch drift shared by both request builders, including schema and tool options."""
    fixtures = yaml.safe_load(
        Path(__file__).with_name("trial.yaml").read_text(encoding="utf-8")
    )["request_sha256"]
    expected = fixtures.get(plan.criterion)
    if not expected or any(
        not a.invalid and expected.get(a.arm.value) != a.request_hash
        for a in plan.assignments
    ):
        raise ValueError("provider request differs from frozen historical fixture")


def _payload(
    settings: ModelDesign, case: TrialCase, task: str, scope: tuple[str, ...]
) -> dict[str, object]:
    sources = "\n\n".join(
        f"---- {label} ----\n{text}" for label, text in case.source_files
    )
    prompt = f"{settings.instructions}\n\n{task}\n\nEditable scope: {', '.join(scope)}\n\n{sources}"
    return settings.provider.payload(prompt, settings.response_schema)


def _request(
    settings: ModelDesign, a: ModelAssignment, case: TrialCase
) -> dict[str, object]:
    unit = a.bridge(settings).prepare_unit()
    draft = unit.code_draft
    if (
        not draft
        or draft.backend_id != settings.provider.backend_id
        or draft.seed_files
        or draft.context_paths
        or draft.file_list
        or draft.writable_globs != case.writable_globs
        or draft.max_turns != 1
    ):
        raise ValueError("draft includes unexpected context or permissions")
    return _payload(settings, case, draft.task, draft.writable_globs)


def _fixture(settings: ModelDesign, a: ModelAssignment, case: TrialCase) -> str:
    return case.fixture_reply(settings.oracle[a.arm][a.replicate], str(a.call_id))


def _source_manifest(case: TrialCase) -> tuple[ContextItem, ...]:
    return tuple(
        ContextItem(
            "source",
            label,
            case.base_commit,
            hashlib.sha256(text.encode()).hexdigest(),
            len(text),
            (len(text) + 3) // 4,
        )
        for label, text in case.source_files
    )


def plan_trial(
    repo: Path,
    case: TrialCase,
    settings: ModelDesign,
    mode: Literal["synthetic", "live"],
    *,
    experiment: UUID,
    base: ModelControl,
    accepted: ModelControl,
) -> ModelTrialPlan:
    assignments: list[ModelAssignment] = []
    for arm in settings.arms:
        try:
            context = prepare_trial_context(
                repo,
                base_commit=case.base_commit,
                task=case.task,
                target_node=case.target_node,
                arm=arm.value,
                forbidden=case.forbidden,
            )
        except ValueError:
            # Never substitute the task-only arm when the planned material is missing.
            context = None
        material = (
            freeze_task(
                repo,
                ticket=case.ticket,
                base_commit=case.base_commit,
                item_id=case.item_id,
                check_file=case.check_file,
                task_text=context.task_text,
                writable_globs=context.writable_globs,
                context_pack_hash=context.context_pack_hash,
            )
            if context
            else None
        )
        for i in range(settings.replicates):
            a = ModelAssignment(
                run_id=assignment_id(experiment, settings, case.criterion, arm, i),
                arm=arm,
                replicate=i,
                material=material,
                manifest=context.manifest + _source_manifest(case) if context else (),
                request_hash="",
                fixture_hash=None,
                invalid=None if context else "missing_context",
            )
            if context:
                expected = _payload(
                    settings, case, context.task_text, case.writable_globs
                )
                actual = _request(settings, a, case)
                fingerprint = verify_trial_payload(
                    expected, actual, forbidden=case.forbidden
                )
                fixture = (
                    digest(_fixture(settings, a, case)) if mode == "synthetic" else None
                )
                a = a.model_copy(
                    update={"request_hash": fingerprint, "fixture_hash": fixture}
                )
            assignments.append(a)
    lock = repo / "uv.lock"
    return ModelTrialPlan(
        experiment=experiment,
        design=settings,
        mode=mode,
        ticket=case.ticket,
        criterion=case.criterion,
        toolchain=f"python-{platform.python_version()} / lock-{hashlib.sha256(lock.read_bytes()).hexdigest()}",
        base=base,
        accepted=accepted,
        assignments=tuple(assignments),
    )


def execute(plan: ModelTrialPlan, case: TrialCase, a: ModelAssignment) -> ModelReceipt:
    def receipt(reason: str, reply: TrialReply | None = None) -> ModelReceipt:
        return ModelReceipt(
            run_id=a.run_id,
            call_id=a.call_id,
            request_hash=a.request_hash,
            reply=reply,
            reason=reason,
            elapsed_ms=elapsed_ms,
        )

    elapsed_ms = None
    if a.invalid:
        return receipt(a.invalid)
    payload = _request(plan.design, a, case)
    if digest(payload) != a.request_hash:
        raise ValueError("request changed after assignment")
    if plan.mode == "synthetic":
        text = _fixture(plan.design, a, case)
        if digest(text) != a.fixture_hash:
            raise ValueError("fixture bound to another assignment")
        reply = TrialReply(text, None, None, None)
    else:
        start = time.monotonic()
        try:
            reply = plan.design.provider.invoke(
                payload, call_id=a.call_id, run_id=a.run_id
            )
        except TrialProviderError as error:
            elapsed_ms = round(1000 * (time.monotonic() - start))
            return receipt(error.reason, error.reply)
        except (RuntimeError, TimeoutError, OSError):
            # Never include raw provider errors or prompts in the report.
            elapsed_ms = round(1000 * (time.monotonic() - start))
            return receipt("provider_error")
        elapsed_ms = round(1000 * (time.monotonic() - start))
    diff = case.diff(reply.text)
    bridge = a.bridge(plan.design)
    score = bridge.score_request(diff)
    if score.draft_diff != diff or score.base_commit != case.base_commit:
        raise ValueError("scorer received different material")
    try:
        verdict = case.score(reply.text)
    except (RuntimeError, OSError, SubprocessError):
        return receipt("scorer_error", reply)
    if verdict.reason == "unsupported_edit":
        return receipt("unsupported_edit", reply)
    event = bridge.score_event(diff, verdict.passed)
    return receipt(verdict.reason, reply).model_copy(
        update={"event": event, "diff": diff}
    )


def run(
    repo: Path,
    ticket: str,
    path: Path,
    *,
    gate: Path | None = None,
    endpoint_sha256: str | None = None,
) -> None:
    settings = design()
    if gate:
        verified = verify_offline(gate)
        proof, _ = read_evidence(gate.resolve())
        check_frozen_requests(proof)
        if (
            proof.design != settings
            or not endpoint_sha256
            or verified["model"] != settings.provider.model
            or verified["revision"] != settings.provider.model_revision
        ):
            raise ValueError(
                "live pilot needs a matching offline model and endpoint pin"
            )
        settings = settings.model_copy(
            update={
                "provider": replace(settings.provider, endpoint_sha256=endpoint_sha256)
            }
        )
    case = historical_case(repo, ticket)

    def control(passed: bool) -> ModelControl:
        outcome = case.score(case.fixture_reply(passed, "control"))
        return ModelControl(**asdict(outcome))

    plan = plan_trial(
        repo,
        case,
        settings,
        "live" if gate else "synthetic",
        experiment=uuid4(),
        base=control(False),
        accepted=control(True),
    )
    check_frozen_requests(plan)
    initialize(path, plan)
    # Interleave arms. Rotate first position across replicates to limit order effects.
    by_cell = {(a.arm, a.replicate): a for a in plan.assignments}
    arms = settings.arms
    for i in range(settings.replicates):
        k = i % len(arms)
        for arm in arms[k:] + arms[:k]:
            a = by_cell[arm, i]
            r = execute(plan, case, a)
            deliver(path, a, r)
            if not gate and i == 0 and arm == EnumArmLabel.OFF:
                deliver(path, a, r)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("offline", "verify", "live", "report"))
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--ticket", default="OMN-22703")
    parser.add_argument("--gate", type=Path)
    parser.add_argument("--endpoint-sha256")
    args = parser.parse_args()
    path = args.evidence.resolve()
    if args.command in ("report", "verify"):
        result = verify_offline(path) if args.command == "verify" else replay(path)
        sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
        return
    if args.command == "live" and (not args.gate or not args.endpoint_sha256):
        parser.error("live requires --gate and --endpoint-sha256")
    if args.command == "offline" and (args.gate or args.endpoint_sha256):
        parser.error("offline never takes a live endpoint or gate")
    run(
        args.repo.resolve(),
        args.ticket,
        path,
        gate=args.gate,
        endpoint_sha256=args.endpoint_sha256,
    )


if __name__ == "__main__":
    main()
