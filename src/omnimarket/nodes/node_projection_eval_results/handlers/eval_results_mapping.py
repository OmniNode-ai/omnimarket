# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Map the source events onto the scored-item record and the run record (OMN-24171, plan 5.1). Pure.

A code try row (``ModelAttemptReductionRow``, row kind try) maps to scorer ``contract_checks``;
a judged event (``ModelDelegationAcceptanceJudgedEvent``) maps to scorer ``reviewer_model``. The
code row carries no time of its own, so the envelope's event time is its ``scored_at``.

An rsd try says its own run, time and trace. It is refused when its run is not the envelope's or
it has no trace digest, and its time is stored in UTC, so one instant gives one scoring id. Its
whole numbers are read strictly, before the row model can turn ``true`` or ``"1"`` into 1.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnimarket.enums.enum_eval_engine import EnumEvalEngine
from omnimarket.enums.enum_eval_scorer import EnumEvalScorer
from omnimarket.enums.enum_eval_step_verdict import (
    EnumEvalStepVerdict,
    EnumEvalStepVerdictSource,
)
from omnimarket.enums.enum_eval_unscorable_reason import EnumEvalUnscorableReason
from omnimarket.events.context_roi import ModelAttemptReductionRow
from omnimarket.models.context_roi_trial_fields import (
    RSD_TASK_SET_ID,
    WEEKLY_TASK_SET_ID,
    EnumContextRoiRowKind,
    is_weekly_task_set,
)
from omnimarket.models.delegation.model_size_band import EnumSizeBand
from omnimarket.models.delegation_acceptance_judge.enum_acceptance_origin import (
    EnumAcceptanceOrigin,
)
from omnimarket.models.delegation_acceptance_judge.model_delegation_acceptance_judged_event import (
    ModelDelegationAcceptanceJudgedEvent,
)
from omnimarket.models.enum_code_score import (
    EnumCodeScoreSource,
    EnumCodeScoreVerdict,
)
from omnimarket.models.eval_item.model_eval_item_scored import ModelEvalItemScored
from omnimarket.models.eval_item.model_eval_item_traced import ModelEvalItemTracePart
from omnimarket.nodes.node_projection_eval_results.models.model_eval_projection_io import (
    ModelEvalProjectionRequest,
    ModelEvalRefusedPart,
)
from omnimarket.nodes.node_projection_eval_results.models.model_eval_rows import (
    EnumEvalRefusal,
    ModelEvalItemRow,
    ModelEvalRunRecord,
    ModelEvalRunSequence,
)

CODE_TASK_SET_ID = WEEKLY_TASK_SET_ID
LIVE_TASK_SET_ID = "live"
JUDGED_EVAL_TASK_SET_ID = "judged_eval"
LIVE_RUN_PREFIX = "live-"

#: The providers a code try row names. A provider outside this table is refused, never labelled as
#: another engine: a hosted model stored as local would lose the hosted note on Chart 1.
_PROVIDER_ENGINE = {
    "local": EnumEvalEngine.LOCAL,
    "glm": EnumEvalEngine.GLM,
    "codex": EnumEvalEngine.CODEX,
    "claude": EnumEvalEngine.CLAUDE,
    "anthropic": EnumEvalEngine.CLAUDE,
}
#: An rsd try may also say that no model answered it, or that the model is not known.
_RSD_PROVIDER_ENGINE = _PROVIDER_ENGINE | {
    "no_model": EnumEvalEngine.NO_MODEL,
    "unknown": EnumEvalEngine.UNKNOWN,
}
#: The delegation tiers a judged event names. ``cheap_cloud`` is the hosted tier the registry
#: routes to GLM; a tier outside this table is refused, never labelled as another engine.
_TIER_ENGINE = {
    "local": EnumEvalEngine.LOCAL,
    "cheap_cloud": EnumEvalEngine.GLM,
    "glm": EnumEvalEngine.GLM,
    "codex": EnumEvalEngine.CODEX,
    "claude": EnumEvalEngine.CLAUDE,
}
#: Every code-score source is an infrastructure fault but one: a draft that could not be recovered
#: is the model's own output (plan 7.6.3).
_SOURCE_REASON = {
    EnumCodeScoreSource.DRAFT_NOT_RECOVERABLE: EnumEvalUnscorableReason.MALFORMED_ANSWER,
}


def live_week_run_id(call_time: datetime) -> str:
    """The ISO week of ``call_time`` as a live run id, ``live-2026-W46``."""
    iso = call_time.isocalendar()
    return f"{LIVE_RUN_PREFIX}{iso.year}-W{iso.week:02d}"


def is_live_run(run_id: str) -> bool:
    return run_id.startswith(LIVE_RUN_PREFIX)


