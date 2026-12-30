# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sampling settings of a task class, read from the code budget overlay.

The lane harness asks this reader for the sampling settings of a task class before it
delegates a draft. The settings are a value of ``node_delegation_code_budget_compute``'
overlay (``class_sampling``), read through that node's ``sampling`` operation; nothing
here has a default for a class. A class the overlay does not name, and an install no
overlay root names the code budget overlay on (a customer's clean install), have no
sampling settings, so the reader returns ``None``; an overlay that is present but
unreadable or invalid raises
:class:`~omnimarket.handlers.node_overlay_reader.NodeOverlayError`, never a default. The
overlay is read on every call, so changed settings are in force on the next read.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    NodeOverlayError,
    NodeOverlayNotFoundError,
    OverlayStoreChoice,
    load_structured_overlay,
)
from omnimarket.handlers.routing.measured_correct_ceiling import CODE_BUDGET_OVERLAY_ID
from omnimarket.models.model_delegation_code_budget import (
    EnumCodeBudgetRefusal,
    ModelClassSampling,
    ModelCodeBudgetOverlay,
    ModelCodeBudgetRequest,
)
from omnimarket.nodes.node_delegation_code_budget_compute.handlers.handler_delegation_code_budget import (
    HandlerDelegationCodeBudget,
)

#: The values an entry scoped to one model may not name: they shape the call, are
#: resolved for the task class before a model is chosen, and would be ignored.
_CLASS_ONLY_VALUES: tuple[str, ...] = ("temperature", "max_tokens")


def model_scoped_sampling_key(task_class: str, model_id: str) -> str:
    """The ``class_sampling`` key of a task class's values for one served model."""
    return f"{task_class}@{model_id}"


def _overlay(
    environ: Mapping[str, str] | None, *, store: OverlayStoreChoice, files: bool
) -> ModelCodeBudgetOverlay | None:
    try:
        return load_structured_overlay(
            CODE_BUDGET_OVERLAY_ID,
            ModelCodeBudgetOverlay,
            environ,
            store=store,
            files=files,
        )
    except NodeOverlayNotFoundError:
        return None


def _named(overlay: ModelCodeBudgetOverlay, key: str) -> ModelClassSampling | None:
    result = HandlerDelegationCodeBudget().handle(
        ModelCodeBudgetRequest(operation="sampling", task_class=key, overlay=overlay)
    )
    if result.refusal is EnumCodeBudgetRefusal.UNNAMED_SAMPLING_CLASS:
        return None
    return result.sampling


def read_sampling_settings(
    task_class: str,
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
    files: bool = True,
) -> ModelClassSampling | None:
    """The overlay's sampling settings for ``task_class``, or ``None`` when it names none.

    Read through ``node_delegation_code_budget_compute``'s ``sampling`` operation. A
    class the overlay does not name has no settings, and an install no overlay root
    names the code budget overlay on declares no settings at all. An overlay that is
    present but unreadable or invalid raises
    :class:`~omnimarket.handlers.node_overlay_reader.NodeOverlayError`, never a default.
    """
    overlay = _overlay(environ, store=store, files=files)
    return None if overlay is None else _named(overlay, task_class)


def read_model_sampling_settings(
    task_class: str,
    model_id: str,
    environ: Mapping[str, str] | None = None,
    *,
    class_wide: bool,
    store: OverlayStoreChoice = DECLARED_STORE,
    files: bool = True,
) -> ModelClassSampling | None:
    """The settings of one call: the entry scoped to its model, over the class entry.

    A ``class_sampling`` entry keyed by the task class alone reaches every backend
    of the class, a remote provider included, so a value one model's server takes
    (a thinking switch or bound) is keyed ``<task_class>@<model_id>`` and reaches
    that model only (OMN-28277). ``class_wide=False`` leaves the class entry out,
    for a caller that applies no class entry. A model entry that names a value of
    the call rather than of the request raises
    :class:`~omnimarket.handlers.node_overlay_reader.NodeOverlayError`.
    """
    overlay = _overlay(environ, store=store, files=files)
    if overlay is None:
        return None
    key = model_scoped_sampling_key(task_class, model_id)
    scoped = _named(overlay, key)
    wide = _named(overlay, task_class) if class_wide else None
    if scoped is None:
        return wide
    refused = [n for n in _CLASS_ONLY_VALUES if getattr(scoped, n) is not None]
    if refused:
        raise NodeOverlayError(
            f"class_sampling.{key} names {', '.join(refused)}, which only a task "
            "class entry may name"
        )
    if wide is None:
        return scoped
    return wide.model_copy(update=scoped.model_dump(exclude_none=True))


__all__ = [
    "model_scoped_sampling_key",
    "read_model_sampling_settings",
    "read_sampling_settings",
]
