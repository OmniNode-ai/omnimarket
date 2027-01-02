"""Exception queue inputs and outputs (OMN-17427).

The models live in the shared ``omnimarket.models.exception_queue`` so other nodes can type their requests
without reaching into this node; this module re-exports them for the contract and existing importers.
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from omnimarket.models.exception_queue import (
    ModelExceptionCliRequest,
    ModelExceptionCliResult,
    ModelExceptionEmitRequest,
    ModelExceptionEmitResult,
    ModelExceptionQueueRead,
    ModelExceptionQueueReadRequest,
    ModelExceptionQueueRequest,
    ModelExceptionQueueResult,
    ModelExceptionResolveRequest,
    ModelExceptionResolveResult,
    ModelExceptionRow,
    ModelOpenStopsRequest,
    ModelOpenStopsResult,
    ModelStopEventRequest,
    ModelStopEventResult,
)

__all__ = [
    "ModelExceptionCliRequest",
    "ModelExceptionCliResult",
    "ModelExceptionEmitRequest",
    "ModelExceptionEmitResult",
    "ModelExceptionQueueRead",
    "ModelExceptionQueueReadRequest",
    "ModelExceptionQueueRequest",
    "ModelExceptionQueueResult",
    "ModelExceptionResolveRequest",
    "ModelExceptionResolveResult",
    "ModelExceptionRow",
    "ModelExceptionRunnerSettings",
    "ModelOpenStopsRequest",
    "ModelOpenStopsResult",
    "ModelStopEventRequest",
    "ModelStopEventResult",
]


class ModelExceptionRunnerSettings(BaseSettings):
    """``ONEX_EXCEPTION_RUNNER``, which overrides the contract's default remote-lane runner for one process."""

    model_config = SettingsConfigDict(
        env_prefix="ONEX_EXCEPTION_", extra="ignore", frozen=True
    )

    runner: str = Field(default="")