def conflicting_answer(item: ModelEvalItemRow) -> ModelEvalRefusedPart:
    """The refusal of a second, different answer for an rsd item whose first one stays."""
    return ModelEvalRefusedPart(
        reason=EnumEvalRefusal.CONFLICTING_ANSWER,
        subject=f"{item.run_id}:{item.task_id}:{item.model_id}:{item.try_ordinal}",
        detail=f"a different answer is stored for item {item.item_key}",
    )


def _lane_stamps(request: ModelEvalProjectionRequest) -> dict[str, Any]:
    return {
        "lane": request.lane,
        "host": request.host,
        "install_revision": request.install_revision,
    }


class _RsdWholeNumbers(BaseModel):
    """The whole numbers of an rsd try that its stored item keeps, read without conversion."""

    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")

    try_ordinal: int = 0
    replicate: int = 0
    prompt_tokens: int = 0


def code_try_items(
    request: ModelEvalProjectionRequest,
) -> tuple[tuple[ModelEvalItemRow, ...], tuple[ModelEvalRefusedPart, ...]]:
    """The scored items of one run-completed event: one per try row, controls and unscored rows refused."""
    try:
        rows = tuple(request.payload.get("rows", ()))
        run_id = str(request.payload["run_id"])
    except KeyError as exc:
        return (), (
            ModelEvalRefusedPart(
                reason=EnumEvalRefusal.INVALID_EVENT, subject="run", detail=str(exc)
            ),
        )
    except TypeError:
        # ``rows`` is not iterable (a number, a boolean, null): refused, not raised.
        return (), (
            ModelEvalRefusedPart(
                reason=EnumEvalRefusal.INVALID_EVENT,
                subject="run",
                detail="rows is not a list",
            ),
        )
    items: list[ModelEvalItemRow] = []
    refused: list[ModelEvalRefusedPart] = []
    for raw in rows:
        try:
            if isinstance(raw, dict) and raw.get("task_set_id") == RSD_TASK_SET_ID:
                _RsdWholeNumbers.model_validate(raw)
            row = ModelAttemptReductionRow.model_validate(raw)
        except ValidationError as exc:
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.INVALID_EVENT,
                    subject=f"{run_id}:row",
                    detail=_validation_failure_detail(exc)
                    if exc.title == _RsdWholeNumbers.__name__
                    else str(exc.errors()[0]["msg"]),
                )
            )
            continue
        subject = f"{run_id}:{row.task_id}:{row.model_id}:{row.try_ordinal}"
        rsd = row.task_set_id == RSD_TASK_SET_ID
        if not rsd and not is_weekly_task_set(row.task_set_id):
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.UNKNOWN_TASK_SET,
                    subject=subject,
                    detail=f"task_set_id {row.task_set_id!r} is not a known task set",
                )
            )
            continue
        if row.row_kind is not EnumContextRoiRowKind.TRY:
            refused.append(
                ModelEvalRefusedPart(reason=EnumEvalRefusal.NOT_A_TRY, subject=subject)
            )
            continue
        if row.check_verdict is None:
            refused.append(
                ModelEvalRefusedPart(reason=EnumEvalRefusal.UNSCORED, subject=subject)
            )
            continue
        unscorable = row.check_verdict is EnumCodeScoreVerdict.UNSCORABLE
        reason = None
        if unscorable:
            reason = (
                _SOURCE_REASON.get(row.unscorable_source)
                if row.unscorable_source is not None
                else None
            ) or EnumEvalUnscorableReason.CHECK_COULD_NOT_RUN
        passed: bool | None = (
            None if unscorable else row.check_verdict is EnumCodeScoreVerdict.PASS
        )
        engine = (_RSD_PROVIDER_ENGINE if rsd else _PROVIDER_ENGINE).get(row.provider)
        if engine is None:
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.UNMAPPED_PROVIDER,
                    subject=subject,
                    detail="the provider is empty"
                    if rsd and not row.provider
                    else row.provider,
                )
            )
            continue
        if rsd and "size_band" not in row.model_fields_set:
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.SIZE_NOT_MEASURED,
                    subject=subject,
                    detail="the try says no size_band",
                )
            )
            continue
        if rsd and row.run_id != run_id:
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.RUN_MISMATCH,
                    subject=subject,
                    detail=f"the row names run {row.run_id!r}, "
                    f"its envelope run {run_id!r}",
                )
            )
            continue
        if rsd and row.trace_sha256 is None:
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.UNDECIDABLE_ANSWER,
                    subject=subject,
                    detail="an rsd try carries no trace_sha256, so a second answer "
                    "at its ordinal could not be told from it",
                )
            )
            continue
        if rsd and row.scored_at is None:
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.INVALID_ITEM,
                    subject=subject,
                    detail="an rsd try carries no scored_at",
                )
            )
            continue
        try:
            item = ModelEvalItemScored.model_validate(
                {
                    "tenant_id": request.tenant_id,
                    "run_id": run_id,
                    "experiment_id": row.experiment_id,
                    "replicate": row.replicate,
                    "try_ordinal": row.try_ordinal,
                    "task_set_id": RSD_TASK_SET_ID if rsd else CODE_TASK_SET_ID,
                    "task_set_digest": row.suite_digest,
                    "task_id": row.task_id,
                    "task_type": "code",
                    "size_band": row.size_band,
                    "engine": engine,
                    "model_id": row.model_id,
                    "model_revision": row.model_revision,
                    "generation_settings_hash": row.generation_settings_hash,
                    "prompt_template_version": row.prompt_template_version,
                    "context_arm": row.context_factor_subset,
                    "context_pack_hash": row.context_pack_hash,
                    "pack_profile_hash": row.factor_subset_hash,
                    "prompt_tokens": row.prompt_tokens,
                    "scorer": EnumEvalScorer.CONTRACT_CHECKS,
                    "scorer_version": row.scorer_version,
                    "passed": passed,
                    "unscorable_reason": reason,
                    "step_verdict": (
                        EnumEvalStepVerdict.NONE
                        if passed is None
                        else EnumEvalStepVerdict.ACCEPT
                        if passed
                        else EnumEvalStepVerdict.REJECT
                    ),
                    "step_verdict_source": EnumEvalStepVerdictSource.DETERMINISTIC,
                    "scored_at": row.scored_at.astimezone(UTC)
                    if rsd and row.scored_at is not None
                    else request.observed_at,
                    "trace_sha256": (row.trace_sha256 or "") if rsd else "",
                    "model_call_ids": row.model_call_ids if rsd else None,
                    **_lane_stamps(request),
                }
            )
        except ValidationError as exc:
            refused.append(
                ModelEvalRefusedPart(
                    reason=EnumEvalRefusal.INVALID_ITEM,
                    subject=subject,
                    detail=str(exc.errors()[0]["msg"]),
                )
            )
            continue
        items.append(ModelEvalItemRow.of(item, diff_hash=row.diff_hash if rsd else ""))
    return tuple(items), tuple(refused)


