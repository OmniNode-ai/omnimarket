# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every setting of the shadow serving call, and the refusals it records. No field has a default."""

from enum import StrEnum
from itertools import pairwise
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: The controller's state directory, by its last two parts, whatever home or XDG root holds it.
_LANDING_STATE_PARTS = ("omni", "landing")


class EnumCiRedShadowRefusal(StrEnum):
    OVERLAY_UNBOUND = "overlay_unbound"
    OVERLAY_INVALID = "overlay_invalid"
    UNIT_UNREACHABLE = "unit_unreachable"
    TIMED_OUT = "unit_timed_out"
    UNIT_ERROR = "unit_error"
    INVALID_RESPONSE = "invalid_response"
    ADAPTER_MISMATCH = "adapter_mismatch"
    UNEXPECTED_ERROR = "unexpected_error"


def _under_landing_state(path: Path) -> bool:
    return _LANDING_STATE_PARTS in pairwise(path.parts)


class ModelCiRedDecisionShadowOverlay(BaseModel):
    """The node's record in the settings store; ``overlay.example.yaml`` shows the shape."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    endpoint_url: str = Field(pattern=r"^https?://[^/\s]+")
    #: The adapter directory the serving unit holds, on the GPU host.
    adapter_path: str = Field(min_length=1)
    adapter_sha: str = Field(pattern=r"^[0-9a-f]{64}$")
    threshold: float = Field(ge=0.0, le=1.0)
    request_timeout_s: float = Field(gt=0)

    @field_validator("adapter_path")
    @classmethod
    def _outside_the_landing_state(cls, value: str) -> str:
        path = Path(value)
        if not path.is_absolute():
            raise ValueError("adapter_path must be absolute, with no ~ or variable")
        # resolve() follows links and folds "..", so neither reaches the state directory.
        if _under_landing_state(path.resolve()):
            raise ValueError("adapter_path is under the landing state directory")
        return value
