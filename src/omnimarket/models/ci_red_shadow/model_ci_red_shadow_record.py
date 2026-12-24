# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One failed check attempt, and the shadow record the model's answer for it travels in."""

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.ci_red_shadow.enum_ci_red_shadow import (
    EnumCiRedShadowDecider,
    EnumCiRedTrialClass,
)


class ModelCiRedAttempt(BaseModel):
    """The full key of one failed check attempt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., min_length=1)
    pr: int = Field(..., ge=1)
    head_sha: str = Field(..., min_length=1)
    check_name: str = Field(..., min_length=1)
    job_id: int = Field(..., ge=0)
    run_attempt: int = Field(..., ge=1)

    def attempt_key(self) -> tuple[str, int, str, str, int, int]:
        return (
            self.repo,
            self.pr,
            self.head_sha,
            self.check_name,
            self.job_id,
            self.run_attempt,
        )


class ModelCiRedShadowRecord(ModelCiRedAttempt):
    """One shadow answer. ``record_key`` is the producer's deterministic key, one per attempt and adapter."""

    record_key: str = Field(..., min_length=1)
    adapter_sha: str = Field(..., min_length=1)
    decider: EnumCiRedShadowDecider
    predicted_class: EnumCiRedTrialClass | None = None
    probabilities: dict[EnumCiRedTrialClass, float] = Field(default_factory=dict)
    threshold: float = Field(..., ge=0.0, le=1.0)
    confident: bool
    refusal_reason: str | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    emitted_at: AwareDatetime

    @model_validator(mode="after")
    def _answer_matches_decider(self) -> "ModelCiRedShadowRecord":
        if self.decider is EnumCiRedShadowDecider.MODEL:
            if self.predicted_class is None:
                raise ValueError("a model answer names its predicted_class")
        elif self.decider is EnumCiRedShadowDecider.REFUSED:
            if self.predicted_class is not None or self.confident:
                raise ValueError("a refused record holds no class and is not confident")
            if not self.refusal_reason:
                raise ValueError("a refused record names its refusal_reason")
        else:
            raise ValueError("a record is answered by the model or refused")
        return self
