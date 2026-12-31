# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two events of one code job, content free (OMN-28279).

Neither carries a prompt, code, file text or a file path.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.models.model_code_job import EnumCodeFit
from omnimarket.models.model_delegated_code_edit import EnumCodeEditStatus

__all__ = [
    "EnumCodeJobEnd",
    "EnumCodeJobFinalTests",
    "ModelCodeJobEnded",
    "ModelCodeJobPlanned",
]


class EnumCodeJobEnd(StrEnum):
    """How a code job ended. ``cut_off`` is neither a pass nor a wrong answer."""

    PASSED = "passed"
    FAILED = "failed"
    CUT_OFF = "cut_off"


class EnumCodeJobFinalTests(StrEnum):
    """Whether the job's own whole declared suite passed on the code it ended with."""

    PASSED = "passed"
    FAILED = "failed"
    NO_RESULT = "no_result"


class ModelCodeJobPlanned(BaseModel):
    """A code job as planned, content free: identities and sizes, never a prompt or answer.

    ``size_of_work`` is the expected answer tokens of the declared interface;
    None is a job that declared none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    observed_at: AwareDatetime
    size_of_work: int | None = Field(default=None, ge=1)
    functions_to_write: int | None = Field(default=None, ge=1)
    limit_used: int | Literal["unknown"]
    fit: EnumCodeFit
    number_of_parts: int = Field(ge=1)


class ModelCodeJobEnded(ModelCodeJobPlanned):
    """A code job as ended, content free: outcome and identities, never a prompt or answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_key: str = ""
    backend_id: str = ""
    parent_tests: Literal["passed", "failed", "not_run"]
    end: EnumCodeJobEnd
    status: EnumCodeEditStatus
    cut_off_calls: int = Field(default=0, ge=0)
    #: Absent on an event published before this field existed; read as no result.
    final_tests: EnumCodeJobFinalTests | None = None