def _validation_failure_detail(exc: ValidationError) -> str:
    """Every failing field of a judged payload, in a fixed order.

    The order pydantic lists errors in is not part of its contract and changed between 2.13 and
    2.14, so naming only the first error made the detail depend on the installed version.
    """
    parts = []
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"])
        parts.append(f"{field}: {error['msg']}" if field else str(error["msg"]))
    return "; ".join(sorted(parts))


def _unwrapped_failure_detail(exc: Exception, payload: dict[str, Any]) -> str:
    """The refusal detail of a judged payload that failed in a way pydantic does not wrap.

    The judged event's ``event_id`` default reads ``data["judge_run_id"]`` and
    ``data["correlation_id"]``; when either is missing or fails its own field check the default is
    handed a dict without it and raises ``KeyError``, which escapes ``model_validate``. The
    detail names that field. A payload that carries an ``operation`` is named for what it is: the
    dev broker's judged topic carries the judge compute node's result, not a judged event.
    """
    if isinstance(exc, KeyError) and exc.args:
        detail = (
            f"{exc.args[0]} is missing or invalid, so the judged event has no event_id"
        )
        operation = payload.get("operation")
        if isinstance(operation, str) and "judge_run_id" not in payload:
            detail += f"; the payload is a judge {operation} result, not a judged event"
        return detail
    return f"{type(exc).__name__}: {exc}"


