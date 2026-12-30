# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Private, write-once trial evidence. A report never needs git, the lab or a model."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal, Self
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_code_score import ModelCodeScored
from omnimarket.models.model_factor_arm import EnumArmLabel

from .trial_bridge import ModelTrialMaterial, TrialBridge
from .trial_context import ContextItem, PreparedContext
from .trial_provider import PinnedProvider, TrialReply


def digest(value: object) -> str:
    data = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(data.encode()).hexdigest()


class ModelDesign(BaseModel):
    """The signed-off comparisons and generation parameters, frozen before dispatch."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    version: str
    arms: tuple[EnumArmLabel, ...]
    replicates: int = Field(gt=0)
    primary: tuple[EnumArmLabel, EnumArmLabel]
    secondary: tuple[EnumArmLabel, EnumArmLabel]
    oracle: dict[EnumArmLabel, tuple[bool, ...]]
    provider: PinnedProvider
    instructions: str
    response_schema: dict[str, object]

    @model_validator(mode="after")
    def check_matrix(self) -> Self:
        arm = EnumArmLabel
        if (
            set(self.arms) != {arm.OFF, arm.EXEMPLAR_ONLY, arm.DISTRACTOR}
            or len(self.arms) != 3
            or set(self.oracle) != set(self.arms)
            or any(len(series) != self.replicates for series in self.oracle.values())
            or self.primary != (arm.EXEMPLAR_ONLY, arm.OFF)
            or self.secondary != (arm.EXEMPLAR_ONLY, arm.DISTRACTOR)
        ):
            raise ValueError("inconsistent context comparison")
        return self


class ModelControl(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    passed: bool
    reason: str
    tests: int = Field(gt=0)
    failed: int = Field(ge=0)


class ModelAssignment(BaseModel):
    """Exactly one turn. Neither the assignment nor the fixture label enters the prompt."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    run_id: UUID
    arm: EnumArmLabel
    replicate: int = Field(ge=0)
    material: ModelTrialMaterial | None
    manifest: tuple[ContextItem, ...]
    request_hash: str
    fixture_hash: str | None
    invalid: Literal["missing_context"] | None = None

    @property
    def call_id(self) -> UUID:
        return uuid5(self.run_id, "attempt:1/turn:1")

    def bridge(self, design: ModelDesign) -> TrialBridge:
        if self.material is None:
            raise ValueError("missing context cannot dispatch")
        provider = design.provider
        return TrialBridge(
            material=self.material,
            run_id=self.run_id,
            model=provider.model,
            backend_id=provider.backend_id,
            model_revision=provider.model_revision,
            context_arm=self.arm.value,
            replicate=self.replicate,
            replicate_count=design.replicates,
            control_passed=True,
        )


class ModelTrialPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    experiment: UUID
    design: ModelDesign
    mode: Literal["synthetic", "live"]
    ticket: str
    criterion: str
    toolchain: str
    base: ModelControl
    accepted: ModelControl
    assignments: tuple[ModelAssignment, ...]

    @model_validator(mode="after")
    def check_plan(self) -> Self:
        if (
            self.base.passed
            or not self.base.failed
            or not self.accepted.passed
            or self.accepted.failed
            or self.base.tests != self.accepted.tests
        ):
            raise ValueError("invalid historical controls")
        expected = {
            (arm, index)
            for arm in self.design.arms
            for index in range(self.design.replicates)
        }
        if (
            len(self.assignments) != len(expected)
            or {(a.arm, a.replicate) for a in self.assignments} != expected
        ):
            raise ValueError("incomplete or duplicate assignment grid")
        hashes: dict[EnumArmLabel, str] = {}
        common = set()
        for a in self.assignments:
            if a.run_id != assignment_id(
                self.experiment, self.design, self.criterion, a.arm, a.replicate
            ):
                raise ValueError("wrong assignment identity")
            if a.invalid:
                if a.material or a.request_hash or a.fixture_hash or a.manifest:
                    raise ValueError("invalid assignment contains dispatch data")
                continue
            if a.material is None or not a.manifest or len(a.request_hash) != 64:
                raise ValueError("missing manifest or request")
            material = a.material
            expected_kinds = {
                EnumArmLabel.OFF: ("task",),
                EnumArmLabel.EXEMPLAR_ONLY: ("task", "contract", "handler", "fixture"),
                EnumArmLabel.DISTRACTOR: ("task", "distractor"),
            }[a.arm]
            packed = a.manifest[: len(expected_kinds)]
            sources = a.manifest[len(expected_kinds) :]
            if (
                tuple(item.kind for item in packed) != expected_kinds
                or not sources
                or any(
                    s.kind != "source" or s.revision != material.base_commit
                    for s in sources
                )
                or packed[0].revision != material.base_commit
                or material.context_pack_hash
                != PreparedContext(
                    material.task_text, material.writable_globs, packed
                ).context_pack_hash
                or material.task_key
                != f"{self.ticket}-{material.contract.revision[:12]}"
                or not self.criterion.startswith(f"{self.ticket}/")
                or not self.criterion.endswith(f"@{material.contract.revision}")
            ):
                raise ValueError("task or manifest mismatch")
            common.add(
                (
                    packed[0],
                    sources,
                    material.writable_globs,
                    material.check_item_ids,
                    material.base_commit,
                )
            )
            if len(common) != 1:
                raise ValueError("non-treatment input drift")
            if hashes.setdefault(a.arm, a.request_hash) != a.request_hash:
                raise ValueError("replicates differ at provider boundary")
            if (self.mode == "synthetic") != (a.fixture_hash is not None):
                raise ValueError("fixture in live arm or missing offline fixture")
        if len(set(hashes.values())) != len(hashes):
            raise ValueError("two contexts produced the same request")
        return self


