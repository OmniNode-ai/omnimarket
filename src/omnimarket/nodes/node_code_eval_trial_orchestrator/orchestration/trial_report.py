# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fold private receipts into a descriptive, non-promoting held-check report."""

from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path
from uuid import UUID

from omnimarket.models.model_factor_arm import EnumArmLabel

from .trial_evidence import (
    ModelAssignment,
    ModelReceipt,
    ModelTrialPlan,
    digest,
    read_evidence,
)


def _check(plan: ModelTrialPlan, a: ModelAssignment, r: ModelReceipt) -> bool | None:
    if (r.run_id, r.call_id, r.request_hash) != (a.run_id, a.call_id, a.request_hash):
        raise ValueError("receipt identity mismatch")
    if a.invalid:
        if r.reply or r.event or r.reason != a.invalid:
            raise ValueError("invalid assignment reported a reply")
        return None
    if plan.mode == "synthetic" and (
        r.reply is None or digest(r.reply.text) != a.fixture_hash
    ):
        raise ValueError("wrong synthetic response for assignment")
    if plan.mode == "live" and r.reply:
        expected = hashlib.sha256(r.reply.text.encode()).hexdigest()
        if r.reply.request_id != str(a.call_id) or (
            r.reply.output_hash != expected
            and not (
                r.reason == "empty_reply"
                and not r.reply.text
                and not r.reply.output_hash
            )
        ):
            raise ValueError("live response belongs to another call")
    if r.event is None:
        if plan.mode != "live" or r.reason not in {
            "provider_error",
            "output_limit",
            "empty_reply",
            "unconfirmed_reply",
            "scorer_error",
            "unsupported_edit",
        }:
            raise ValueError("unexpected missing score")
        return None
    if r.reply is None or not a.material:
        raise ValueError("score with no reply or task")
    row = a.bridge(plan.design).project(r.diff, r.event)
    if (
        row.run_id != str(a.run_id)
        or row.context_factor_subset != a.arm
        or row.replicate != a.replicate
        or row.context_pack_hash != a.material.context_pack_hash
        or row.final_success != (r.reason == "passed")
    ):
        raise ValueError("row does not match original assignment")
    if (
        plan.mode == "synthetic"
        and row.final_success != plan.design.oracle[a.arm][a.replicate]
    ):
        raise ValueError("handwritten outcome mismatch")
    return row.final_success


def project(
    plan: ModelTrialPlan, receipts: dict[UUID, ModelReceipt]
) -> dict[str, object]:
    """Assigned is the fixed denominator. Missing observations are reported separately."""
    if set(receipts).difference(a.run_id for a in plan.assignments):
        raise ValueError("foreign receipt")
    arms: dict[str, dict[str, object]] = {}
    passes: dict[EnumArmLabel, int] = {}
    mapping = []
    for arm in plan.design.arms:
        results: list[bool | None] = []
        reasons: Counter[str] = Counter()
        tokens: list[int] = []
        cost: list[float] = []
        for a in sorted(
            (s for s in plan.assignments if s.arm == arm), key=lambda s: s.replicate
        ):
            r = receipts.get(a.run_id)
            result = _check(plan, a, r) if r else None
            results.append(result)
            reasons[r.reason if r else "missing_receipt"] += 1
            mapping.append(
                [
                    str(a.run_id),
                    str(a.call_id),
                    a.request_hash,
                    digest(r.model_dump(mode="json")) if r else None,
                    result,
                ]
            )
            if r and r.reply:
                if (
                    r.reply.input_tokens is not None
                    and r.reply.output_tokens is not None
                ):
                    tokens.append(r.reply.input_tokens + r.reply.output_tokens)
                if r.reply.cost_usd is not None:
                    cost.append(r.reply.cost_usd)
        n = len(results)
        passes[arm] = results.count(True)
        arms[arm.value] = {
            "assigned": n,
            "scored": n - results.count(None),
            "checks_executed": reasons["passed"] + reasons["check_failed"],
            "passed": passes[arm],
            "by_replicate": results,
            "outcomes": dict(reasons),
            "usage_known": len(tokens),
            "tokens": sum(tokens) if len(tokens) == n else None,
            "cost_usd": sum(cost) if len(cost) == n else None,
        }
    comparisons = {}
    for label, (a1, a2) in (
        ("primary", plan.design.primary),
        ("secondary", plan.design.secondary),
    ):
        complete = all(
            arms[arm.value]["scored"] == plan.design.replicates for arm in (a1, a2)
        )
        comparisons[label] = {
            "arms": [a1.value, a2.value],
            "difference_in_passes": passes[a1] - passes[a2] if complete else None,
        }
    p = plan.design.provider
    return {
        "mode": plan.mode,
        "experiment": str(plan.experiment),
        "model": p.model,
        "revision": p.model_revision,
        "ticket": plan.ticket,
        "criterion": plan.criterion,
        "toolchain": plan.toolchain,
        "controls": {
            "base": plan.base.model_dump(),
            "accepted": plan.accepted.model_dump(),
        },
        "assigned": len(plan.assignments),
        "received": len(receipts),
        "arms": arms,
        "comparisons": comparisons,
        "mapping_sha256": digest(mapping),
        "promotion_allowed": False,
    }


def replay(path: Path) -> dict[str, object]:
    return project(*read_evidence(path.resolve()))


def verify_offline(path: Path) -> dict[str, object]:
    """A count-preserving corruption must fail even with a recomputed storage checksum."""
    plan, receipts = read_evidence(path.resolve())
    if (
        plan.mode != "synthetic"
        or plan.design.replicates != 3
        or len(receipts) != 9
        or any(a.invalid for a in plan.assignments)
    ):
        raise ValueError("nine complete synthetic assignments required")
    report = project(plan, receipts)
    a, b = sorted(
        (a for a in plan.assignments if a.arm == EnumArmLabel.OFF),
        key=lambda a: a.replicate,
    )[:2]
    left, right = receipts[a.run_id], receipts[b.run_id]
    for field in ("reply", "event"):
        corrupted = {
            **receipts,
            a.run_id: left.model_copy(update={field: getattr(right, field)}),
            b.run_id: right.model_copy(update={field: getattr(left, field)}),
        }
        try:
            project(plan, corrupted)
        except ValueError:
            continue
        raise ValueError(f"accepted swapped {field}")
    return report
