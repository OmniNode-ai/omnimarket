# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The frozen execution matrix: refusals, rotated order and fake-arm execution."""

from __future__ import annotations

from collections import Counter

from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_request import (
    ModelEvalArm,
    ModelEvalCell,
    ModelEvalManifest,
    ModelEvalRecord,
    ModelRecordSummaryEvalRequest,
)

CellKey = tuple[str, str, int]


def evaluated_records(
    request: ModelRecordSummaryEvalRequest,
) -> tuple[ModelEvalRecord, ...]:
    manifest = request.manifest
    if request.mode == "dry_run":
        return manifest.development_records
    return manifest.test_records


def eligible_arms(
    manifest: ModelEvalManifest, record: ModelEvalRecord
) -> list[ModelEvalArm]:
    excluded = {(x.arm_id, x.kind) for x in manifest.exclusions}
    return [
        arm
        for arm in manifest.arms
        if (arm.arm_id, record.kind) not in excluded
        and (
            arm.stratum == "primary"
            or record.record_sha256 in manifest.reference_record_sha256s
        )
    ]


def replicates(manifest: ModelEvalManifest, record: ModelEvalRecord) -> range:
    return range(1, 3 if record.record_sha256 in manifest.repeat_record_sha256s else 2)


def set_refusals(request: ModelRecordSummaryEvalRequest) -> list[str]:
    """Refusals that hold before any call: overlap, late freeze, broken manifest."""
    manifest = request.manifest
    refusals: list[str] = []
    records = evaluated_records(request)
    if not records:
        refusals.append("no records to evaluate")
    for sha, count in Counter(r.record_sha256 for r in records).items():
        if count > 1:
            refusals.append(f"record listed twice: {sha}")
    for arm_id, count in Counter(a.arm_id for a in manifest.arms).items():
        if count > 1:
            refusals.append(f"arm listed twice: {arm_id}")
    if sum(a.is_incumbent for a in manifest.arms) > 1:
        refusals.append("more than one incumbent arm")
    planned = {p.kind for p in manifest.kind_plans}
    for kind in sorted({r.kind for r in records} - planned):
        refusals.append(f"no kind plan for {kind}")
    dev_hashes = {r.record_sha256 for r in manifest.development_records}
    dev_clusters = {r.cluster_id for r in manifest.development_records}
    for record in manifest.test_records:
        if record.record_sha256 in dev_hashes:
            refusals.append(f"test set holds development record {record.record_sha256}")
        elif record.cluster_id in dev_clusters:
            refusals.append(
                f"test record {record.record_sha256} shares development cluster "
                f"{record.cluster_id}"
            )
    if request.mode == "confirmatory":
        first = request.first_test_call_at
        if request.cells and first is None:
            refusals.append("first test call time is absent")
        if first is not None and manifest.frozen_at > first:
            refusals.append("manifest frozen after the first test call")
    return refusals


def run_fake_arms(
    request: ModelRecordSummaryEvalRequest,
) -> tuple[list[ModelEvalCell], list[str]]:
    """Run every eligible cell on its fake script, arm order starting at i mod k."""
    manifest = request.manifest
    cells: list[ModelEvalCell] = []
    refusals: set[str] = set()
    for index, record in enumerate(evaluated_records(request)):
        arms = eligible_arms(manifest, record)
        if not arms:
            continue
        start = index % len(arms)
        for position, arm in enumerate(arms[start:] + arms[:start]):
            script = arm.fake
            if script is None:
                refusals.add(f"no runner for arm {arm.arm_id} and no cells supplied")
                continue
            failed = bool(script.fail_every) and index % script.fail_every == 0
            rejected = bool(script.reject_every) and index % script.reject_every == 0
            for replicate in replicates(manifest, record):
                cells.append(
                    ModelEvalCell(
                        record_sha256=record.record_sha256,
                        arm_id=arm.arm_id,
                        replicate=replicate,
                        source_sha256=record.record_sha256,
                        position=position,
                        attempts=min(1, arm.max_attempts),
                        raw_strict_pass=not failed,
                        accepted=not (failed or rejected),
                        shipped=not (failed or rejected),
                        input_tokens=script.input_tokens,
                        output_tokens=script.output_tokens,
                        reasoning_tokens=script.reasoning_tokens,
                        cache_read_tokens=script.cache_read_tokens,
                        cache_write_tokens=script.cache_write_tokens,
                        seconds=script.seconds,
                    )
                )
    return cells, sorted(refusals)


def matrix_refusals(
    request: ModelRecordSummaryEvalRequest, cells: list[ModelEvalCell]
) -> list[str]:
    """Every expected cell exactly once, none other, same source, within its graph."""
    manifest = request.manifest
    expected: set[CellKey] = {
        (record.record_sha256, arm.arm_id, replicate)
        for record in evaluated_records(request)
        for arm in eligible_arms(manifest, record)
        for replicate in replicates(manifest, record)
    }
    seen = Counter((c.record_sha256, c.arm_id, c.replicate) for c in cells)
    refusals = [f"missing cell {key}" for key in sorted(expected - set(seen))]
    refusals += [
        f"excluded or unknown cell {key}" for key in sorted(set(seen) - expected)
    ]
    refusals += [f"duplicate cell {key}" for key, n in sorted(seen.items()) if n > 1]
    limits = {a.arm_id: a.max_attempts for a in manifest.arms}
    for cell in cells:
        if cell.source_sha256 != cell.record_sha256:
            refusals.append(
                f"source hash changed for {cell.record_sha256} on {cell.arm_id}"
            )
        if cell.attempts > limits.get(cell.arm_id, 0):
            refusals.append(
                f"attempts exceed the graph for {cell.record_sha256} on {cell.arm_id}"
            )
    return refusals