def assignment_id(
    experiment: UUID,
    design: ModelDesign,
    criterion: str,
    arm: EnumArmLabel,
    replicate: int,
) -> UUID:
    return uuid5(
        experiment,
        digest([design.model_dump(mode="json"), criterion, arm.value, replicate]),
    )


class ModelReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run_id: UUID
    call_id: UUID
    request_hash: str
    reply: TrialReply | None
    diff: str = ""
    event: ModelCodeScored | None = None
    reason: str
    elapsed_ms: int | None = Field(default=None, ge=0)


def _binding(assignment: ModelAssignment, receipt: ModelReceipt) -> str:
    return digest([assignment.model_dump(mode="json"), receipt.model_dump(mode="json")])


def initialize(path: Path, plan: ModelTrialPlan) -> None:
    """Exclusive creation prevents a rerun from replacing an earlier experiment."""
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE plan (body TEXT, fingerprint TEXT)")
        db.execute(
            "INSERT INTO plan VALUES (?,?)",
            (plan.model_dump_json(), digest(plan.model_dump(mode="json"))),
        )
        db.execute(
            "CREATE TABLE receipts (id TEXT PRIMARY KEY, body TEXT, binding TEXT)"
        )


def deliver(path: Path, assignment: ModelAssignment, receipt: ModelReceipt) -> None:
    if (receipt.run_id, receipt.call_id, receipt.request_hash) != (
        assignment.run_id,
        assignment.call_id,
        assignment.request_hash,
    ):
        raise ValueError("receipt crossed assignment boundary")
    key = str(receipt.run_id)
    binding = _binding(assignment, receipt)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute(
            "INSERT OR IGNORE INTO receipts VALUES (?,?,?)",
            (key, receipt.model_dump_json(), binding),
        )
        if db.execute("SELECT binding FROM receipts WHERE id=?", (key,)).fetchone() != (
            binding,
        ):
            raise ValueError("conflicting redelivery")


def read_evidence(path: Path) -> tuple[ModelTrialPlan, dict[UUID, ModelReceipt]]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        ((body, fingerprint),) = db.execute("SELECT body, fingerprint FROM plan")
        plan = ModelTrialPlan.model_validate_json(body)
        if digest(plan.model_dump(mode="json")) != fingerprint:
            raise ValueError("changed plan")
        assignments = {a.run_id: a for a in plan.assignments}
        result = {}
        for key, data, binding in db.execute("SELECT id,body,binding FROM receipts"):
            receipt = ModelReceipt.model_validate_json(data)
            assignment = assignments.get(receipt.run_id)
            if (
                assignment is None
                or key != str(receipt.run_id)
                or receipt.run_id in result
                or binding != _binding(assignment, receipt)
            ):
                raise ValueError("corrupt assignment binding")
            result[receipt.run_id] = receipt
    return plan, result