def judged_item(
    request: ModelEvalProjectionRequest,
) -> tuple[ModelEvalItemRow | None, ModelEvalRefusedPart | None]:
    """The scored item of one judged event, or the refusal that explains why it is none.

    A payload that is not a judged event is refused as ``invalid_event`` and never raised: the
    writer sends the refusal to the contract's DLQ topic and counts it. Besides pydantic's own
    ``ValidationError`` the model's ``event_id`` default raises ``KeyError`` (or ``TypeError`` or
    ``AttributeError`` on a value of the wrong shape), and those are caught here by type.
    """
    try:
        event = ModelDelegationAcceptanceJudgedEvent.model_validate(request.payload)
    except ValidationError as exc:
        return None, ModelEvalRefusedPart(
            reason=EnumEvalRefusal.INVALID_EVENT,
            subject="judged",
            detail=_validation_failure_detail(exc),
        )
    except (KeyError, TypeError, AttributeError) as exc:
        return None, ModelEvalRefusedPart(
            reason=EnumEvalRefusal.INVALID_EVENT,
            subject="judged",
            detail=_unwrapped_failure_detail(exc, request.payload),
        )
    subject = str(event.correlation_id)
    if event.kind != "task":
        return None, ModelEvalRefusedPart(
            reason=EnumEvalRefusal.NOT_A_TASK, subject=subject
        )
    engine = _TIER_ENGINE.get(event.delegated_tier)
    if engine is None:
        return None, ModelEvalRefusedPart(
            reason=EnumEvalRefusal.UNMAPPED_TIER,
            subject=subject,
            detail=event.delegated_tier,
        )
    live = event.origin is EnumAcceptanceOrigin.LIVE
    run_id = live_week_run_id(event.call_time) if live else str(event.eval_run_id)
    try:
        item = ModelEvalItemScored.model_validate(
            {
                "tenant_id": str(event.tenant_id),
                "run_id": run_id,
                "try_ordinal": 1,
                "task_set_id": LIVE_TASK_SET_ID if live else JUDGED_EVAL_TASK_SET_ID,
                "task_set_digest": "",
                "task_id": subject,
                "task_type": event.task_type,
                # The judged event carries no size. The live rate row ignores the band (size band all).
                "size_band": EnumSizeBand.S,
                "engine": engine,
                "model_id": event.delegated_model_key,
                "context_arm": "unknown",
                "scorer": EnumEvalScorer.REVIEWER_MODEL,
                "scorer_version": f"{event.rubric_version}+{event.judge_model_version}",
                "passed": event.accept,
                "step_verdict": (
                    EnumEvalStepVerdict.ACCEPT
                    if event.accept
                    else EnumEvalStepVerdict.REJECT
                ),
                "step_verdict_source": EnumEvalStepVerdictSource.REVIEWER_MODEL,
                "scored_at": event.judged_at,
                **_lane_stamps(request),
            }
        )
    except ValidationError as exc:
        return None, ModelEvalRefusedPart(
            reason=EnumEvalRefusal.INVALID_ITEM,
            subject=subject,
            detail=str(exc.errors()[0]["msg"]),
        )
    return ModelEvalItemRow.of(item), None


def trace_part_of(
    request: ModelEvalProjectionRequest,
) -> tuple[ModelEvalItemTracePart | None, ModelEvalRefusedPart | None]:
    """The trace part of one delivery, or the refusal that explains why it is none."""
    try:
        return ModelEvalItemTracePart.model_validate(request.payload), None
    except ValidationError as exc:
        return None, ModelEvalRefusedPart(
            reason=EnumEvalRefusal.INVALID_EVENT,
            subject="trace",
            detail=str(exc.errors()[0]["msg"]),
        )


class _ClosedSequenceWire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    task_key: str
    model: str
    band: str = ""


class _ClosedWire(BaseModel):
    """The run-close event as the projection reads it: tolerant of fields a later producer adds.

    ``ModelCodeEvalRunClosed`` on dev carries ``sequences`` and ``void_reason`` but not ``series``,
    ``task_sample_digest``, ``item_count``, ``band_usable`` or ``band_target``; they are read when
    present. Without ``item_count`` the first tries the run closed over are its sequences.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    correlation_id: str
    closed_at: datetime
    abandoned: bool = False
    void_reason: str | None = None
    sequences: tuple[_ClosedSequenceWire, ...] = ()
    series: str = ""
    task_sample_digest: str = ""
    item_count: int | None = Field(default=None, ge=0)
    band_usable: dict[str, int] = Field(default_factory=dict)
    band_target: dict[str, int] = Field(default_factory=dict)


def run_record_of(
    request: ModelEvalProjectionRequest,
) -> tuple[ModelEvalRunRecord | None, ModelEvalRefusedPart | None]:
    """The run record of one close event, or the refusal."""
    try:
        wire = _ClosedWire.model_validate(request.payload)
    except ValidationError as exc:
        return None, ModelEvalRefusedPart(
            reason=EnumEvalRefusal.INVALID_EVENT,
            subject="run-closed",
            detail=str(exc.errors()[0]["msg"]),
        )
    sequences = tuple(
        ModelEvalRunSequence(task_id=s.task_key, model_id=s.model, band=s.band)
        for s in wire.sequences
    )
    return (
        ModelEvalRunRecord(
            tenant_id=request.tenant_id,
            run_id=wire.correlation_id,
            series=wire.series,
            task_sample_digest=wire.task_sample_digest,
            closed_at=wire.closed_at,
            abandoned=wire.abandoned,
            void_reason=wire.void_reason or ("abandoned" if wire.abandoned else ""),
            item_count=len(sequences) if wire.item_count is None else wire.item_count,
            sequences=sequences,
            band_usable=wire.band_usable,
            band_target=wire.band_target,
        ),
        None,
    )


__all__ = [
    "CODE_TASK_SET_ID",
    "LIVE_RUN_PREFIX",
    "code_try_items",
    "conflicting_answer",
    "is_live_run",
    "judged_item",
    "live_week_run_id",
    "run_record_of",
    "trace_part_of",
]
