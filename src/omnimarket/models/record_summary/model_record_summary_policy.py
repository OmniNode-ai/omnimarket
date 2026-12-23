# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The record-summary policy document: schema, validation and behavior hash (OMN-27664).

A versioned settings document holds everything that decides how a record is
summarised: kinds and their size bands, the strategy per kind and band, the
ordered rungs (backend ids), timeouts, the deadline and the stage per consumer.
Node code carries none of those values: a settings change reroutes with no code
change.

Two identifiers, not one. ``revision`` is the compare-and-swap token of every
write. The behavior hash is a canonical sha256 over exactly the fields whose
``hash_role`` is ``behavior``; stage, verdict reference, environment and
revision are ``deployment`` fields, so flipping a stage writes a new revision
and leaves the behavior hash, and any evidence that names it, valid. Every field
declares its role in the schema itself (``hash_role``) and
:func:`unclassified_fields` fails on one that does not.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Annotated, Any, Self, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.config import JsonDict

#: Exemplar for the validators: models/delegation/model_lab_rubric.py.

#: The three task classes the policy maps kinds to, plus the declared value
#: ``none`` for a kind whose every strategy is deterministic.
RECORD_SUMMARY_CLASSES: frozenset[str] = frozenset(
    {
        "record_summary_structured",
        "record_summary_workflow",
        "record_summary_report",
    }
)
NO_CLASS = "none"

#: Strategies that never call a model; the only ones a ``none``-class kind may hold.
DETERMINISTIC_ONLY_STRATEGIES: frozenset[str] = frozenset({"mechanical", "diffstat"})
MODEL_CAPABLE_STRATEGIES: frozenset[str] = frozenset(
    {"whole", "cells_plus_lead", "extractive", "sectionwise", "factlist"}
)
#: The kind whose only strategy is a diffstat (plan finding F16).
DIFF_KIND = "diff"
DIFF_STRATEGY = "diffstat"


def _behavior() -> JsonDict:
    return {"hash_role": "behavior"}


def _deployment() -> JsonDict:
    return {"hash_role": "deployment"}


class EnumPolicyEnvironment(StrEnum):
    DEV = "dev"
    LAB = "lab"
    PROD = "prod"


class EnumDestinationClass(StrEnum):
    """Where a record may be sent: the lab, a coding-plan cloud route, a free third-party route."""

    LAB = "lab"
    PLAN = "plan"
    FREE = "free"


class EnumSizeBand(StrEnum):
    """Short and long; below break-even is band B, which is never summarised."""

    SHORT = "S"
    LONG = "L"


class EnumStage(StrEnum):
    OFF = "off"
    SHADOW = "shadow"
    ADVISORY = "advisory"


STAGE_RANK: dict[EnumStage, int] = {
    EnumStage.OFF: 0,
    EnumStage.SHADOW: 1,
    EnumStage.ADVISORY: 2,
}


class ModelStrategyEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy: str = Field(min_length=1, json_schema_extra=_behavior())
    effective: bool = Field(json_schema_extra=_behavior())
    prompt_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", json_schema_extra=_behavior()
    )


class ModelBandPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    band: EnumSizeBand = Field(json_schema_extra=_behavior())
    strategies: tuple[ModelStrategyEntry, ...] = Field(
        min_length=1, json_schema_extra=_behavior()
    )

    @model_validator(mode="after")
    def _exactly_one_effective(self) -> Self:
        count = sum(1 for s in self.strategies if s.effective)
        if count != 1:
            raise ValueError(
                f"band {self.band.value} has {count} effective strategies; exactly one required"
            )
        return self


class ModelRung(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str = Field(min_length=1, json_schema_extra=_behavior())
    timeout_seconds: int = Field(gt=0, json_schema_extra=_behavior())


class ModelKindPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, json_schema_extra=_behavior())
    summary_class: str = Field(min_length=1, json_schema_extra=_behavior())
    short_min_chars: int = Field(ge=1, json_schema_extra=_behavior())
    long_min_chars: int = Field(ge=2, json_schema_extra=_behavior())
    bands: tuple[ModelBandPolicy, ...] = Field(json_schema_extra=_behavior())
    rungs: tuple[ModelRung, ...] = Field(default=(), json_schema_extra=_behavior())
    destination_classes: tuple[EnumDestinationClass, ...] = Field(
        default=(), json_schema_extra=_behavior()
    )
    critical_fields: tuple[str, ...] = Field(default=(), json_schema_extra=_behavior())

    @model_validator(mode="after")
    def _kind_is_coherent(self) -> Self:
        if self.long_min_chars <= self.short_min_chars:
            raise ValueError(
                f"kind {self.name}: long threshold must exceed short threshold"
            )
        if sorted(b.band.value for b in self.bands) != ["L", "S"]:
            raise ValueError(
                f"kind {self.name}: needs exactly one S band and one L band"
            )
        if (
            self.summary_class != NO_CLASS
            and self.summary_class not in RECORD_SUMMARY_CLASSES
        ):
            raise ValueError(
                f"kind {self.name}: class {self.summary_class!r} is neither one of "
                f"{sorted(RECORD_SUMMARY_CLASSES)} nor {NO_CLASS!r}"
            )
        names = {s.strategy for b in self.bands for s in b.strategies}
        if self.summary_class == NO_CLASS:
            if names - DETERMINISTIC_ONLY_STRATEGIES:
                raise ValueError(
                    f"kind {self.name} maps to {NO_CLASS!r} and accepts no model strategy"
                )
            if self.rungs or self.destination_classes:
                raise ValueError(
                    f"kind {self.name} maps to {NO_CLASS!r} and accepts no rung or destination"
                )
        elif names - MODEL_CAPABLE_STRATEGIES - DETERMINISTIC_ONLY_STRATEGIES:
            raise ValueError(f"kind {self.name}: unknown strategy in {sorted(names)}")
        if self.name == DIFF_KIND and names != {DIFF_STRATEGY}:
            raise ValueError(f"kind {DIFF_KIND} accepts only {DIFF_STRATEGY}")
        return self

    def band_for_length(self, length: int) -> EnumSizeBand | None:
        """The band a record of ``length`` characters falls in; None below break-even."""
        if length < self.short_min_chars:
            return None
        return (
            EnumSizeBand.LONG if length >= self.long_min_chars else EnumSizeBand.SHORT
        )

    def effective_strategy(self, band: EnumSizeBand) -> ModelStrategyEntry:
        for entry in self.bands:
            if entry.band is band:
                return next(s for s in entry.strategies if s.effective)
        raise KeyError(band)


