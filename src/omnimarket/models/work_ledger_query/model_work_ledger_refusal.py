# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A typed refusal: the request is well formed and its answer would not fit.

The node answers it as a normal terminal answer (``status="refused"``), never as
a raised error, so the runtime does not dead-letter the command and the replay
consumer has nothing to redeliver: the same request refuses the same way on
every attempt, and ``retryable`` says so.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelWorkLedgerRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: Literal["answer_too_large"] = "answer_too_large"
    retryable: Literal[False] = False
    bound_bytes: int = Field(gt=0)
    answer_bytes: int = Field(gt=0)
    matched: int = Field(ge=0)
    suggested_limit: int | None = Field(default=None, ge=1)
    suggestion: str = Field(min_length=1)


class ModelWorkLedgerStateRefusal(BaseModel):
    """The table or index a direct lookup reads is missing, so the node does not answer it (OMN-18645).

    A direct lookup answers from an indexed column or a state table and never falls back to reading and
    parsing a window of rows: when what it reads is not there, the answer is this refusal, never an empty
    page. ``missing`` names each relation or index that was not found.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: Literal["missing_state"] = "missing_state"
    retryable: Literal[False] = False
    missing: tuple[str, ...] = Field(min_length=1)
    suggestion: str = Field(min_length=1)


class ModelWorkLedgerFullReadRefusal(BaseModel):
    """A ``full`` rows read of the whole table, which the contract does not allow.

    One whole-table read parses every row inside the handler and stalls the runtime's event loop, so
    it starves every other reader. ``window_days`` and ``rows_limit`` name the bound a read without
    ``full`` takes; ``suggestion`` names the bounded form.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: Literal["full_read_refused"] = "full_read_refused"
    retryable: Literal[False] = False
    window_days: int = Field(ge=1)
    rows_limit: int = Field(ge=1)
    suggestion: str = Field(min_length=1)


class ModelWorkLedgerRowBoundRefusal(BaseModel):
    """A rows read whose store count is over the declared row bound is refused, never rebuilt (OMN-27462).

    The read cost of a rows query is bounded by the rows it reads: a window that holds more than
    ``bound_rows`` rows for the asked narrowing is not parsed whole. ``store_rows`` is the count the
    store gave, stopped one row past the bound.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: Literal["rows_over_bound"] = "rows_over_bound"
    retryable: Literal[False] = False
    bound_rows: int = Field(gt=0)
    store_rows: int = Field(gt=0)
    suggestion: str = Field(min_length=1)


class ModelWorkLedgerReaderBusyRefusal(BaseModel):
    """A window read from a reader that already has one in flight is refused, never queued (OMN-27273).

    The node answers every window read on one topic, so a caller that sends the same read again
    while its first is still being read stacks work in front of the point queries. The refusal
    names the caller by its declared reader name and the age of the read in flight; it is
    retryable, because the same request answers once the read in flight has finished.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: Literal["reader_busy"] = "reader_busy"
    retryable: Literal[True] = True
    reader: str = Field(min_length=1)
    in_flight_age_seconds: float = Field(ge=0)
    suggestion: str = Field(min_length=1)


__all__ = [
    "ModelWorkLedgerFullReadRefusal",
    "ModelWorkLedgerReaderBusyRefusal",
    "ModelWorkLedgerRefusal",
    "ModelWorkLedgerRowBoundRefusal",
    "ModelWorkLedgerStateRefusal",
]
