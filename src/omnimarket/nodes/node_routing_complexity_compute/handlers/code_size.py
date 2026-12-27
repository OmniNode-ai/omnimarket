# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Measure a code job: its size from the declared interface and its fit against the stored limit (OMN-28244).

The complexity node and the delegated code edit loop measure through the same function, so a job reads the same size in
both. The size rule is data in the packaged rubric; the limit is the settings store's, never written here.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.code_answer_limits import read_code_answer_limit
from omnimarket.models.model_code_job import (
    EnumCodeFit,
    EnumCodeLimitState,
    ModelCodeInterface,
    ModelCodeMeasure,
    ModelCodeNameSize,
    ModelSizeOfWork,
)

_RUBRIC = Path(__file__).parents[1] / "contracts" / "task_complexity_rubric.v1.yaml"


class ModelSizeOfWorkRule(BaseModel):
    """The rubric's ``size_of_work`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str = Field(min_length=1)
    tokens_per_declared_name: int = Field(ge=1)
    how: str = Field(min_length=1)


@lru_cache(maxsize=1)
def packaged_size_rule() -> Mapping[str, object]:
    """The ``size_of_work`` block of the packaged rubric."""
    rubric = yaml.safe_load(_RUBRIC.read_text(encoding="utf-8"))
    block: Mapping[str, object] = rubric["size_of_work"]
    return block


def measure_code_job(
    interface: ModelCodeInterface, rule_block: Mapping[str, object]
) -> ModelCodeMeasure:
    """Functions to write, expected answer tokens, the stored limit and the fit."""
    rule = ModelSizeOfWorkRule.model_validate(rule_block)
    per_name = tuple(
        ModelCodeNameSize(
            name=item.name, expected_answer_tokens=rule.tokens_per_declared_name
        )
        for item in interface.names
    )
    size = ModelSizeOfWork(
        functions_to_write=len(per_name),
        expected_answer_tokens=sum(item.expected_answer_tokens for item in per_name),
        per_name=per_name,
        estimator=rule.version,
    )
    limit = read_code_answer_limit(interface.model)
    if limit.state is EnumCodeLimitState.UNKNOWN:
        fit = EnumCodeFit.LIMIT_UNKNOWN
    elif size.expected_answer_tokens > (limit.expected_answer_tokens or 0):
        fit = EnumCodeFit.OVER
    else:
        fit = EnumCodeFit.FITS
    return ModelCodeMeasure(size_of_work=size, limit=limit, fit=fit)
