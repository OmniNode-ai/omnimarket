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

from pydantic import ValidationError

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_code_job import (
    EnumCodeLimitState,
    ModelCodeLimitReading,
)
from omnimarket.models.model_code_limit_record import (
    CODE_ANSWER_LIMITS_OVERLAY_ID,
    ModelCodeLimitRecord,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore


def _unknown(model: str, reason: str) -> ModelCodeLimitReading:
    return ModelCodeLimitReading(
        state=EnumCodeLimitState.UNKNOWN, model=model, reason=reason
    )


def _process_store(environ: Mapping[str, str]) -> ProtocolOverlayStore | None:
    """The store the process declares, else the lane's own store, else ``None``; only the lane's store opens a bus."""
    if declared := customer_path_settings.declared_store_from_inputs(
        CODE_ANSWER_LIMITS_OVERLAY_ID, environ
    ):
        return declared
    # Imported here: the lane store's module pulls in the overlay readers, which this module's importers need not load.
    from omnimarket.handlers.overlay_store import declared_source

    return (
        lane.store
        if (lane := declared_source.resolve_lane_overlay_store(environ))
        else None
    )


def read_code_answer_limit(
    model: str,
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelCodeLimitReading:
    """The stored limit of ``model``, or an unknown reading that names why."""
    if not model:
        return _unknown(model, "model_not_declared")
    if not store:
        try:
            store = _process_store(os.environ if environ is None else environ)
        except NodeOverlayError:
            return _unknown(model, "store_unanswered")
        if not store:
            return _unknown(model, "store_not_declared")
    try:
        record = customer_path_settings.read_store_record(
            store, CODE_ANSWER_LIMITS_OVERLAY_ID
        )
    except Exception:  # any backend failure is one fact: the store did not answer
        return _unknown(model, "store_unanswered")
    try:
        held = ModelCodeLimitRecord.model_validate(record)
    except ValidationError:  # no record at all does not validate either
        return _unknown(model, "no_record" if record is None else "record_invalid")
    for entry in held.limits.limits:
        if entry.model == model:
            return ModelCodeLimitReading(
                state=EnumCodeLimitState.STORED,
                model=model,
                expected_answer_tokens=entry.expected_answer_tokens,
                revision=held.revision,
                digest=held.digest,
            )
    return _unknown(model, "no_limit_for_model")


__all__ = ["CODE_ANSWER_LIMITS_OVERLAY_ID", "read_code_answer_limit"]