class ModelConsumerStage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    consumer: str = Field(min_length=1, json_schema_extra=_deployment())
    stage: EnumStage = Field(json_schema_extra=_deployment())


class ModelVerdictRef(BaseModel):
    """The evidence a promotion write carries: it must match the document it promotes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    behavior_hash: str = Field(json_schema_extra=_deployment())
    kind: str = Field(json_schema_extra=_deployment())
    run_id: str = Field(json_schema_extra=_deployment())
    scope: str = Field(json_schema_extra=_deployment())


class ModelRecordSummaryPolicyDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = Field(
        default="record-summary-policy.v1", json_schema_extra=_behavior()
    )
    environment: EnumPolicyEnvironment = Field(json_schema_extra=_deployment())
    revision: int = Field(default=1, ge=1, json_schema_extra=_deployment())
    total_deadline_seconds: int = Field(gt=0, json_schema_extra=_behavior())
    kinds: tuple[ModelKindPolicy, ...] = Field(
        min_length=1, json_schema_extra=_behavior()
    )
    stages: tuple[ModelConsumerStage, ...] = Field(
        default=(), json_schema_extra=_deployment()
    )
    verdict_ref: ModelVerdictRef | None = Field(
        default=None, json_schema_extra=_deployment()
    )

    @model_validator(mode="after")
    def _kinds_unique(self) -> Self:
        names = [k.name for k in self.kinds]
        if len(names) != len(set(names)):
            raise ValueError(
                "a kind is declared twice; a kind maps to exactly one class"
            )
        consumers = [s.consumer for s in self.stages]
        if len(consumers) != len(set(consumers)):
            raise ValueError("a consumer has two stages")
        return self

    def kind(self, name: str) -> ModelKindPolicy | None:
        return next((k for k in self.kinds if k.name == name), None)

    def stage_for(self, consumer: str) -> EnumStage:
        """A consumer with no declared stage is off."""
        return next(
            (s.stage for s in self.stages if s.consumer == consumer), EnumStage.OFF
        )

    def behavior_hash(self) -> str:
        canonical = json.dumps(
            _behavior_view(self),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _role(model: type[BaseModel], name: str) -> str | None:
    extra = model.model_fields[name].json_schema_extra
    if isinstance(extra, dict):
        role = extra.get("hash_role")
        return role if isinstance(role, str) else None
    return None


def _behavior_view(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return {
            name: _behavior_view(getattr(value, name))
            for name in type(value).model_fields
            if _role(type(value), name) == "behavior"
        }
    if isinstance(value, tuple):
        items = [_behavior_view(v) for v in value]
        if value and isinstance(value[0], ModelRung):
            return items  # rungs are ordered
        return sorted(items, key=lambda i: json.dumps(i, sort_keys=True))
    if isinstance(value, StrEnum):
        return value.value
    return value


def _model_types(annotation: Any) -> list[type[BaseModel]]:
    found: list[type[BaseModel]] = []
    stack = [annotation]
    while stack:
        item = stack.pop()
        if isinstance(item, type) and issubclass(item, BaseModel):
            found.append(item)
        elif get_origin(item) is Annotated:
            stack.append(get_args(item)[0])
        else:
            stack.extend(get_args(item))
    return found


def unclassified_fields(model: type[BaseModel]) -> list[str]:
    """Dotted names of schema fields whose role is neither ``behavior`` nor ``deployment``."""
    missing: list[str] = []
    for name, info in model.model_fields.items():
        if _role(model, name) not in {"behavior", "deployment"}:
            missing.append(f"{model.__name__}.{name}")
        for child in _model_types(info.annotation):
            missing.extend(unclassified_fields(child))
    return missing
