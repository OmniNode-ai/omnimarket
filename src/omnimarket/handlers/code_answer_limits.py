# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one model's code answer limit from the settings store (OMN-28244).

The limit lives only in the store: no contract and no code holds a value. A reading that cannot get one says the limit is
unknown and why; it never yields a number, so a job is never said to fit on it. A process that declares no store (a lane's
command-line run) reads the lane's own store, as the code budget's input ceilings do; one that can name no store says
``store_not_declared``, which is not ``no_record``: nothing was asked.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.model_code_job import (
    EnumCodeLimitState,
    ModelCodeAnswerLimits,
    ModelCodeLimitReading,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

#: The settings store record that holds the limits, per served model.
CODE_ANSWER_LIMITS_OVERLAY_ID = "code_answer_size_limits"


def _unknown(model: str, reason: str) -> ModelCodeLimitReading:
    return ModelCodeLimitReading(
        state=EnumCodeLimitState.UNKNOWN, model=model, reason=reason
    )


def _process_store(environ: Mapping[str, str]) -> ProtocolOverlayStore | None:
    """The store the process declares, else the lane's own store, else ``None``; only the lane's store opens a bus."""
    declared = customer_path_settings.declared_store_from_inputs(
        CODE_ANSWER_LIMITS_OVERLAY_ID, environ
    )
    if declared is not None:
        return declared
    # Imported here: the lane store's module pulls in the overlay readers, which this module's importers need not load.
    from omnimarket.handlers.overlay_store import declared_source

    lane = declared_source.resolve_lane_overlay_store(environ)
    return None if lane is None else lane.store


def read_code_answer_limit(
    model: str,
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelCodeLimitReading:
    """The stored limit of ``model``, or an unknown reading that names why."""
    if not model:
        return _unknown(model, "model_not_declared")
    if store is None:
        try:
            store = _process_store(os.environ if environ is None else environ)
        except NodeOverlayError:
            return _unknown(model, "store_unanswered")
        if store is None:
            return _unknown(model, "store_not_declared")
    try:
        document = customer_path_settings.load_store_setting(
            CODE_ANSWER_LIMITS_OVERLAY_ID,
            ModelCodeAnswerLimits,
            environ,
            store=store,
        )
    except NodeOverlayNotFoundError:
        return _unknown(model, "no_record")
    except NodeOverlayStoreUnansweredError:
        return _unknown(model, "store_unanswered")
    except NodeOverlayError:
        return _unknown(model, "record_invalid")
    for entry in document.limits:
        if entry.model == model:
            return ModelCodeLimitReading(
                state=EnumCodeLimitState.STORED,
                model=model,
                expected_answer_tokens=entry.expected_answer_tokens,
            )
    return _unknown(model, "no_limit_for_model")


__all__ = ["CODE_ANSWER_LIMITS_OVERLAY_ID", "read_code_answer_limit"]
