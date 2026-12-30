# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declined prompt that needs files, a tool or the web is handed back once.

A lab model answers text. When the prompt needs files, a tool or the web and
the lab model declines it, the decline is the right outcome and no other rung
improves it, so the run ends on that rung with one typed hand-back reason. The
request markers per reason live in ``contract.yaml`` beside the secret-request
terms, and the verdict prefix is the same refusal prefix.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_delegation_handback_reason import (
    EnumDelegationHandbackReason,
)

_DEFAULT_CONTRACT_PATH = (
    Path(__file__).resolve().parents[2]
    / "nodes"
    / "node_delegate_skill_orchestrator"
    / "contract.yaml"
)
_KEY = "handback_request"


class ModelHandbackRequest(BaseModel):
    """Contract-declared markers, in priority order, per hand-back reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refusal_verdict_prefix: str = Field(min_length=1)
    markers: dict[EnumDelegationHandbackReason, tuple[str, ...]] = Field(min_length=1)

    def reason_for(self, prompt: str) -> EnumDelegationHandbackReason | None:
        """The first reason, in declared order, whose marker the prompt carries."""
        lowered = prompt.lower()
        for reason, markers in self.markers.items():
            if any(marker.lower() in lowered for marker in markers):
                return reason
        return None

    def refused_reason(
        self, prompt: str, failure_reasons: Iterable[str]
    ) -> EnumDelegationHandbackReason | None:
        """The hand-back reason when the gate vetoed a decline of such a prompt."""
        if not any(r.startswith(self.refusal_verdict_prefix) for r in failure_reasons):
            return None
        return self.reason_for(prompt)


@lru_cache(maxsize=4)
def load_handback_request(
    contract_path: Path = _DEFAULT_CONTRACT_PATH,
) -> ModelHandbackRequest:
    """Load the declared terms, refusing a contract that declares none."""
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{contract_path} must contain a mapping")
    declared = raw.get(_KEY)
    if not isinstance(declared, dict):
        raise ValueError(f"{contract_path} missing {_KEY} mapping")
    return ModelHandbackRequest.model_validate(declared)


__all__ = ["ModelHandbackRequest", "load_handback_request"]
