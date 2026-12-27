# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Grounding budgets and measured correct ceilings per backend and task class.

OMN-20486 declared per-task-class grounding budgets, read from
``configs/grounding_budget_by_task_class.yaml``. OMN-22220 added the measured
correct ceiling: the largest input a backend was measured to answer a class
correctly. Since OMN-23631 the ceiling is an overlay value, the key
``delegation.code_budget.input_ceilings.<backend>.<task_class>`` of
``node_delegation_code_budget_compute``, read through that node's
``input_ceiling`` operation; there is no packaged value and no fallback. A
install with no overlay root naming the code budget overlay (a customer's clean install) declares no ceilings, so
none applies; an overlay that is present but unreadable or invalid raises :class:`NodeOverlayError`, never a default.
The overlay is read on every call, so a changed ceiling is in force on the next routing.
The in-process delegate path of a lane reads the settings store's record, once per process.

A rung is not offered a task above its ceiling, and an answer from above the
ceiling that the class scorer did not pass is refused by the gate.
"""

from __future__ import annotations

import importlib.resources
import os
from collections.abc import Mapping
from functools import lru_cache
from typing import Protocol

import yaml

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    NodeOverlayError,
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
    OverlayStoreChoice,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_lane_overlay_store,
)
from omnimarket.models.delegation.model_grounding_budget_by_task_class import (
    ModelGroundingBudgetByTaskClass,
)
from omnimarket.models.delegation.wire import lane_overlay_files_allowed
from omnimarket.models.delegation.wire.model_attempt_rubric_verdict import (
    ModelAttemptRubricVerdict,
)
from omnimarket.models.delegation.wire.model_quality_gate import ModelQualityGateResult
from omnimarket.models.model_delegation_code_budget import (
    INPUT_CEILING_OVERLAY_KEY,
    EnumCodeBudgetRefusal,
    ModelCodeBudgetOverlay,
    ModelCodeBudgetRequest,
    input_ceiling_overlay_key,
)
from omnimarket.nodes.node_delegation_code_budget_compute.handlers.handler_delegation_code_budget import (
    HandlerDelegationCodeBudget,
)

# OMN-18297: the divisor of the character-based input measurement. It is the
# repo's existing estimator (``estimate_tokens``, node_context_artifact_resolver
# _compute) and it UNDER-counts: the recorded 57,120-character prompt of
# delegation d715f096-27b9-444f-9355-3554819ef8a5 measures 14,280 here against
# the provider's metered 18,245, about 22% low. The budget is declared in these
# same units so the comparison is like-for-like, and both numbers are recorded
# on the receipt so a reader never has to guess which one a budget refers to.
_GROUNDING_TOKEN_CHARS_PER_TOKEN: int = 4

#: The node whose overlay carries the input ceilings (OMN-23631).
CODE_BUDGET_OVERLAY_ID = "node_delegation_code_budget_compute"
#: The key ``node_overlay_setting_set_effect`` declares for that overlay's whole document.
_CODE_BUDGET_SETTING_KEY = "code_budget"


class InputLimitNotDeclaredError(NodeOverlayError):
    """Raised when a caller requires an input limit the overlay does not declare."""


class CodeBudgetOverlayAbsentError(InputLimitNotDeclaredError):
    """Raised when no overlay root names the code budget overlay at all."""


def _set_it_in_the_store(path: str) -> str:
    """The way to set ``path`` of the code budget setting, for a refusal."""
    return (
        f"set {path} in the settings store with `onex settings set "
        f"{CODE_BUDGET_OVERLAY_ID} {_CODE_BUDGET_SETTING_KEY} <whole document> "
        "--actor <who>`"
    )


def _load_code_budget_overlay(
    environ: Mapping[str, str] | None,
    *,
    store: OverlayStoreChoice,
    files: bool,
) -> ModelCodeBudgetOverlay:
    """The code budget overlay: on the in-process delegate path, the settings store's record (OMN-23631).

    The in-process path (``lane_overlay_files_allowed``) of a lane that declares no store reads the record the deployed
    lane reads, so the two cannot drift; a store that does not answer refuses, naming it, and no file is read behind it.
    """
    lane = None
    if store is DECLARED_STORE and lane_overlay_files_allowed():
        lane = resolve_lane_overlay_store(os.environ if environ is None else environ)
    try:
        return load_structured_overlay(
            CODE_BUDGET_OVERLAY_ID,
            ModelCodeBudgetOverlay,
            environ,
            store=store if lane is None else lane.store,
            files=files,
        )
    except NodeOverlayStoreUnansweredError as exc:
        if lane is None:
            raise
        raise NodeOverlayStoreUnansweredError(
            f"{exc}: the store is the {lane.name}",
            overlay_id=CODE_BUDGET_OVERLAY_ID,
        ) from None


def measure_grounding_input_tokens(text: str) -> int:
    """Measure a prompt in the units the grounding budget is declared in."""
    if not text:
        return 0
    return max(1, -(-len(text) // _GROUNDING_TOKEN_CHARS_PER_TOKEN))


@lru_cache(maxsize=1)
def load_grounding_budget_by_task_class() -> ModelGroundingBudgetByTaskClass:
    """Load the packaged per-task-class budgets (OMN-20486)."""
    resource = importlib.resources.files("omnimarket").joinpath(
        "configs/grounding_budget_by_task_class.yaml"
    )
    data = yaml.safe_load(resource.read_text(encoding="utf-8")) or {}
    return ModelGroundingBudgetByTaskClass.model_validate(data)


def measured_correct_ceiling(
    backend_ref: str,
    task_type: str,
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
    files: bool = True,
) -> int | None:
    """The overlay's input ceiling for a backend and class, or ``None`` when it names none.

    Read through ``node_delegation_code_budget_compute``'s ``input_ceiling``
    operation. A pair the overlay does not name has no ceiling (it was never
    measured), and an install no overlay root names the overlay on declares no
    ceilings at all. An overlay that is present but unreadable or invalid raises
    :class:`~omnimarket.handlers.node_overlay_reader.NodeOverlayError`, never a default. A backend that is not named
    (an empty reference) has no ceiling.
    """
    if not backend_ref:
        return None
    try:
        overlay = _load_code_budget_overlay(environ, store=store, files=files)
    except NodeOverlayNotFoundError:
        return None
    result = HandlerDelegationCodeBudget().handle(
        ModelCodeBudgetRequest(
            operation="input_ceiling",
            task_class=task_type,
            backend=backend_ref,
            overlay=overlay,
        )
    )
    if result.refusal is EnumCodeBudgetRefusal.UNNAMED_INPUT_CEILING:
        return None
    return result.input_ceiling_tokens


def local_input_window(
    backend_id: str,
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
    files: bool = True,
) -> int:
    """The largest local input the overlay declares for ``backend_id`` in any class.

    Read from ``delegation.code_budget.input_ceilings.<backend>`` of the code
    budget overlay (OMN-23631). An install no overlay root names the overlay on,
    or a backend the overlay does not name, raises
    :class:`InputLimitNotDeclaredError`; an overlay that is present but unreadable
    or invalid still raises :class:`~omnimarket.handlers.node_overlay_reader.NodeOverlayError`,
    never a default.
    """
    try:
        overlay = _load_code_budget_overlay(environ, store=store, files=files)
    except NodeOverlayNotFoundError:
        raise CodeBudgetOverlayAbsentError(
            f"{CODE_BUDGET_OVERLAY_ID}: no overlay root names the code budget "
            "overlay, so no local input limit is declared"
        ) from None
    if backend_id not in overlay.input_ceilings:
        raise InputLimitNotDeclaredError(
            f"{INPUT_CEILING_OVERLAY_KEY}.{backend_id}: no input limit is set; "
            f"{_set_it_in_the_store(f'input_ceilings.{backend_id}')}"
        )
    return max(overlay.input_ceilings[backend_id].values())


def required_input_ceiling(
    backend_id: str,
    task_type: str,
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
    files: bool = True,
) -> int | None:
    """The overlay's input ceiling for a class of a backend the overlay names, which must be declared.

    ``None`` when no overlay root names the code budget overlay or the overlay
    names no ceiling for the backend at all: the backend's own declaration then
    stands (a local backend of a customer's own is not held to a house value).
    A backend the overlay names with the class missing raises
    :class:`InputLimitNotDeclaredError` naming the key and the command that sets
    it, because the local input limit has no value in the software to fall back to.
    """
    try:
        overlay = _load_code_budget_overlay(environ, store=store, files=files)
    except NodeOverlayNotFoundError:
        return None
    if backend_id not in overlay.input_ceilings:
        return None
    ceiling = measured_correct_ceiling(
        backend_id, task_type, environ, store=store, files=files
    )
    if ceiling is None:
        raise InputLimitNotDeclaredError(
            f"{input_ceiling_overlay_key(backend_id, task_type)}: no input limit "
            "is set; "
            f"{_set_it_in_the_store(f'input_ceilings.{backend_id}.{task_type}')}"
        )
    return ceiling


class _BackendBudgetDeclaration(Protocol):
    """The backend field that says whether a backend carries a packaged budget."""

    @property
    def max_grounded_input_tokens(self) -> int | None: ...


def grounded_input_budget(
    backend_id: str,
    task_type: str,
    backend: _BackendBudgetDeclaration | None = None,
) -> int | None:
    """The class budget for ``backend_id``, bounded by its measured correct ceiling (OMN-22220).

    ``None`` when no budget is declared and no ceiling is named. A ``backend``
    with no packaged budget (OMN-23631) is held to the overlay's
    ceiling for the class, required when the overlay names the backend.
    """
    if backend is not None and backend.max_grounded_input_tokens is None:
        required = required_input_ceiling(backend_id, task_type, files=False)
        if required is not None:
            return required
    declared = load_grounding_budget_by_task_class().budget_for(backend_id, task_type)
    ceiling = measured_correct_ceiling(backend_id, task_type, files=False)
    if ceiling is None:
        return declared
    return ceiling if declared is None else min(declared, ceiling)


def exceeds_measured_correct_ceiling(
    backend_ref: str | None, task_type: str, input_tokens: int
) -> bool:
    """Whether ``input_tokens`` is above the backend's measured ceiling for the class.

    ``False`` when the overlay names no ceiling for the pair: an unmeasured pair is not refused here.
    """
    if backend_ref is None:
        return False
    ceiling = measured_correct_ceiling(backend_ref, task_type, files=False)
    return ceiling is not None and input_tokens > ceiling


def refuse_above_measured_correct_ceiling(
    result: ModelQualityGateResult,
    verdict: ModelAttemptRubricVerdict,
    *,
    backend_ref: str | None,
    task_class: str,
    request_text: str,
) -> ModelQualityGateResult:
    """Refuse an above-ceiling answer the class scorer did not pass.

    Above the measured correct ceiling the gate's floor is not evidence of a
    correct answer (H6-05: gate 0.733, scorer 0.0), so only a scorer PASS keeps
    it. An existing refusal, a scorer PASS, a call at or below the ceiling and a
    backend with no declared ceiling are returned unchanged.
    """
    if not result.passed or verdict.outcome == "PASS":
        return result
    input_tokens = measure_grounding_input_tokens(request_text)
    if not exceeds_measured_correct_ceiling(backend_ref, task_class, input_tokens):
        return result
    ceiling = measured_correct_ceiling(backend_ref or "", task_class, files=False)
    key = input_ceiling_overlay_key(backend_ref or "", task_class)
    criteria = verdict.failed_criteria + verdict.undetermined_criteria
    return result.model_copy(
        update={
            "passed": False,
            "fail_category": "rubric_failed",
            "failure_reasons": (
                f"above_measured_correct_ceiling: input {input_tokens} tokens > "
                f"{backend_ref} {task_class} ceiling {ceiling} (overlay key {key}); "
                f"scorer {verdict.outcome}",
                *(f"rubric_failed: {criterion}" for criterion in criteria),
            ),
            "fallback_recommended": True,
        }
    )


__all__ = [
    "CODE_BUDGET_OVERLAY_ID",
    "CodeBudgetOverlayAbsentError",
    "InputLimitNotDeclaredError",
    "exceeds_measured_correct_ceiling",
    "grounded_input_budget",
    "load_grounding_budget_by_task_class",
    "local_input_window",
    "measure_grounding_input_tokens",
    "measured_correct_ceiling",
    "refuse_above_measured_correct_ceiling",
    "required_input_ceiling",
]
